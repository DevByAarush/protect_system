"""
P.R.O.T.E.C.T. USB-to-Render Relay
Reads JSON events from the ESP32 plugged into your laptop's USB port (e.g. COM3)
and forwards them live to https://protect-system.onrender.com while sending
ARM / DISARM / STATUS commands from the website back down to the ESP32.

Usage:
    python usb_to_render.py
    python usb_to_render.py --port COM3 --url https://protect-system.onrender.com
"""

import argparse
import json
import sys
import time
import urllib.error
import urllib.request

import serial
import serial.tools.list_ports

DEFAULT_URL = "https://protect-system.onrender.com"


def detect_esp_port() -> str | None:
    ports = list(serial.tools.list_ports.comports())
    if not ports:
        return None
    for p in ports:
        desc = (p.description or "").lower()
        if any(k in desc for k in ("cp210", "uart", "ch340", "usb serial")):
            return p.device
    return ports[0].device


def post_relay(base_url: str, port: str, lines: list[str]) -> list[str]:
    endpoint = base_url.rstrip("/") + "/api/esp/serial_relay"
    payload = json.dumps({"port": port, "lines": lines}).encode("utf-8")
    req = urllib.request.Request(
        endpoint,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=8) as resp:
        body = json.loads(resp.read().decode("utf-8"))
        return body.get("commands") or []


def main() -> None:
    parser = argparse.ArgumentParser(description="Relay ESP32 USB Serial to Render")
    parser.add_argument("--port", default="", help="COM port (auto-detected if omitted)")
    parser.add_argument("--baud", type=int, default=115200, help="Baud rate (default 115200)")
    parser.add_argument("--url", default=DEFAULT_URL, help="Render app URL")
    args = parser.parse_args()

    port = args.port or detect_esp_port()
    if not port:
        print("[ERROR] No COM port detected. Plug in the ESP32 via USB and retry.")
        sys.exit(1)

    print(f"[P.R.O.T.E.C.T.] Opening {port} @ {args.baud} baud...")
    ser = serial.Serial(port=port, baudrate=args.baud, timeout=0.2, dsrdtr=False, rtscts=False)
    try:
        ser.dtr = False
        ser.rts = False
    except Exception:
        pass

    print(f"[P.R.O.T.E.C.T.] Relaying live to {args.url} (Press Ctrl+C to stop)")
    time.sleep(0.4)
    ser.write(b"STATUS\n")
    ser.flush()

    pending_lines: list[str] = []
    last_sync = 0.0

    try:
        while True:
            while ser.in_waiting > 0:
                raw = ser.readline()
                line = raw.decode("utf-8", errors="replace").strip()
                if line:
                    print(f"[ESP32] {line}")
                    pending_lines.append(line)

            now = time.monotonic()
            if pending_lines or (now - last_sync >= 1.0):
                batch = pending_lines[:]
                pending_lines.clear()
                try:
                    cmds = post_relay(args.url, port, batch)
                    last_sync = now
                    for cmd in cmds:
                        print(f"[RENDER -> ESP32] {cmd}")
                        ser.write((cmd.strip() + "\n").encode("utf-8"))
                        ser.flush()
                except urllib.error.URLError as exc:
                    print(f"[WARN] Network/Render unreachable: {exc}")
                    # Keep unsent lines up to 50 max
                    pending_lines = (batch + pending_lines)[-50:]
                    time.sleep(1.5)
                except Exception as exc:
                    print(f"[WARN] Relay error: {exc}")
                    time.sleep(1.0)

            time.sleep(0.05)
    except KeyboardInterrupt:
        print("\n[P.R.O.T.E.C.T.] Relay stopped.")
    finally:
        ser.close()


if __name__ == "__main__":
    main()
