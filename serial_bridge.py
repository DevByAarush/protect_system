import json
import threading
import time
from collections import deque
from datetime import timedelta

import serial
import serial.tools.list_ports

from db import (
    DEFAULT_NODE_ID,
    generate_packet_hash,
    get_connection,
    iso_now,
    utc_now,
)


def list_serial_ports() -> list[dict]:
    raw_ports = sorted(serial.tools.list_ports.comports(), key=lambda x: x.device)
    ports = []
    for idx, p in enumerate(raw_ports, start=1):
        label = "ESP32 Module" if len(raw_ports) == 1 else f"ESP32 Module #{idx}"
        ports.append(
            {
                "device": p.device,
                "label": label,
                "description": p.description or label,
            }
        )
    return ports


class Esp32SerialBridge:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._ser: serial.Serial | None = None
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self.port: str = ""
        self.baudrate: int = 115200
        self.connected: bool = False
        self.last_error: str = ""
        self.logs: deque[dict] = deque(maxlen=120)
        self.remote_port: str = ""
        self.remote_last_seen: float = 0.0
        self.pending_commands: deque[str] = deque(maxlen=32)

    @property
    def is_remote_active(self) -> bool:
        return self.remote_last_seen > 0 and (time.monotonic() - self.remote_last_seen) < 12.0

    @property
    def is_any_connected(self) -> bool:
        return self.connected or self.is_remote_active

    def _append_log(self, direction: str, text: str) -> None:
        self.logs.append(
            {
                "ts": iso_now(),
                "dir": direction,
                "text": text,
            }
        )

    def status(self) -> dict:
        with self._lock:
            remote_up = self.is_remote_active
            return {
                "connected": self.connected or remote_up,
                "local_connected": self.connected,
                "remote_connected": remote_up,
                "port": "ESP32 Module" if (self.connected or remote_up) else "",
                "baudrate": self.baudrate,
                "last_error": self.last_error,
                "logs": list(self.logs),
            }

    def connect(self, port: str, baudrate: int = 115200) -> dict:
        self.disconnect()
        if not port:
            raise ValueError("COM port is required")

        try:
            ser = serial.Serial(
                port=port,
                baudrate=baudrate,
                timeout=0.5,
                dsrdtr=False,
                rtscts=False,
            )
            # Keep DTR/RTS inactive so CP2102 auto-reset does not hold ESP32 in reset
            try:
                ser.dtr = False
                ser.rts = False
            except Exception:
                pass
        except Exception as exc:
            with self._lock:
                self.last_error = str(exc)
                self.connected = False
            raise

        with self._lock:
            self._ser = ser
            self.port = port
            self.baudrate = baudrate
            self.connected = True
            self.last_error = ""
            self._stop_event.clear()
            self._append_log("SYS", f"Connected to ESP32 Module @ {baudrate} baud")

        self._update_node_serial_flag(True, "ESP32 Module")

        self._thread = threading.Thread(target=self._reader_loop, daemon=True)
        self._thread.start()

        # Request initial STATUS snapshot after brief settle
        threading.Timer(0.4, lambda: self._safe_send("STATUS")).start()
        return self.status()

    def disconnect(self) -> dict:
        self._stop_event.set()
        with self._lock:
            ser = self._ser
            self._ser = None
            was_connected = self.connected
            prev_port = self.port
            self.connected = False
        if ser is not None:
            try:
                ser.close()
            except Exception:
                pass
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.5)
        self._thread = None
        if was_connected:
            self._append_log("SYS", f"Disconnected from {prev_port}")
        self._update_node_serial_flag(False, "")
        return self.status()

    def _safe_send(self, command: str) -> None:
        try:
            self.send_command(command)
        except Exception:
            pass

    def send_command(self, command: str) -> None:
        cmd = command.strip()
        if not cmd:
            return
        with self._lock:
            if self.connected and self._ser is not None:
                payload = (cmd + "\n").encode("utf-8")
                self._ser.write(payload)
                self._ser.flush()
                self._append_log("TX", cmd)
                return
            if self.is_remote_active:
                self.pending_commands.append(cmd)
                self._append_log("TX-RELAY", cmd)
                return
            raise RuntimeError("ESP32 USB Serial is not connected")

    def remote_heartbeat(self, port: str) -> list[str]:
        with self._lock:
            was_active = self.is_remote_active
            self.remote_port = "ESP32 Module"
            self.remote_last_seen = time.monotonic()
            if not was_active:
                self._append_log("SYS", "ESP32 Module connected")
            cmds = list(self.pending_commands)
            self.pending_commands.clear()
        if not was_active:
            self._update_node_serial_flag(True, "ESP32 Module")
        return cmds

    def _update_node_serial_flag(self, connected: bool, port: str) -> None:
        conn = get_connection()
        try:
            conn.execute(
                "UPDATE nodes SET serial_connected = ?, serial_port = ? WHERE node_id = ?",
                (1 if connected else 0, port, DEFAULT_NODE_ID),
            )
            conn.commit()
        finally:
            conn.close()

    def _reader_loop(self) -> None:
        while not self._stop_event.is_set():
            with self._lock:
                ser = self._ser
            if ser is None:
                break
            try:
                raw = ser.readline()
                if not raw:
                    continue
                line = raw.decode("utf-8", errors="replace").strip()
                if line:
                    self.process_line(line)
            except Exception as exc:
                if not self._stop_event.is_set():
                    with self._lock:
                        self.last_error = str(exc)
                        self.connected = False
                        self._append_log("ERR", f"Serial read error: {exc}")
                    self._update_node_serial_flag(False, "")
                break
            time.sleep(0.01)

    def process_line(self, line: str) -> None:
        """Parse either JSON event lines from events.cpp or human STATUS lines from PROTECT-ESP32.ino."""
        with self._lock:
            self._append_log("RX", line)

        if line.startswith("{") and line.endswith("}"):
            try:
                evt = json.loads(line)
                if "event_type" in evt and "sensor_id" in evt and "state" in evt:
                    self._handle_json_event(evt)
                    return
            except json.JSONDecodeError:
                pass

        self._handle_status_text(line)

    def _handle_status_text(self, line: str) -> None:
        """Syncs state when STATUS output block is printed."""
        now_str = iso_now()
        conn = get_connection()
        try:
            if line.startswith("Door:"):
                val = "open" if "OPEN" in line.upper() else "closed"
                conn.execute("UPDATE nodes SET door_state = ?, last_seen = ? WHERE node_id = ?", (val, now_str, DEFAULT_NODE_ID))
            elif line.startswith("PIR 1:"):
                upper = line.upper()
                val = "motion" if "MOTION" in upper else ("warming_up" if "WARMING" in upper else "clear")
                conn.execute("UPDATE nodes SET pir1_state = ?, last_seen = ? WHERE node_id = ?", (val, now_str, DEFAULT_NODE_ID))
            elif line.startswith("PIR 2:"):
                upper = line.upper()
                val = "motion" if "MOTION" in upper else ("warming_up" if "WARMING" in upper else "clear")
                conn.execute("UPDATE nodes SET pir2_state = ?, last_seen = ? WHERE node_id = ?", (val, now_str, DEFAULT_NODE_ID))
            elif line.startswith("Alarm:"):
                armed = 1 if "ARMED" in line.upper() and "DISARMED" not in line.upper() else 0
                conn.execute(
                    """
                    UPDATE nodes
                    SET armed = ?,
                        operational_state = CASE WHEN siren_active = 1 THEN 'SIREN_ACTIVE' WHEN ? = 1 THEN 'STANDBY' ELSE 'DISARMED' END,
                        last_seen = ?
                    WHERE node_id = ?
                    """,
                    (armed, armed, now_str, DEFAULT_NODE_ID),
                )
            elif line.startswith("Alert:"):
                active = 1 if "ACTIVE" in line.upper() and "INACTIVE" not in line.upper() else 0
                conn.execute(
                    """
                    UPDATE nodes
                    SET siren_active = ?,
                        operational_state = CASE WHEN ? = 1 THEN 'SIREN_ACTIVE' WHEN armed = 1 THEN 'STANDBY' ELSE 'DISARMED' END,
                        last_seen = ?
                    WHERE node_id = ?
                    """,
                    (active, active, now_str, DEFAULT_NODE_ID),
                )
            conn.commit()
        finally:
            conn.close()

    def _handle_json_event(self, evt: dict) -> None:
        now = utc_now()
        now_str = iso_now(now)
        device_id = str(evt.get("device_id") or DEFAULT_NODE_ID)
        fw = str(evt.get("firmware_version") or "0.1.0")
        event_id = str(evt.get("event_id") or "")
        event_type = str(evt.get("event_type") or "")
        sensor_id = str(evt.get("sensor_id") or "")
        sensor_type = str(evt.get("sensor_type") or "")
        state = str(evt.get("state") or "")
        uptime_ms = int(evt.get("uptime_ms") or 0)

        conn = get_connection()
        try:
            # Ensure target node exists
            node = conn.execute("SELECT * FROM nodes WHERE node_id = ?", (device_id,)).fetchone()
            if node is None:
                conn.execute(
                    """
                    INSERT INTO nodes (
                        node_id, name, location, armed, operational_state, siren_active,
                        door_state, pir1_state, pir2_state, firmware_version,
                        serial_connected, serial_port, last_seen
                    ) VALUES (?, ?, 'Main Door & Dual PIR Zone', 0, 'DISARMED', 0, 'closed', 'clear', 'clear', ?, ?, ?, ?)
                    """,
                    (device_id, f"ESP32 {device_id}", fw, 1 if self.connected else 0, self.port, now_str),
                )
                node = conn.execute("SELECT * FROM nodes WHERE node_id = ?", (device_id,)).fetchone()

            conn.execute(
                """
                INSERT INTO esp_events (
                    event_id, device_id, firmware_version, event_type,
                    sensor_id, sensor_type, state, uptime_ms, received_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (event_id, device_id, fw, event_type, sensor_id, sensor_type, state, uptime_ms, now_str),
            )

            door_state = node["door_state"]
            pir1_state = node["pir1_state"]
            pir2_state = node["pir2_state"]
            armed = node["armed"]
            siren_active = node["siren_active"]
            op_state = node["operational_state"]
            last_score = node["last_threat_score"]
            last_visual = node["last_visual_label"]

            if sensor_id == "main_door":
                door_state = state
            elif sensor_id == "room_pir_01":
                pir1_state = state
            elif sensor_id == "room_pir_02":
                pir2_state = state
            elif event_type == "alarm_state" and sensor_id == "alarm_system":
                armed = 1 if state == "armed" else 0
                if not armed:
                    siren_active = 0
                    op_state = "DISARMED"
                elif not siren_active:
                    op_state = "STANDBY"
            elif event_type == "alarm_event" and sensor_id == "alarm_system":
                if state == "alert_active":
                    siren_active = 1
                    op_state = "SIREN_ACTIVE"
                    last_score = 0.95
                    last_visual = "person_detected"
                    triggers = []
                    if door_state == "open":
                        triggers.append("main_door=OPEN")
                    if pir1_state == "motion":
                        triggers.append("room_pir_01=MOTION")
                    if pir2_state == "motion":
                        triggers.append("room_pir_02=MOTION")
                    trigger_desc = ", ".join(triggers) if triggers else "Hardware trigger"
                    pkt = generate_packet_hash(device_id, 0.95, now_str)
                    conn.execute(
                        """
                        INSERT INTO alerts (
                            node_id, packet_hash, pir_trigger, acoustic_class, acoustic_confidence,
                            visual_label, visual_confidence, threat_score, snapshot_path, status,
                            power_source_at_event, created_at, grace_expires_at, acknowledged_at,
                            acknowledged_by, notes
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            device_id,
                            pkt,
                            1 if (pir1_state == "motion" or pir2_state == "motion") else 0,
                            "door_breach" if door_state == "open" else "pir_intrusion",
                            0.95,
                            "motion_anomaly",
                            0.90,
                            0.95,
                            "/static/snapshots/sample_shout_motion.svg",
                            "CONFIRMED_SIREN",
                            node["power_source"],
                            now_str,
                            iso_now(now + timedelta(seconds=15)),
                            now_str,
                            "ESP32 Hardware Alarm (GPIO 27)",
                            f"Live USB Serial hardware alert ({trigger_desc}).",
                        ),
                    )
                elif state == "alert_cleared":
                    siren_active = 0
                    op_state = "STANDBY" if armed else "DISARMED"
                    last_score = 0.08
                    last_visual = "clear"
                    conn.execute(
                        """
                        UPDATE alerts
                        SET status = 'RESOLVED',
                            acknowledged_at = ?,
                            acknowledged_by = COALESCE(acknowledged_by, 'ESP32 Alert Cleared')
                        WHERE node_id = ? AND status IN ('CONFIRMED_SIREN', 'GRACE_PERIOD')
                        """,
                        (now_str, device_id),
                    )

            pir_triggered = 1 if (pir1_state == "motion" or pir2_state == "motion" or door_state == "open") else 0
            if event_type in {"sensor_event", "alarm_event"}:
                tel_score = 0.95 if siren_active else (0.55 if pir_triggered else 0.08)
                conn.execute(
                    """
                    INSERT INTO sensor_telemetry (
                        node_id, pir_active, acoustic_db, acoustic_class,
                        visual_score, threat_score, power_source, battery_percent, recorded_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        device_id,
                        pir_triggered,
                        72.0 if siren_active else 33.0,
                        "door_open" if door_state == "open" else ("motion" if pir_triggered else "ambient"),
                        0.85 if pir_triggered else 0.05,
                        tel_score,
                        node["power_source"],
                        node["battery_percent"],
                        now_str,
                    ),
                )

            conn.execute(
                """
                UPDATE nodes
                SET firmware_version = ?,
                    door_state = ?,
                    pir1_state = ?,
                    pir2_state = ?,
                    armed = ?,
                    siren_active = ?,
                    operational_state = ?,
                    pir_triggered = ?,
                    last_visual_label = ?,
                    last_threat_score = ?,
                    serial_connected = ?,
                    serial_port = ?,
                    last_seen = ?
                WHERE node_id = ?
                """,
                (
                    fw,
                    door_state,
                    pir1_state,
                    pir2_state,
                    armed,
                    siren_active,
                    op_state,
                    pir_triggered,
                    last_visual,
                    last_score,
                    1 if self.is_any_connected else node["serial_connected"],
                    "ESP32 Module" if self.is_any_connected else node["serial_port"],
                    now_str,
                    device_id,
                ),
            )
            conn.commit()
        finally:
            conn.close()


bridge = Esp32SerialBridge()
