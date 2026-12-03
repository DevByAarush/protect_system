import hashlib
import os
import sqlite3
from datetime import datetime, timedelta, timezone

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "protect.db")
SCHEMA_PATH = os.path.join(BASE_DIR, "schema.sql")

DEFAULT_NODE_ID = "protect-esp32-01"


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def iso_now(dt: datetime | None = None) -> str:
    return (dt or utc_now()).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(ts: str) -> datetime:
    if ts.endswith("Z"):
        ts = ts[:-1] + "+00:00"
    return datetime.fromisoformat(ts)


def generate_packet_hash(node_id: str, threat_score: float, created_at: str) -> str:
    raw = f"{node_id}|{threat_score:.4f}|{created_at}|PROTECT-AES256-EDGE"
    return "PKT-" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12].upper()


def get_connection() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


def _ensure_migrations(conn: sqlite3.Connection) -> None:
    """Ensure older protect.db instances gain new ESP32 serial columns cleanly."""
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(nodes)").fetchall()}
    additions = [
        ("door_state", "TEXT NOT NULL DEFAULT 'closed'"),
        ("pir1_state", "TEXT NOT NULL DEFAULT 'clear'"),
        ("pir2_state", "TEXT NOT NULL DEFAULT 'clear'"),
        ("firmware_version", "TEXT NOT NULL DEFAULT '0.1.0'"),
        ("serial_connected", "INTEGER NOT NULL DEFAULT 0"),
        ("serial_port", "TEXT NOT NULL DEFAULT ''"),
    ]
    for col_name, col_def in additions:
        if col_name not in cols:
            conn.execute(f"ALTER TABLE nodes ADD COLUMN {col_name} {col_def}")


def init_db() -> None:
    with open(SCHEMA_PATH, "r", encoding="utf-8") as f:
        schema_sql = f.read()

    conn = get_connection()
    try:
        conn.executescript(schema_sql)
        _ensure_migrations(conn)
        row = conn.execute("SELECT COUNT(*) AS cnt FROM nodes WHERE node_id = ?", (DEFAULT_NODE_ID,)).fetchone()
        if row["cnt"] == 0:
            seed_initial_data(conn)
        conn.commit()
    finally:
        conn.close()


def seed_initial_data(conn: sqlite3.Connection) -> None:
    now = utc_now()
    now_iso = iso_now(now)

    conn.execute(
        """
        INSERT OR IGNORE INTO nodes (
            node_id, name, location, armed, operational_state, siren_active,
            door_state, pir1_state, pir2_state, firmware_version,
            serial_connected, serial_port,
            power_source, battery_percent, battery_voltage, pir_triggered,
            last_acoustic_class, last_visual_label, last_threat_score,
            threat_threshold, grace_period_seconds, api_key, last_seen
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            DEFAULT_NODE_ID,
            "Primary Perimeter Sentinel",
            "Main Door & Dual PIR Zone",
            0,
            "DISARMED",
            0,
            "closed",
            "clear",
            "clear",
            "0.1.0",
            0,
            "",
            "AC_MAINS",
            98,
            4.14,
            0,
            "ambient",
            "clear",
            0.09,
            0.70,
            15,
            "protect-esp32-key",
            now_iso,
        ),
    )

    t1 = now - timedelta(hours=3, minutes=18)
    t1_exp = t1 + timedelta(seconds=15)
    t1_ack = t1 + timedelta(seconds=7)

    t2 = now - timedelta(minutes=42)
    t2_exp = t2 + timedelta(seconds=15)
    t2_ack = t2 + timedelta(seconds=15)

    seeded_alerts = [
        (
            DEFAULT_NODE_ID,
            generate_packet_hash(DEFAULT_NODE_ID, 0.78, iso_now(t1)),
            1,
            "shout",
            0.76,
            "person_detected",
            0.82,
            0.78,
            "/static/snapshots/sample_shout_motion.svg",
            "DISMISSED_FALSE_POSITIVE",
            "AC_MAINS",
            iso_now(t1),
            iso_now(t1_exp),
            iso_now(t1_ack),
            "Mobile Grace Button (Owner)",
            "Verified domestic voice / family arrival within 15s grace window.",
        ),
        (
            DEFAULT_NODE_ID,
            generate_packet_hash(DEFAULT_NODE_ID, 0.91, iso_now(t2)),
            1,
            "glass_break",
            0.94,
            "motion_anomaly",
            0.88,
            0.91,
            "/static/snapshots/sample_glass_break.svg",
            "RESOLVED",
            "MINI_UPS_BATTERY",
            iso_now(t2),
            iso_now(t2_exp),
            iso_now(t2_ack + timedelta(minutes=2)),
            "Security Operator",
            "Triggered during simulated AC power cut; Mini-UPS kept node online.",
        ),
    ]

    conn.executemany(
        """
        INSERT INTO alerts (
            node_id, packet_hash, pir_trigger, acoustic_class, acoustic_confidence,
            visual_label, visual_confidence, threat_score, snapshot_path, status,
            power_source_at_event, created_at, grace_expires_at, acknowledged_at,
            acknowledged_by, notes
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        seeded_alerts,
    )

    telemetry_samples = [
        (0, 31.4, "ambient", 0.04, 0.07, "AC_MAINS", 98, 25),
        (0, 33.1, "ambient", 0.05, 0.08, "AC_MAINS", 98, 20),
        (1, 58.6, "shout", 0.42, 0.48, "AC_MAINS", 98, 15),
        (0, 34.0, "ambient", 0.08, 0.11, "AC_MAINS", 98, 10),
        (0, 30.8, "ambient", 0.03, 0.06, "AC_MAINS", 98, 5),
        (0, 31.9, "ambient", 0.05, 0.09, "AC_MAINS", 98, 1),
    ]
    for pir, db_lvl, ac_cls, vis, score, pwr, bat, mins_ago in telemetry_samples:
        conn.execute(
            """
            INSERT INTO sensor_telemetry (
                node_id, pir_active, acoustic_db, acoustic_class,
                visual_score, threat_score, power_source, battery_percent, recorded_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                DEFAULT_NODE_ID,
                pir,
                db_lvl,
                ac_cls,
                vis,
                score,
                pwr,
                bat,
                iso_now(now - timedelta(minutes=mins_ago)),
            ),
        )

    power_samples = [
        (
            DEFAULT_NODE_ID,
            "POWER_CUT_DETECTED",
            "MINI_UPS_BATTERY",
            94,
            4.05,
            "AC mains drop detected. 5V Mini-UPS & 3.7V 18650 Li-ion switched seamlessly in <10ms.",
            iso_now(now - timedelta(minutes=44)),
        ),
        (
            DEFAULT_NODE_ID,
            "AC_RESTORED",
            "AC_MAINS",
            98,
            4.14,
            "Mains power restored. 18650 Li-ion cell charging via Mini-UPS.",
            iso_now(now - timedelta(minutes=37)),
        ),
    ]
    conn.executemany(
        """
        INSERT INTO power_events (
            node_id, event_type, power_source, battery_percent,
            battery_voltage, details, occurred_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        power_samples,
    )


def enforce_grace_period_expirations(conn: sqlite3.Connection) -> list[int]:
    """
    Checks any alert in GRACE_PERIOD whose 15s grace window has elapsed.
    Automatically escalates unacknowledged threats to AUTO_ESCALATED_SIREN
    and activates the physical siren state on the node.
    """
    now = utc_now()
    now_str = iso_now(now)
    rows = conn.execute(
        "SELECT id, node_id, grace_expires_at FROM alerts WHERE status = 'GRACE_PERIOD'"
    ).fetchall()

    escalated_ids: list[int] = []
    for row in rows:
        expires_at = parse_iso(row["grace_expires_at"])
        if now >= expires_at:
            conn.execute(
                """
                UPDATE alerts
                SET status = 'AUTO_ESCALATED_SIREN',
                    acknowledged_at = ?,
                    acknowledged_by = 'System Auto-Escalation (15s Timeout)',
                    notes = COALESCE(notes || ' ', '') || 'Grace period expired without dismissal; siren triggered.'
                WHERE id = ?
                """,
                (now_str, row["id"]),
            )
            conn.execute(
                """
                UPDATE nodes
                SET siren_active = 1,
                    operational_state = CASE WHEN armed = 1 THEN 'SIREN_ACTIVE' ELSE operational_state END
                WHERE node_id = ?
                """,
                (row["node_id"],),
            )
            escalated_ids.append(row["id"])

    if escalated_ids:
        conn.commit()
    return escalated_ids
