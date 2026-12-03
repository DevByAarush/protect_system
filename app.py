import base64
import os
import re
from datetime import timedelta
from flask import Flask, jsonify, render_template, request
from flask_cors import CORS

from db import (
    DEFAULT_NODE_ID,
    enforce_grace_period_expirations,
    generate_packet_hash,
    get_connection,
    init_db,
    iso_now,
    parse_iso,
    utc_now,
)
from serial_bridge import bridge, list_serial_ports

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
SNAPSHOT_DIR = os.path.join(BASE_DIR, "static", "snapshots")
os.makedirs(SNAPSHOT_DIR, exist_ok=True)

app = Flask(__name__)
CORS(app)

# Initialize SQLite database and seed initial exhibition data if empty
init_db()


def _clamp_float(val, low: float, high: float, default: float) -> float:
    try:
        return max(low, min(high, float(val)))
    except (TypeError, ValueError):
        return default


def _clamp_int(val, low: int, high: int, default: int) -> int:
    try:
        return max(low, min(high, int(val)))
    except (TypeError, ValueError):
        return default


def _ensure_node(conn, node_id: str):
    row = conn.execute("SELECT * FROM nodes WHERE node_id = ?", (node_id,)).fetchone()
    if row is None:
        now_str = iso_now()
        conn.execute(
            """
            INSERT INTO nodes (
                node_id, name, location, armed, operational_state, siren_active,
                power_source, battery_percent, battery_voltage, pir_triggered,
                last_acoustic_class, last_visual_label, last_threat_score,
                threat_threshold, grace_period_seconds, api_key, last_seen
            ) VALUES (?, ?, ?, 1, 'STANDBY', 0, 'AC_MAINS', 100, 4.15, 0, 'ambient', 'clear', 0.0, 0.70, 15, 'protect-esp32-key', ?)
            """,
            (node_id, f"Sentinel {node_id}", "Perimeter Zone", now_str),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM nodes WHERE node_id = ?", (node_id,)).fetchone()
    return row


def _save_base64_snapshot(b64_data: str, prefix: str = "esp_cam") -> str | None:
    if not b64_data:
        return None
    # Strip optional data URI prefix
    match = re.match(r"^data:image/(png|jpeg|jpg|webp);base64,(.*)$", b64_data, re.IGNORECASE | re.DOTALL)
    ext = "jpg"
    raw_b64 = b64_data
    if match:
        ext = "jpg" if match.group(1).lower() == "jpeg" else match.group(1).lower()
        raw_b64 = match.group(2)
    try:
        image_bytes = base64.b64decode(raw_b64)
        filename = f"{prefix}_{utc_now().strftime('%Y%m%d_%H%M%S_%f')}.{ext}"
        filepath = os.path.join(SNAPSHOT_DIR, filename)
        with open(filepath, "wb") as f:
            f.write(image_bytes)
        return f"/static/snapshots/{filename}"
    except Exception:
        return None


def _save_uploaded_snapshot(file_storage, prefix: str = "esp_cam") -> str | None:
    if not file_storage or not file_storage.filename:
        return None
    ext = os.path.splitext(file_storage.filename)[1].lower().lstrip(".")
    if ext not in {"jpg", "jpeg", "png", "webp", "svg"}:
        ext = "jpg"
    filename = f"{prefix}_{utc_now().strftime('%Y%m%d_%H%M%S_%f')}.{ext}"
    filepath = os.path.join(SNAPSHOT_DIR, filename)
    file_storage.save(filepath)
    return f"/static/snapshots/{filename}"


def _log_power_transition(conn, prev_node, new_power_source: str, battery_percent: int, battery_voltage: float):
    if prev_node["power_source"] == new_power_source:
        return
    now_str = iso_now()
    if new_power_source == "MINI_UPS_BATTERY":
        conn.execute(
            """
            INSERT INTO power_events (
                node_id, event_type, power_source, battery_percent, battery_voltage, details, occurred_at
            ) VALUES (?, 'POWER_CUT_DETECTED', ?, ?, ?, ?, ?)
            """,
            (
                prev_node["node_id"],
                new_power_source,
                battery_percent,
                battery_voltage,
                "AC mains power cut detected! 5V Mini-UPS & 3.7V 18650 Li-ion backup active.",
                now_str,
            ),
        )
    elif new_power_source == "AC_MAINS":
        conn.execute(
            """
            INSERT INTO power_events (
                node_id, event_type, power_source, battery_percent, battery_voltage, details, occurred_at
            ) VALUES (?, 'AC_RESTORED', ?, ?, ?, ?, ?)
            """,
            (
                prev_node["node_id"],
                new_power_source,
                battery_percent,
                battery_voltage,
                "AC mains supply restored. 18650 Li-ion battery charging.",
                now_str,
            ),
        )


def _create_alert_record(
    conn,
    node,
    pir_trigger: int,
    acoustic_class: str,
    acoustic_confidence: float,
    visual_label: str,
    visual_confidence: float,
    threat_score: float,
    snapshot_path: str | None,
    notes: str = "",
):
    now = utc_now()
    created_at = iso_now(now)
    grace_seconds = node["grace_period_seconds"] or 15
    grace_expires_at = iso_now(now + timedelta(seconds=grace_seconds))
    packet_hash = generate_packet_hash(node["node_id"], threat_score, created_at)

    # Conditional escalation if node is armed and threat exceeds safety threshold
    is_threat = bool(node["armed"]) and threat_score >= float(node["threat_threshold"])
    status = "GRACE_PERIOD" if is_threat else "RESOLVED"

    cur = conn.execute(
        """
        INSERT INTO alerts (
            node_id, packet_hash, pir_trigger, acoustic_class, acoustic_confidence,
            visual_label, visual_confidence, threat_score, snapshot_path, status,
            power_source_at_event, created_at, grace_expires_at, acknowledged_at,
            acknowledged_by, notes
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            node["node_id"],
            packet_hash,
            1 if pir_trigger else 0,
            acoustic_class,
            round(acoustic_confidence, 3),
            visual_label,
            round(visual_confidence, 3),
            round(threat_score, 3),
            snapshot_path,
            status,
            node["power_source"],
            created_at,
            grace_expires_at,
            None if is_threat else created_at,
            None if is_threat else "Edge Filter (Below Threshold / Disarmed)",
            notes,
        ),
    )
    alert_id = cur.lastrowid

    new_state = "GRACE_PERIOD" if is_threat else ("STANDBY" if node["armed"] else "DISARMED")
    conn.execute(
        """
        UPDATE nodes
        SET pir_triggered = ?,
            last_acoustic_class = ?,
            last_visual_label = ?,
            last_threat_score = ?,
            operational_state = ?,
            last_seen = ?
        WHERE node_id = ?
        """,
        (
            1 if pir_trigger else 0,
            acoustic_class,
            visual_label,
            round(threat_score, 3),
            new_state,
            created_at,
            node["node_id"],
        ),
    )
    return alert_id, packet_hash, status, grace_expires_at


# ---------------------------------------------------------------------------
# Web Page Route
# ---------------------------------------------------------------------------
@app.route("/")
def index():
    return render_template("index.html")


# ---------------------------------------------------------------------------
# Dashboard & Operator Controls API
# ---------------------------------------------------------------------------
@app.route("/api/dashboard", methods=["GET"])
def api_dashboard():
    node_id = request.args.get("node_id", DEFAULT_NODE_ID)
    conn = get_connection()
    try:
        _ensure_node(conn, node_id)
        enforce_grace_period_expirations(conn)

        node = dict(conn.execute("SELECT * FROM nodes WHERE node_id = ?", (node_id,)).fetchone())
        alerts_rows = conn.execute(
            "SELECT * FROM alerts WHERE node_id = ? ORDER BY id DESC LIMIT 30", (node_id,)
        ).fetchall()
        alerts = [dict(r) for r in alerts_rows]

        telemetry_rows = conn.execute(
            "SELECT * FROM sensor_telemetry WHERE node_id = ? ORDER BY id DESC LIMIT 20",
            (node_id,),
        ).fetchall()
        telemetry = [dict(r) for r in reversed(telemetry_rows)]

        power_rows = conn.execute(
            "SELECT * FROM power_events WHERE node_id = ? ORDER BY id DESC LIMIT 15",
            (node_id,),
        ).fetchall()
        power_events = [dict(r) for r in power_rows]

        esp_event_rows = conn.execute(
            "SELECT * FROM esp_events ORDER BY id DESC LIMIT 25"
        ).fetchall()
        esp_events = [dict(r) for r in esp_event_rows]

        st = bridge.status()
        node["serial_connected"] = 1 if st["connected"] else 0
        node["serial_port"] = st["port"]

        # Find active grace period alert if any
        active_grace = None
        now = utc_now()
        for a in alerts:
            if a["status"] == "GRACE_PERIOD":
                remaining = max(0.0, (parse_iso(a["grace_expires_at"]) - now).total_seconds())
                a["remaining_seconds"] = round(remaining, 1)
                active_grace = a
                break

        stats_row = conn.execute(
            """
            SELECT
                COUNT(*) AS total_alerts,
                SUM(CASE WHEN status = 'DISMISSED_FALSE_POSITIVE' THEN 1 ELSE 0 END) AS false_positives_mitigated,
                SUM(CASE WHEN status IN ('CONFIRMED_SIREN', 'AUTO_ESCALATED_SIREN') THEN 1 ELSE 0 END) AS escalated_threats
            FROM alerts WHERE node_id = ?
            """,
            (node_id,),
        ).fetchone()

        power_cuts_row = conn.execute(
            "SELECT COUNT(*) AS cnt FROM power_events WHERE node_id = ? AND event_type = 'POWER_CUT_DETECTED'",
            (node_id,),
        ).fetchone()

        return jsonify(
            {
                "server_time": iso_now(now),
                "node": node,
                "active_grace_alert": active_grace,
                "alerts": alerts,
                "telemetry": telemetry,
                "power_events": power_events,
                "esp_events": esp_events,
                "serial": bridge.status(),
                "stats": {
                    "total_alerts": stats_row["total_alerts"] or 0,
                    "false_positives_mitigated": stats_row["false_positives_mitigated"] or 0,
                    "escalated_threats": stats_row["escalated_threats"] or 0,
                    "power_cuts_survived": power_cuts_row["cnt"] or 0,
                },
            }
        )
    finally:
        conn.close()


@app.route("/api/alerts/<int:alert_id>/verify", methods=["POST"])
def api_verify_alert(alert_id: int):
    data = request.get_json(silent=True) or {}
    action = data.get("action", "dismiss")
    notes = (data.get("notes") or "").strip()

    conn = get_connection()
    try:
        enforce_grace_period_expirations(conn)
        alert = conn.execute("SELECT * FROM alerts WHERE id = ?", (alert_id,)).fetchone()
        if not alert:
            return jsonify({"error": "Alert not found"}), 404

        node = conn.execute("SELECT * FROM nodes WHERE node_id = ?", (alert["node_id"],)).fetchone()
        now_str = iso_now()

        if action == "dismiss":
            new_status = "DISMISSED_FALSE_POSITIVE"
            siren_active = 0
            op_state = "STANDBY" if node["armed"] else "DISARMED"
            ack_by = "Mobile Grace Button (User)"
            default_note = "Neutralized as domestic false positive within verification flow."
        elif action == "confirm_siren":
            new_status = "CONFIRMED_SIREN"
            siren_active = 1
            op_state = "SIREN_ACTIVE"
            ack_by = "User Threat Confirmation"
            default_note = "Operator confirmed threat; 5V Relay + 12V Siren triggered."
        elif action == "resolve":
            new_status = "RESOLVED"
            siren_active = 0
            op_state = "STANDBY" if node["armed"] else "DISARMED"
            ack_by = "Security Operator"
            default_note = "Incident cleared and physical siren silenced."
        else:
            return jsonify({"error": "Invalid action. Use dismiss, confirm_siren, or resolve."}), 400

        conn.execute(
            """
            UPDATE alerts
            SET status = ?,
                acknowledged_at = ?,
                acknowledged_by = ?,
                notes = CASE WHEN ? != '' THEN ? ELSE COALESCE(NULLIF(notes, ''), ?) END
            WHERE id = ?
            """,
            (new_status, now_str, ack_by, notes, notes, default_note, alert_id),
        )
        conn.execute(
            """
            UPDATE nodes
            SET siren_active = ?,
                operational_state = ?,
                pir_triggered = 0,
                last_seen = ?
            WHERE node_id = ?
            """,
            (siren_active, op_state, now_str, alert["node_id"]),
        )
        conn.commit()
        if bridge.is_any_connected and action in {"dismiss", "resolve"} and node["siren_active"]:
            try:
                bridge.send_command("DISARM")
            except Exception:
                pass
        return jsonify({"ok": True, "alert_id": alert_id, "status": new_status, "siren_active": siren_active})
    finally:
        conn.close()


@app.route("/api/node/control", methods=["POST"])
def api_node_control():
    data = request.get_json(silent=True) or {}
    node_id = data.get("node_id", DEFAULT_NODE_ID)

    conn = get_connection()
    try:
        node = _ensure_node(conn, node_id)
        armed = int(bool(data["armed"])) if "armed" in data else node["armed"]
        siren_active = int(bool(data["siren_active"])) if "siren_active" in data else node["siren_active"]
        threshold = (
            _clamp_float(data["threat_threshold"], 0.30, 0.95, node["threat_threshold"])
            if "threat_threshold" in data
            else node["threat_threshold"]
        )

        if not armed:
            siren_active = 0
            op_state = "DISARMED"
        elif siren_active:
            op_state = "SIREN_ACTIVE"
        else:
            op_state = "STANDBY"

        now_str = iso_now()
        conn.execute(
            """
            UPDATE nodes
            SET armed = ?,
                siren_active = ?,
                threat_threshold = ?,
                operational_state = ?,
                pir_triggered = CASE WHEN ? = 0 THEN 0 ELSE pir_triggered END,
                last_seen = ?
            WHERE node_id = ?
            """,
            (armed, siren_active, round(threshold, 2), op_state, armed, now_str, node_id),
        )
        # If disarmed or siren silenced, resolve any lingering active GRACE_PERIOD / SIREN alerts
        if siren_active == 0 and armed == 0:
            conn.execute(
                """
                UPDATE alerts
                SET status = 'RESOLVED',
                    acknowledged_at = ?,
                    acknowledged_by = 'System Disarmed'
                WHERE node_id = ? AND status = 'GRACE_PERIOD'
                """,
                (now_str, node_id),
            )
        conn.commit()
        if bridge.is_any_connected and "armed" in data:
            try:
                bridge.send_command("ARM" if armed else "DISARM")
            except Exception:
                pass
        updated = dict(conn.execute("SELECT * FROM nodes WHERE node_id = ?", (node_id,)).fetchone())
        return jsonify({"ok": True, "node": updated})
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Exhibition Demo / Hardware Simulation Endpoint
# ---------------------------------------------------------------------------
@app.route("/api/simulate", methods=["POST"])
def api_simulate():
    data = request.get_json(silent=True) or {}
    scenario = data.get("scenario", "")
    node_id = data.get("node_id", DEFAULT_NODE_ID)

    conn = get_connection()
    try:
        node = _ensure_node(conn, node_id)
        now_str = iso_now()

        if scenario == "glass_break":
            conn.execute(
                "INSERT INTO sensor_telemetry (node_id, pir_active, acoustic_db, acoustic_class, visual_score, threat_score, power_source, battery_percent, recorded_at) VALUES (?, 1, 88.4, 'glass_break', 0.89, 0.92, ?, ?, ?)",
                (node_id, node["power_source"], node["battery_percent"], now_str),
            )
            alert_id, pkt, status, exp = _create_alert_record(
                conn,
                node,
                pir_trigger=1,
                acoustic_class="glass_break",
                acoustic_confidence=0.94,
                visual_label="motion_anomaly",
                visual_confidence=0.89,
                threat_score=0.92,
                snapshot_path="/static/snapshots/sample_glass_break.svg",
                notes="Simulated high-frequency glass break + PIR wake-up + OV2640 anomaly.",
            )
            conn.commit()
            return jsonify({"ok": True, "scenario": scenario, "alert_id": alert_id, "packet_hash": pkt, "status": status, "grace_expires_at": exp})

        elif scenario == "shout_false_positive":
            conn.execute(
                "INSERT INTO sensor_telemetry (node_id, pir_active, acoustic_db, acoustic_class, visual_score, threat_score, power_source, battery_percent, recorded_at) VALUES (?, 1, 74.2, 'shout', 0.78, 0.79, ?, ?, ?)",
                (node_id, node["power_source"], node["battery_percent"], now_str),
            )
            alert_id, pkt, status, exp = _create_alert_record(
                conn,
                node,
                pir_trigger=1,
                acoustic_class="shout",
                acoustic_confidence=0.81,
                visual_label="person_detected",
                visual_confidence=0.78,
                threat_score=0.79,
                snapshot_path="/static/snapshots/sample_shout_motion.svg",
                notes="Simulated domestic shout + entry motion. Use the 15s mobile button to neutralize.",
            )
            conn.commit()
            return jsonify({"ok": True, "scenario": scenario, "alert_id": alert_id, "packet_hash": pkt, "status": status, "grace_expires_at": exp})

        elif scenario == "power_cut":
            new_bat = max(15, int(node["battery_percent"]) - 4)
            new_volt = round(3.7 + (new_bat / 100.0) * 0.45, 2)
            _log_power_transition(conn, node, "MINI_UPS_BATTERY", new_bat, new_volt)
            conn.execute(
                "UPDATE nodes SET power_source = 'MINI_UPS_BATTERY', battery_percent = ?, battery_voltage = ?, last_seen = ? WHERE node_id = ?",
                (new_bat, new_volt, now_str, node_id),
            )
            conn.execute(
                "INSERT INTO sensor_telemetry (node_id, pir_active, acoustic_db, acoustic_class, visual_score, threat_score, power_source, battery_percent, recorded_at) VALUES (?, ?, 32.5, 'ambient', 0.05, 0.08, 'MINI_UPS_BATTERY', ?, ?)",
                (node_id, node["pir_triggered"], new_bat, now_str),
            )
            conn.commit()
            return jsonify({"ok": True, "scenario": scenario, "power_source": "MINI_UPS_BATTERY"})

        elif scenario == "restore_ac":
            _log_power_transition(conn, node, "AC_MAINS", 98, 4.14)
            conn.execute(
                "UPDATE nodes SET power_source = 'AC_MAINS', battery_percent = 98, battery_voltage = 4.14, last_seen = ? WHERE node_id = ?",
                (now_str, node_id),
            )
            conn.commit()
            return jsonify({"ok": True, "scenario": scenario, "power_source": "AC_MAINS"})

        elif scenario == "pir_wakeup":
            conn.execute(
                "UPDATE nodes SET pir_triggered = 1, operational_state = 'EVALUATING', last_threat_score = 0.42, last_visual_label = 'person_detected', last_seen = ? WHERE node_id = ?",
                (now_str, node_id),
            )
            conn.execute(
                "INSERT INTO sensor_telemetry (node_id, pir_active, acoustic_db, acoustic_class, visual_score, threat_score, power_source, battery_percent, recorded_at) VALUES (?, 1, 46.0, 'ambient', 0.48, 0.42, ?, ?, ?)",
                (node_id, node["power_source"], node["battery_percent"], now_str),
            )
            conn.commit()
            return jsonify({"ok": True, "scenario": scenario})

        elif scenario == "reset_standby":
            conn.execute(
                """
                UPDATE nodes
                SET armed = 1, siren_active = 0, pir_triggered = 0,
                    operational_state = 'STANDBY', last_acoustic_class = 'ambient',
                    last_visual_label = 'clear', last_threat_score = 0.08, last_seen = ?
                WHERE node_id = ?
                """,
                (now_str, node_id),
            )
            conn.execute(
                "UPDATE alerts SET status = 'RESOLVED', acknowledged_at = ?, acknowledged_by = 'Exhibition Reset' WHERE node_id = ? AND status IN ('GRACE_PERIOD', 'CONFIRMED_SIREN', 'AUTO_ESCALATED_SIREN')",
                (now_str, node_id),
            )
            conn.commit()
            return jsonify({"ok": True, "scenario": scenario})

        return jsonify({"error": "Unknown simulation scenario"}), 400
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# ESP32 Hardware Integration Endpoints
# ---------------------------------------------------------------------------
@app.route("/api/esp/telemetry", methods=["POST"])
def api_esp_telemetry():
    """
    Called periodically by ESP32 NodeMCU (heartbeat + sensor fusion state + Mini-UPS status).
    """
    data = request.get_json(silent=True) or {}
    node_id = data.get("node_id", DEFAULT_NODE_ID)

    conn = get_connection()
    try:
        node = _ensure_node(conn, node_id)
        now_str = iso_now()

        pir_active = 1 if data.get("pir_active") else 0
        acoustic_db = _clamp_float(data.get("acoustic_db"), 0.0, 140.0, 32.0)
        acoustic_class = str(data.get("acoustic_class", "ambient"))[:32]
        visual_label = str(data.get("visual_label", node["last_visual_label"]))[:32]
        visual_score = _clamp_float(data.get("visual_score"), 0.0, 1.0, 0.0)
        threat_score = _clamp_float(data.get("threat_score"), 0.0, 1.0, 0.0)
        power_source = str(data.get("power_source", node["power_source"]))
        if power_source not in {"AC_MAINS", "MINI_UPS_BATTERY"}:
            power_source = node["power_source"]
        battery_percent = _clamp_int(data.get("battery_percent"), 0, 100, node["battery_percent"])
        battery_voltage = _clamp_float(data.get("battery_voltage"), 2.5, 5.5, node["battery_voltage"])

        _log_power_transition(conn, node, power_source, battery_percent, battery_voltage)

        # Keep SIREN_ACTIVE or GRACE_PERIOD intact if currently active
        op_state = node["operational_state"]
        if op_state not in {"GRACE_PERIOD", "SIREN_ACTIVE", "DISARMED"}:
            op_state = "EVALUATING" if pir_active else "STANDBY"

        conn.execute(
            """
            UPDATE nodes
            SET pir_triggered = ?,
                last_acoustic_class = ?,
                last_visual_label = ?,
                last_threat_score = ?,
                power_source = ?,
                battery_percent = ?,
                battery_voltage = ?,
                operational_state = ?,
                last_seen = ?
            WHERE node_id = ?
            """,
            (
                pir_active,
                acoustic_class,
                visual_label,
                round(threat_score, 3),
                power_source,
                battery_percent,
                round(battery_voltage, 2),
                op_state,
                now_str,
                node_id,
            ),
        )
        conn.execute(
            """
            INSERT INTO sensor_telemetry (
                node_id, pir_active, acoustic_db, acoustic_class,
                visual_score, threat_score, power_source, battery_percent, recorded_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                node_id,
                pir_active,
                round(acoustic_db, 1),
                acoustic_class,
                round(visual_score, 3),
                round(threat_score, 3),
                power_source,
                battery_percent,
                now_str,
            ),
        )
        conn.commit()
        return jsonify({"ok": True, "node_id": node_id, "server_time": now_str})
    finally:
        conn.close()


@app.route("/api/esp/alert", methods=["POST"])
def api_esp_alert():
    """
    Called by ESP32 / ESP32-CAM when multi-modal evaluation finishes.
    Supports application/json (with optional image_base64) or multipart/form-data (with 'image' file).
    """
    if request.content_type and "multipart/form-data" in request.content_type:
        data = request.form
        snapshot_path = _save_uploaded_snapshot(request.files.get("image"))
    else:
        data = request.get_json(silent=True) or {}
        snapshot_path = _save_base64_snapshot(data.get("image_base64", ""))

    node_id = data.get("node_id", DEFAULT_NODE_ID)
    pir_trigger = 1 if str(data.get("pir_trigger", "1")).lower() in {"1", "true", "yes"} else 0
    acoustic_class = str(data.get("acoustic_class", "unknown"))[:32]
    acoustic_confidence = _clamp_float(data.get("acoustic_confidence"), 0.0, 1.0, 0.75)
    visual_label = str(data.get("visual_label", "motion_anomaly"))[:32]
    visual_confidence = _clamp_float(data.get("visual_confidence"), 0.0, 1.0, 0.75)
    threat_score = _clamp_float(data.get("threat_score"), 0.0, 1.0, max(acoustic_confidence, visual_confidence))
    notes = str(data.get("notes", ""))[:300]

    conn = get_connection()
    try:
        node = _ensure_node(conn, node_id)
        if not snapshot_path:
            snapshot_path = "/static/snapshots/sample_glass_break.svg" if acoustic_class == "glass_break" else "/static/snapshots/sample_shout_motion.svg"

        # Optional power update bundled inside alert packet
        if "power_source" in data:
            pwr = str(data.get("power_source"))
            if pwr in {"AC_MAINS", "MINI_UPS_BATTERY"}:
                bat = _clamp_int(data.get("battery_percent"), 0, 100, node["battery_percent"])
                volt = _clamp_float(data.get("battery_voltage"), 2.5, 5.5, node["battery_voltage"])
                _log_power_transition(conn, node, pwr, bat, volt)
                conn.execute(
                    "UPDATE nodes SET power_source = ?, battery_percent = ?, battery_voltage = ? WHERE node_id = ?",
                    (pwr, bat, round(volt, 2), node_id),
                )
                node = conn.execute("SELECT * FROM nodes WHERE node_id = ?", (node_id,)).fetchone()

        conn.execute(
            """
            INSERT INTO sensor_telemetry (
                node_id, pir_active, acoustic_db, acoustic_class,
                visual_score, threat_score, power_source, battery_percent, recorded_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                node_id,
                pir_trigger,
                _clamp_float(data.get("acoustic_db"), 0.0, 140.0, 78.0),
                acoustic_class,
                round(visual_confidence, 3),
                round(threat_score, 3),
                node["power_source"],
                node["battery_percent"],
                iso_now(),
            ),
        )

        alert_id, packet_hash, status, grace_expires_at = _create_alert_record(
            conn,
            node,
            pir_trigger=pir_trigger,
            acoustic_class=acoustic_class,
            acoustic_confidence=acoustic_confidence,
            visual_label=visual_label,
            visual_confidence=visual_confidence,
            threat_score=threat_score,
            snapshot_path=snapshot_path,
            notes=notes,
        )
        conn.commit()
        return jsonify(
            {
                "ok": True,
                "alert_id": alert_id,
                "packet_hash": packet_hash,
                "status": status,
                "grace_expires_at": grace_expires_at,
                "siren_active": 0,
            }
        ), 201
    finally:
        conn.close()


@app.route("/api/esp/snapshot", methods=["POST"])
def api_esp_snapshot():
    """
    Accepts a raw JPEG body (Content-Type: image/jpeg) or multipart file upload ('image')
    from ESP32-CAM and attaches it to the newest alert if within the last 60 seconds.
    """
    node_id = request.args.get("node_id", DEFAULT_NODE_ID)
    snapshot_path = None

    if "image" in request.files:
        snapshot_path = _save_uploaded_snapshot(request.files["image"])
    elif request.data:
        filename = f"esp_cam_{utc_now().strftime('%Y%m%d_%H%M%S_%f')}.jpg"
        filepath = os.path.join(SNAPSHOT_DIR, filename)
        with open(filepath, "wb") as f:
            f.write(request.data)
        snapshot_path = f"/static/snapshots/{filename}"

    if not snapshot_path:
        return jsonify({"error": "No image payload provided"}), 400

    conn = get_connection()
    try:
        latest = conn.execute(
            "SELECT id FROM alerts WHERE node_id = ? ORDER BY id DESC LIMIT 1", (node_id,)
        ).fetchone()
        if latest:
            conn.execute("UPDATE alerts SET snapshot_path = ? WHERE id = ?", (snapshot_path, latest["id"]))
            conn.commit()
        return jsonify({"ok": True, "snapshot_path": snapshot_path, "attached_alert_id": latest["id"] if latest else None})
    finally:
        conn.close()


@app.route("/api/esp/command", methods=["GET"])
def api_esp_command():
    """
    Polled by ESP32 NodeMCU every 1-2 seconds to check whether to arm/disarm
    or trigger/silence the 5V Relay + 12V Siren.
    """
    node_id = request.args.get("node_id", DEFAULT_NODE_ID)
    conn = get_connection()
    try:
        _ensure_node(conn, node_id)
        enforce_grace_period_expirations(conn)

        node = conn.execute("SELECT * FROM nodes WHERE node_id = ?", (node_id,)).fetchone()
        active_grace = conn.execute(
            "SELECT id, grace_expires_at FROM alerts WHERE node_id = ? AND status = 'GRACE_PERIOD' ORDER BY id DESC LIMIT 1",
            (node_id,),
        ).fetchone()

        grace_remaining = 0.0
        if active_grace:
            grace_remaining = max(0.0, (parse_iso(active_grace["grace_expires_at"]) - utc_now()).total_seconds())

        return jsonify(
            {
                "node_id": node["node_id"],
                "armed": node["armed"],
                "siren_active": node["siren_active"],
                "operational_state": node["operational_state"],
                "threat_threshold": node["threat_threshold"],
                "grace_period_seconds": node["grace_period_seconds"],
                "active_alert_id": active_grace["id"] if active_grace else None,
                "grace_remaining_seconds": round(grace_remaining, 1),
            }
        )
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# USB Serial Bridge Endpoints (for PROTECT-ESP32 Firmware v0.1.0)
# ---------------------------------------------------------------------------
@app.route("/api/serial/ports", methods=["GET"])
def api_serial_ports():
    return jsonify({"ports": list_serial_ports(), "status": bridge.status()})


@app.route("/api/serial/status", methods=["GET"])
def api_serial_status():
    return jsonify(bridge.status())


@app.route("/api/serial/connect", methods=["POST"])
def api_serial_connect():
    data = request.get_json(silent=True) or {}
    port = str(data.get("port") or "").strip()
    baudrate = _clamp_int(data.get("baudrate"), 9600, 921600, 115200)
    if not port:
        return jsonify({"error": "Please select a COM port (e.g. COM3)."}), 400
    try:
        st = bridge.connect(port, baudrate=baudrate)
        return jsonify({"ok": True, "status": st})
    except Exception as exc:
        return jsonify({"error": f"Failed to open {port}: {exc}"}), 400


@app.route("/api/serial/disconnect", methods=["POST"])
def api_serial_disconnect():
    st = bridge.disconnect()
    return jsonify({"ok": True, "status": st})


@app.route("/api/serial/command", methods=["POST"])
def api_serial_command():
    data = request.get_json(silent=True) or {}
    cmd = str(data.get("command") or "").strip().upper()
    if cmd not in {"ARM", "DISARM", "STATUS"}:
        return jsonify({"error": "Command must be ARM, DISARM, or STATUS."}), 400
    try:
        bridge.send_command(cmd)
        return jsonify({"ok": True, "sent": cmd, "status": bridge.status()})
    except Exception as exc:
        return jsonify({"error": str(exc)}), 400


@app.route("/api/esp/serial_relay", methods=["POST"])
def api_esp_serial_relay():
    """
    Receives forwarded USB Serial lines from a laptop running usb_to_render.py
    and returns queued ARM/DISARM/STATUS commands for the ESP32.
    """
    data = request.get_json(silent=True) or {}
    port = str(data.get("port") or "COM3").strip()
    lines = data.get("lines") or []
    if data.get("line"):
        lines = [data["line"], *lines]

    cmds = bridge.remote_heartbeat(port)
    for raw_line in lines:
        text = str(raw_line).strip()
        if text:
            bridge.process_line(text)
    return jsonify({"ok": True, "commands": cmds})


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 3001))
    app.run(host="0.0.0.0", port=port, debug=False)
