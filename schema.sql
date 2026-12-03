-- P.R.O.T.E.C.T. System SQLite Database Schema
-- Matches PROTECT-ESP32 firmware (protect-esp32-01) + Web Command Center

PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS nodes (
    node_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    location TEXT NOT NULL,
    armed INTEGER NOT NULL DEFAULT 1,
    operational_state TEXT NOT NULL DEFAULT 'STANDBY',
    siren_active INTEGER NOT NULL DEFAULT 0,
    door_state TEXT NOT NULL DEFAULT 'closed',
    pir1_state TEXT NOT NULL DEFAULT 'clear',
    pir2_state TEXT NOT NULL DEFAULT 'clear',
    firmware_version TEXT NOT NULL DEFAULT '0.1.0',
    serial_connected INTEGER NOT NULL DEFAULT 0,
    serial_port TEXT NOT NULL DEFAULT '',
    power_source TEXT NOT NULL DEFAULT 'AC_MAINS',
    battery_percent INTEGER NOT NULL DEFAULT 98,
    battery_voltage REAL NOT NULL DEFAULT 4.14,
    pir_triggered INTEGER NOT NULL DEFAULT 0,
    last_acoustic_class TEXT NOT NULL DEFAULT 'ambient',
    last_visual_label TEXT NOT NULL DEFAULT 'clear',
    last_threat_score REAL NOT NULL DEFAULT 0.08,
    threat_threshold REAL NOT NULL DEFAULT 0.70,
    grace_period_seconds INTEGER NOT NULL DEFAULT 15,
    api_key TEXT NOT NULL DEFAULT 'protect-esp32-key',
    last_seen TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS alerts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    node_id TEXT NOT NULL,
    packet_hash TEXT NOT NULL,
    pir_trigger INTEGER NOT NULL DEFAULT 1,
    acoustic_class TEXT NOT NULL,
    acoustic_confidence REAL NOT NULL DEFAULT 0.0,
    visual_label TEXT NOT NULL,
    visual_confidence REAL NOT NULL DEFAULT 0.0,
    threat_score REAL NOT NULL,
    snapshot_path TEXT,
    status TEXT NOT NULL,
    power_source_at_event TEXT NOT NULL DEFAULT 'AC_MAINS',
    created_at TEXT NOT NULL,
    grace_expires_at TEXT NOT NULL,
    acknowledged_at TEXT,
    acknowledged_by TEXT,
    notes TEXT,
    FOREIGN KEY (node_id) REFERENCES nodes(node_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS esp_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id TEXT NOT NULL,
    device_id TEXT NOT NULL,
    firmware_version TEXT NOT NULL,
    event_type TEXT NOT NULL,
    sensor_id TEXT NOT NULL,
    sensor_type TEXT NOT NULL,
    state TEXT NOT NULL,
    uptime_ms INTEGER NOT NULL DEFAULT 0,
    received_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sensor_telemetry (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    node_id TEXT NOT NULL,
    pir_active INTEGER NOT NULL DEFAULT 0,
    acoustic_db REAL NOT NULL DEFAULT 32.0,
    acoustic_class TEXT NOT NULL DEFAULT 'ambient',
    visual_score REAL NOT NULL DEFAULT 0.0,
    threat_score REAL NOT NULL DEFAULT 0.0,
    power_source TEXT NOT NULL DEFAULT 'AC_MAINS',
    battery_percent INTEGER NOT NULL DEFAULT 98,
    recorded_at TEXT NOT NULL,
    FOREIGN KEY (node_id) REFERENCES nodes(node_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS power_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    node_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    power_source TEXT NOT NULL,
    battery_percent INTEGER NOT NULL,
    battery_voltage REAL NOT NULL,
    details TEXT NOT NULL,
    occurred_at TEXT NOT NULL,
    FOREIGN KEY (node_id) REFERENCES nodes(node_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_alerts_status_created ON alerts(status, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_esp_events_time ON esp_events(id DESC);
CREATE INDEX IF NOT EXISTS idx_telemetry_node_time ON sensor_telemetry(node_id, recorded_at DESC);
CREATE INDEX IF NOT EXISTS idx_power_events_time ON power_events(occurred_at DESC);
