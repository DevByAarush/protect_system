# P.R.O.T.E.C.T. System — Web Command Center & Flask/SQL Backend

**Perimeter Real-time Observation, Threat Evaluation & Classification Technology**  
*"Because true safety requires a P.R.O.T.E.C.T. that never sleeps."*

## Tech Stack
- **Frontend:** HTML5, CSS3, Bootstrap 5, Vanilla JavaScript
- **Backend:** Python Flask (`app.py`)
- **Database:** SQLite (`protect.db` initialized from `schema.sql` via `db.py`)

## Quick Start
```powershell
cd C:\Users\Aarush\.gemini\antigravity\scratch\protect_system
python app.py
```
Then open `http://127.0.0.1:5000` (or your LAN IP `http://<YOUR_PC_IP>:5000` from a phone/ESP32 on the same Wi-Fi).

---

## ESP32 Hardware Integration Endpoints

Point your friend's ESP32 NodeMCU / ESP32-CAM HTTP client to `http://<PC_LAN_IP>:5000`:

### 1. Heartbeat & Sensor Telemetry (`POST /api/esp/telemetry`)
```json
{
  "node_id": "PROTECT-NODE-01",
  "pir_active": 1,
  "acoustic_db": 48.5,
  "acoustic_class": "ambient",
  "visual_score": 0.14,
  "threat_score": 0.18,
  "power_source": "AC_MAINS",
  "battery_percent": 96,
  "battery_voltage": 4.10
}
```
*Note:* Switching `power_source` to `"MINI_UPS_BATTERY"` automatically logs a `POWER_CUT_DETECTED` event in SQLite.

### 2. Multi-Modal Threat Alert (`POST /api/esp/alert`)
Supports **JSON** (with optional `image_base64`) or **multipart/form-data** (with JPEG `image` field):
```json
{
  "node_id": "PROTECT-NODE-01",
  "pir_trigger": 1,
  "acoustic_class": "glass_break",
  "acoustic_confidence": 0.94,
  "visual_label": "motion_anomaly",
  "visual_confidence": 0.88,
  "threat_score": 0.91,
  "power_source": "AC_MAINS",
  "battery_percent": 96,
  "image_base64": ""
}
```
If `threat_score >= threat_threshold`, Flask logs an alert in `GRACE_PERIOD` for **15 seconds**. If not dismissed via the web/mobile UI within 15s, it automatically escalates to `AUTO_ESCALATED_SIREN` and sets `siren_active = 1`.

### 3. ESP32-CAM Snapshot Upload (`POST /api/esp/snapshot`)
Send raw `image/jpeg` body or multipart `image` file to attach a frame to the latest alert.

### 4. ESP32 Siren & Arming Poll (`GET /api/esp/command?node_id=PROTECT-NODE-01`)
Returns:
```json
{
  "node_id": "PROTECT-NODE-01",
  "armed": 1,
  "siren_active": 0,
  "operational_state": "STANDBY",
  "threat_threshold": 0.7,
  "grace_period_seconds": 15,
  "active_alert_id": null,
  "grace_remaining_seconds": 0.0
}
```
When `siren_active == 1`, energize the 5V Relay + 12V Siren!
