(() => {
    "use strict";

    const NODE_ID = "protect-esp32-01";
    let currentData = null;
    let currentFilter = "ALL";
    let graceRemaining = 0;
    let graceTotal = 15;
    let graceAlertId = null;
    let lastTickTs = Date.now();
    let thresholdDirty = false;
    let snapshotModalInstance = null;

    // DOM Elements
    const el = (id) => document.getElementById(id);

    function showToast(message, variant = "info") {
        const container = el("toastContainer");
        const toastEl = document.createElement("div");
        toastEl.className = `toast align-items-center text-bg-${variant} border-0`;
        toastEl.setAttribute("role", "alert");
        toastEl.innerHTML = `
            <div class="d-flex">
                <div class="toast-body fw-semibold">${escapeHtml(message)}</div>
                <button type="button" class="btn-close btn-close-white me-2 m-auto" data-bs-dismiss="toast"></button>
            </div>
        `;
        container.appendChild(toastEl);
        const toast = new bootstrap.Toast(toastEl, { delay: 3200 });
        toast.show();
        toastEl.addEventListener("hidden.bs.toast", () => toastEl.remove());
    }

    function escapeHtml(str) {
        return String(str ?? "")
            .replace(/&/g, "&amp;")
            .replace(/</g, "&lt;")
            .replace(/>/g, "&gt;")
            .replace(/"/g, "&quot;");
    }

    function formatLocalTime(isoStr) {
        if (!isoStr) return "--";
        const d = new Date(isoStr);
        if (Number.isNaN(d.getTime())) return isoStr;
        return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
    }

    function formatDateTime(isoStr) {
        if (!isoStr) return "--";
        const d = new Date(isoStr);
        if (Number.isNaN(d.getTime())) return isoStr;
        return d.toLocaleString([], {
            month: "short",
            day: "numeric",
            hour: "2-digit",
            minute: "2-digit",
            second: "2-digit",
        });
    }

    async function apiFetch(url, options = {}) {
        const res = await fetch(url, {
            headers: { "Content-Type": "application/json", ...(options.headers || {}) },
            ...options,
        });
        const json = await res.json();
        if (!res.ok) {
            throw new Error(json.error || `HTTP ${res.status}`);
        }
        return json;
    }

    function updateOperationalPill(state) {
        const pill = el("operationalStatePill");
        const text = el("operationalStateText");
        pill.className = "status-pill";
        const map = {
            STANDBY: ["state-standby", "STANDBY (ARMED)"],
            WAKEUP: ["state-evaluating", "PIR WAKE-UP"],
            EVALUATING: ["state-evaluating", "EVALUATING FUSION"],
            GRACE_PERIOD: ["state-grace", "15s GRACE PERIOD"],
            SIREN_ACTIVE: ["state-siren", "12V SIREN ACTIVE"],
            DISARMED: ["state-disarmed", "DISARMED"],
        };
        const [cls, label] = map[state] || ["state-standby", state || "STANDBY"];
        pill.classList.add(cls);
        text.textContent = label;
    }

    function renderNodeControls(node) {
        el("navNodeBadge").textContent = node.node_id;
        el("lastSeenText").textContent = formatLocalTime(node.last_seen);
        updateOperationalPill(node.operational_state);

        // Arm/Disarm button
        const btnArm = el("btnToggleArm");
        if (node.armed) {
            btnArm.className = "btn btn-sm btn-success fw-semibold";
            btnArm.innerHTML = `<i class="bi bi-lock-fill me-1"></i>Armed`;
        } else {
            btnArm.className = "btn btn-sm btn-outline-secondary fw-semibold";
            btnArm.innerHTML = `<i class="bi bi-unlock me-1"></i>Disarmed`;
        }

        // Siren button
        const btnSiren = el("btnToggleSiren");
        if (node.siren_active) {
            btnSiren.className = "btn btn-sm btn-danger fw-semibold";
            btnSiren.innerHTML = `<i class="bi bi-volume-up-fill me-1"></i>Silence Siren`;
        } else {
            btnSiren.className = "btn btn-sm btn-outline-danger fw-semibold";
            btnSiren.innerHTML = `<i class="bi bi-megaphone-fill me-1"></i>Test Siren`;
        }

        el("sirenActiveBanner").classList.toggle("d-none", !node.siren_active);

        // Multi-Modal KPI Cards
        const pirVal = el("pirStatusVal");
        const pirSub = el("pirStatusSub");
        if (node.pir_triggered) {
            pirVal.textContent = "MOTION WAKE-UP";
            pirVal.className = "metric-value mt-2 text-warning";
            pirSub.textContent = "HC-SR501 interrupt woke ESP32-CAM & I2S mic";
        } else if (!node.armed) {
            pirVal.textContent = "IDLE (DISARMED)";
            pirVal.className = "metric-value mt-2 text-secondary";
            pirSub.textContent = "Node disarmed by operator";
        } else {
            pirVal.textContent = "LOW-POWER SLEEP";
            pirVal.className = "metric-value mt-2 text-success";
            pirSub.textContent = "Monitoring thermal radiation for wake-up trigger";
        }

        const acClass = (node.last_acoustic_class || "ambient").toUpperCase().replace("_", " ");
        const acEl = el("acousticClassVal");
        acEl.textContent = acClass;
        acEl.className = "metric-value mt-2 text-uppercase " +
            (node.last_acoustic_class === "glass_break" ? "text-danger" :
             node.last_acoustic_class === "shout" ? "text-warning" : "text-light");

        const visLabel = (node.last_visual_label || "clear").toUpperCase().replace("_", " ");
        const visEl = el("visualLabelVal");
        visEl.textContent = visLabel;
        visEl.className = "metric-value mt-2 text-uppercase " +
            (node.last_visual_label === "motion_anomaly" ? "text-danger" :
             node.last_visual_label === "person_detected" ? "text-warning" : "text-success");

        const scorePct = Math.round((node.last_threat_score || 0) * 100);
        el("threatScoreVal").textContent = `${scorePct}%`;
        el("fusionScoreReadout").textContent = `${Number(node.last_threat_score || 0).toFixed(2)} / 1.00`;

        const fusionBar = el("fusionProgressBar");
        fusionBar.style.width = `${scorePct}%`;
        fusionBar.className = "progress-bar " +
            (node.last_threat_score >= node.threat_threshold ? "bg-danger" :
             node.last_threat_score >= 0.4 ? "bg-warning" : "bg-success");

        if (!thresholdDirty) {
            el("thresholdRange").value = Number(node.threat_threshold).toFixed(2);
            el("thresholdReadout").textContent = `${Math.round(node.threat_threshold * 100)}%`;
        }

        // Power Fail-Safe Card
        const pwrBadge = el("powerBadge");
        const batBar = el("batteryBar");
        el("batteryPctVal").textContent = `${node.battery_percent}%`;
        el("batteryVoltVal").textContent = `${Number(node.battery_voltage).toFixed(2)}V`;
        batBar.style.width = `${node.battery_percent}%`;

        if (node.power_source === "MINI_UPS_BATTERY") {
            pwrBadge.className = "badge text-bg-warning";
            pwrBadge.textContent = "MINI-UPS BACKUP";
            batBar.className = "progress-bar bg-warning";
        } else {
            pwrBadge.className = "badge text-bg-success";
            pwrBadge.textContent = "AC MAINS";
            batBar.className = "progress-bar bg-success";
        }
    }

    function renderGraceBanner(activeAlert, graceSeconds) {
        const banner = el("gracePeriodBanner");
        if (!activeAlert) {
            banner.classList.add("d-none");
            graceAlertId = null;
            graceRemaining = 0;
            return;
        }

        banner.classList.remove("d-none");
        graceTotal = graceSeconds || 15;
        if (graceAlertId !== activeAlert.id) {
            graceAlertId = activeAlert.id;
            graceRemaining = Number(activeAlert.remaining_seconds ?? graceTotal);
            lastTickTs = Date.now();
        } else {
            // Re-sync gently with server remaining time
            const serverRem = Number(activeAlert.remaining_seconds ?? 0);
            if (Math.abs(serverRem - graceRemaining) > 1.2) {
                graceRemaining = serverRem;
            }
        }

        el("gracePacketHash").textContent = activeAlert.packet_hash;
        const scorePct = Math.round(activeAlert.threat_score * 100);
        el("graceHeadline").textContent =
            `Threat Score ${scorePct}% (${activeAlert.acoustic_class.replace("_", " ").toUpperCase()} + ${activeAlert.visual_label.replace("_", " ").toUpperCase()})`;
        el("graceDetails").textContent =
            activeAlert.notes ||
            "Confirm if this was everyday domestic noise to prevent 12V siren escalation.";

        updateGraceCountdownUI();
    }

    function updateGraceCountdownUI() {
        if (!graceAlertId) return;
        const secs = Math.max(0, Math.ceil(graceRemaining));
        const pct = Math.max(0, Math.min(100, (graceRemaining / graceTotal) * 100));
        el("graceCountdownNum").textContent = String(secs);
        el("graceProgressBar").style.width = `${pct}%`;
    }

    function renderSparkline(telemetry, threshold) {
        const svg = el("telemetrySparkline");
        if (!telemetry || telemetry.length === 0) {
            svg.innerHTML = `<text x="300" y="55" text-anchor="middle" fill="#64748b" font-size="12">No telemetry data yet</text>`;
            return;
        }

        // Update latest acoustic dB from last telemetry sample
        const latest = telemetry[telemetry.length - 1];
        if (latest && latest.acoustic_db !== undefined) {
            el("acousticDbVal").textContent = `${Number(latest.acoustic_db).toFixed(1)} dB`;
        }

        const w = 600;
        const h = 100;
        const padX = 8;
        const padY = 10;
        const innerW = w - padX * 2;
        const innerH = h - padY * 2;

        const pts = telemetry.map((item, idx) => {
            const x = telemetry.length === 1 ? w / 2 : padX + (idx / (telemetry.length - 1)) * innerW;
            const y = padY + (1 - Math.max(0, Math.min(1, item.threat_score))) * innerH;
            return { x, y, score: item.threat_score };
        });

        const pathD = pts.map((p, i) => `${i === 0 ? "M" : "L"} ${p.x.toFixed(1)} ${p.y.toFixed(1)}`).join(" ");
        const areaD = `${pathD} L ${pts[pts.length - 1].x.toFixed(1)} ${h - padY} L ${pts[0].x.toFixed(1)} ${h - padY} Z`;
        const threshY = (padY + (1 - threshold) * innerH).toFixed(1);

        const circles = pts
            .map((p) => {
                const color = p.score >= threshold ? "#ef4444" : "#38bdf8";
                return `<circle cx="${p.x.toFixed(1)}" cy="${p.y.toFixed(1)}" r="3.2" fill="${color}" />`;
            })
            .join("");

        svg.innerHTML = `
            <defs>
                <linearGradient id="sparkFill" x1="0" y1="0" x2="0" y2="1">
                    <stop offset="0%" stop-color="#38bdf8" stop-opacity="0.35"/>
                    <stop offset="100%" stop-color="#38bdf8" stop-opacity="0.02"/>
                </linearGradient>
            </defs>
            <line x1="${padX}" y1="${threshY}" x2="${w - padX}" y2="${threshY}" stroke="#f59e0b" stroke-width="1.2" stroke-dasharray="5 4" opacity="0.8"/>
            <text x="${w - padX - 4}" y="${Math.max(12, Number(threshY) - 4)}" text-anchor="end" fill="#fbbf24" font-size="10" font-family="monospace">THRESHOLD ${Math.round(threshold * 100)}%</text>
            <path d="${areaD}" fill="url(#sparkFill)"/>
            <path d="${pathD}" fill="none" stroke="#38bdf8" stroke-width="2.2" stroke-linejoin="round"/>
            ${circles}
        `;
    }

    function statusBadgeHtml(status) {
        const map = {
            GRACE_PERIOD: `<span class="badge text-bg-warning">GRACE PERIOD</span>`,
            DISMISSED_FALSE_POSITIVE: `<span class="badge text-bg-success">FALSE + NEUTRALIZED</span>`,
            CONFIRMED_SIREN: `<span class="badge text-bg-danger">CONFIRMED SIREN</span>`,
            AUTO_ESCALATED_SIREN: `<span class="badge text-bg-danger">AUTO SIREN (15s)</span>`,
            RESOLVED: `<span class="badge bg-secondary bg-opacity-50 text-light">RESOLVED</span>`,
        };
        return map[status] || `<span class="badge bg-secondary">${escapeHtml(status)}</span>`;
    }

    function renderAlertsTable(alerts) {
        const tbody = el("alertsTableBody");
        const filtered = (alerts || []).filter((a) => {
            if (currentFilter === "FALSE_POS") return a.status === "DISMISSED_FALSE_POSITIVE";
            if (currentFilter === "ESCALATED") {
                return a.status === "CONFIRMED_SIREN" || a.status === "AUTO_ESCALATED_SIREN" || a.status === "GRACE_PERIOD";
            }
            return true;
        });

        // Update latest snapshot preview from newest alert with a frame
        const withSnap = (alerts || []).find((a) => a.snapshot_path);
        if (withSnap) {
            el("latestSnapshotImg").src = withSnap.snapshot_path;
            el("latestSnapLabel").textContent = withSnap.packet_hash;
            el("latestSnapMeta").textContent = `${withSnap.acoustic_class.toUpperCase()} // ${Math.round(withSnap.threat_score * 100)}%`;
        }

        if (filtered.length === 0) {
            tbody.innerHTML = `<tr><td colspan="6" class="text-center text-secondary py-4">No matching alert packets in SQLite.</td></tr>`;
            return;
        }

        tbody.innerHTML = filtered
            .map((a) => {
                const snapSrc = a.snapshot_path || "/static/snapshots/sample_shout_motion.svg";
                const scorePct = Math.round(a.threat_score * 100);
                const scoreColor = scorePct >= 70 ? "text-danger" : scorePct >= 45 ? "text-warning" : "text-info";
                const pwrIcon = a.power_source_at_event === "MINI_UPS_BATTERY"
                    ? `<span class="badge bg-warning bg-opacity-25 text-warning ms-1" title="Mini-UPS Battery">UPS</span>`
                    : "";

                let actionsHtml = `<button class="btn btn-sm btn-outline-secondary py-0 px-2 inspect-snap-btn" data-alert-id="${a.id}" title="Inspect Frame"><i class="bi bi-zoom-in"></i></button>`;
                if (a.status === "GRACE_PERIOD") {
                    actionsHtml = `
                        <div class="d-flex gap-1">
                            <button class="btn btn-sm btn-success py-0 px-2 verify-action-btn" data-id="${a.id}" data-action="dismiss" title="Dismiss False Positive"><i class="bi bi-check-lg"></i></button>
                            <button class="btn btn-sm btn-danger py-0 px-2 verify-action-btn" data-id="${a.id}" data-action="confirm_siren" title="Sound Siren"><i class="bi bi-megaphone"></i></button>
                        </div>`;
                } else if (a.status === "CONFIRMED_SIREN" || a.status === "AUTO_ESCALATED_SIREN") {
                    actionsHtml = `
                        <button class="btn btn-sm btn-outline-light py-0 px-2 verify-action-btn" data-id="${a.id}" data-action="resolve">Resolve</button>`;
                }

                return `
                    <tr>
                        <td>
                            <img src="${escapeHtml(snapSrc)}" class="thumb-snap inspect-snap-btn" data-alert-id="${a.id}" alt="Snapshot">
                        </td>
                        <td>
                            <div class="font-mono fw-semibold text-info small">${escapeHtml(a.packet_hash)}${pwrIcon}</div>
                            <div class="small text-secondary">${formatDateTime(a.created_at)}</div>
                        </td>
                        <td>
                            <div class="small">
                                <span class="badge bg-dark border border-secondary border-opacity-50 me-1">PIR:${a.pir_trigger ? "HIGH" : "LOW"}</span>
                                <span class="badge bg-dark border border-secondary border-opacity-50 me-1">${escapeHtml(a.acoustic_class)}</span>
                                <span class="badge bg-dark border border-secondary border-opacity-50">${escapeHtml(a.visual_label)}</span>
                            </div>
                        </td>
                        <td class="font-mono fw-bold ${scoreColor}">${scorePct}%</td>
                        <td>${statusBadgeHtml(a.status)}</td>
                        <td>${actionsHtml}</td>
                    </tr>
                `;
            })
            .join("");
    }

    function renderPowerEvents(events) {
        const list = el("powerEventsList");
        if (!events || events.length === 0) {
            list.innerHTML = `<div class="list-group-item bg-transparent text-secondary small py-4 text-center">No power fail-safe events logged.</div>`;
            return;
        }

        list.innerHTML = events
            .map((ev) => {
                const isCut = ev.event_type === "POWER_CUT_DETECTED";
                const icon = isCut
                    ? `<i class="bi bi-exclamation-triangle-fill text-warning me-2"></i>`
                    : `<i class="bi bi-plug-fill text-success me-2"></i>`;
                return `
                    <div class="list-group-item bg-transparent border-secondary border-opacity-25 px-3 py-2">
                        <div class="d-flex justify-content-between align-items-center">
                            <span class="small fw-semibold text-light">${icon}${escapeHtml(ev.event_type.replace(/_/g, " "))}</span>
                            <span class="font-mono small text-secondary">${ev.battery_percent}% (${Number(ev.battery_voltage).toFixed(2)}V)</span>
                        </div>
                        <div class="small text-secondary mt-1">${escapeHtml(ev.details)}</div>
                        <div class="font-mono text-secondary mt-1" style="font-size: 0.72rem;">${formatDateTime(ev.occurred_at)}</div>
                    </div>
                `;
            })
            .join("");
    }

    function renderStats(stats) {
        el("statTotalAlerts").textContent = stats.total_alerts ?? 0;
        el("statFalsePos").textContent = stats.false_positives_mitigated ?? 0;
        el("statPowerCuts").textContent = stats.power_cuts_survived ?? 0;
    }

    function renderSerialHardware(node, serial, espEvents) {
        // Hardware sensor tiles matching PROTECT-ESP32 config.h
        const doorEl = el("hwDoorState");
        const doorVal = (node.door_state || "closed").toUpperCase();
        doorEl.textContent = doorVal;
        doorEl.className = "fw-bold font-mono mt-1 " + (doorVal === "OPEN" ? "text-danger" : "text-success");

        const p1El = el("hwPir1State");
        const p1Val = (node.pir1_state || "clear").toUpperCase().replace("_", " ");
        p1El.textContent = p1Val;
        p1El.className = "fw-bold font-mono mt-1 " +
            (p1Val === "MOTION" ? "text-warning" : p1Val === "WARMING UP" ? "text-info" : "text-success");

        const p2El = el("hwPir2State");
        const p2Val = (node.pir2_state || "clear").toUpperCase().replace("_", " ");
        p2El.textContent = p2Val;
        p2El.className = "fw-bold font-mono mt-1 " +
            (p2Val === "MOTION" ? "text-warning" : p2Val === "WARMING UP" ? "text-info" : "text-success");

        // ESP32 LEDs (updateStatusLEDs in PROTECT-ESP32.ino)
        const ylw = el("ledYellowBadge");
        const red = el("ledRedBadge");
        const buz = el("hwBuzzerText");
        ylw.className = node.armed ? "badge text-bg-warning" : "badge bg-secondary bg-opacity-50 text-light";
        red.className = node.siren_active ? "badge text-bg-danger" : "badge bg-secondary bg-opacity-50 text-light";
        buz.textContent = node.siren_active ? "BUZZER ON" : "QUIET";
        buz.className = node.siren_active ? "text-danger fw-bold ms-1" : "text-secondary ms-1";

        // Serial connection badge & button
        const badge = el("serialConnBadge");
        const btnConn = el("btnSerialConnect");
        const tabSt = el("serialTabStatus");
        if (serial && serial.connected) {
            badge.className = "badge font-mono text-bg-success";
            badge.textContent = `USB CONNECTED (${serial.port})`;
            btnConn.className = "btn btn-sm btn-outline-danger fw-semibold";
            btnConn.innerHTML = `<i class="bi bi-x-circle me-1"></i>Disconnect`;
            tabSt.textContent = `Connected: ${serial.port} @ ${serial.baudrate}`;
        } else {
            badge.className = "badge font-mono bg-secondary bg-opacity-25 text-light border border-secondary border-opacity-25";
            badge.textContent = "USB DISCONNECTED";
            btnConn.className = "btn btn-sm btn-info fw-semibold";
            btnConn.innerHTML = `<i class="bi bi-plug me-1"></i>Connect USB`;
            tabSt.textContent = serial?.last_error ? `Error: ${serial.last_error}` : "Disconnected";
        }

        // Serial console stream
        const consoleBox = el("serialConsoleBox");
        if (serial && serial.logs && serial.logs.length > 0) {
            const wasAtBottom = consoleBox.scrollHeight - consoleBox.scrollTop - consoleBox.clientHeight < 40;
            consoleBox.textContent = serial.logs
                .map((l) => `[${formatLocalTime(l.ts)}] [${l.dir}] ${l.text}`)
                .join("\n");
            if (wasAtBottom) {
                consoleBox.scrollTop = consoleBox.scrollHeight;
            }
        }

        // Raw esp_events SQLite table
        const evBody = el("espEventsBody");
        if (!espEvents || espEvents.length === 0) {
            evBody.innerHTML = `<tr><td colspan="5" class="text-center text-secondary py-3">Waiting for hardware events...</td></tr>`;
        } else {
            evBody.innerHTML = espEvents
                .map((ev) => `
                    <tr>
                        <td class="font-mono small text-info">${escapeHtml(ev.event_id)}</td>
                        <td class="small">${escapeHtml(ev.event_type)}</td>
                        <td class="font-mono small">${escapeHtml(ev.sensor_id)}</td>
                        <td><span class="badge bg-dark border border-secondary border-opacity-50 font-mono">${escapeHtml(ev.state)}</span></td>
                        <td class="font-mono small text-secondary">${ev.uptime_ms}ms</td>
                    </tr>
                `)
                .join("");
        }
    }

    async function loadSerialPorts() {
        try {
            const res = await apiFetch("/api/serial/ports");
            const sel = el("serialPortSelect");
            const prev = sel.value;
            if (!res.ports || res.ports.length === 0) {
                sel.innerHTML = `<option value="">No COM ports found</option>`;
                return;
            }
            sel.innerHTML = res.ports
                .map((p) => `<option value="${escapeHtml(p.device)}">${escapeHtml(p.device)} — ${escapeHtml(p.description)}</option>`)
                .join("");
            if (prev && res.ports.some((p) => p.device === prev)) {
                sel.value = prev;
            } else {
                const cp = res.ports.find((p) => /cp210|uart|usb|ch340/i.test(p.description));
                if (cp) sel.value = cp.device;
            }
        } catch (err) {
            console.error("Serial port scan error:", err);
        }
    }

    async function refreshDashboard() {
        try {
            const data = await apiFetch(`/api/dashboard?node_id=${encodeURIComponent(NODE_ID)}`);
            currentData = data;
            renderNodeControls(data.node);
            renderSerialHardware(data.node, data.serial, data.esp_events);
            renderGraceBanner(data.active_grace_alert, data.node.grace_period_seconds);
            renderSparkline(data.telemetry, data.node.threat_threshold);
            renderAlertsTable(data.alerts);
            renderPowerEvents(data.power_events);
            renderStats(data.stats);
        } catch (err) {
            console.error("Dashboard poll error:", err);
        }
    }

    async function handleVerifyAlert(alertId, action) {
        try {
            await apiFetch(`/api/alerts/${alertId}/verify`, {
                method: "POST",
                body: JSON.stringify({ action }),
            });
            if (action === "dismiss") {
                showToast("False positive neutralized! 12V Siren prevented.", "success");
            } else if (action === "confirm_siren") {
                showToast("Threat confirmed! 5V Relay + 12V Siren activated.", "danger");
            } else {
                showToast("Alert resolved and siren silenced.", "info");
            }
            await refreshDashboard();
        } catch (err) {
            showToast(`Action failed: ${err.message}`, "danger");
        }
    }

    function openSnapshotModal(alertId) {
        if (!currentData) return;
        const alert = currentData.alerts.find((a) => Number(a.id) === Number(alertId));
        if (!alert) return;
        el("modalSnapTitle").textContent = `${alert.packet_hash} — ${alert.acoustic_class.toUpperCase()} (${Math.round(alert.threat_score * 100)}%)`;
        el("modalSnapImg").src = alert.snapshot_path || "/static/snapshots/sample_shout_motion.svg";
        el("modalSnapDetails").innerHTML = `
            <div><strong>Timestamp:</strong> ${formatDateTime(alert.created_at)}</div>
            <div><strong>Acoustic AI:</strong> ${escapeHtml(alert.acoustic_class)} (${Math.round(alert.acoustic_confidence * 100)}%) | <strong>Visual AI:</strong> ${escapeHtml(alert.visual_label)} (${Math.round(alert.visual_confidence * 100)}%)</div>
            <div><strong>Power State:</strong> ${escapeHtml(alert.power_source_at_event)} | <strong>Status:</strong> ${escapeHtml(alert.status)}</div>
            <div class="mt-1"><strong>Notes:</strong> ${escapeHtml(alert.notes || "None")}</div>
        `;
        if (!snapshotModalInstance) {
            snapshotModalInstance = new bootstrap.Modal(el("snapshotModal"));
        }
        snapshotModalInstance.show();
    }

    // Event Listeners
    document.addEventListener("DOMContentLoaded", () => {
        el("btnToggleArm").addEventListener("click", async () => {
            if (!currentData) return;
            const nextArmed = !currentData.node.armed;
            await apiFetch("/api/node/control", {
                method: "POST",
                body: JSON.stringify({ node_id: NODE_ID, armed: nextArmed }),
            });
            showToast(nextArmed ? "P.R.O.T.E.C.T. Node Armed." : "Node Disarmed.", nextArmed ? "success" : "secondary");
            refreshDashboard();
        });

        el("btnToggleSiren").addEventListener("click", async () => {
            if (!currentData) return;
            const nextSiren = !currentData.node.siren_active;
            await apiFetch("/api/node/control", {
                method: "POST",
                body: JSON.stringify({ node_id: NODE_ID, armed: true, siren_active: nextSiren }),
            });
            showToast(nextSiren ? "12V Siren Manually Triggered!" : "Siren Silenced.", nextSiren ? "danger" : "info");
            refreshDashboard();
        });

        el("btnGraceDismiss").addEventListener("click", () => {
            if (graceAlertId) handleVerifyAlert(graceAlertId, "dismiss");
        });

        el("btnGraceConfirm").addEventListener("click", () => {
            if (graceAlertId) handleVerifyAlert(graceAlertId, "confirm_siren");
        });

        el("btnSilenceSirenBanner").addEventListener("click", async () => {
            await apiFetch("/api/node/control", {
                method: "POST",
                body: JSON.stringify({ node_id: NODE_ID, siren_active: false }),
            });
            if (currentData?.alerts) {
                const active = currentData.alerts.find((a) => a.status === "CONFIRMED_SIREN" || a.status === "AUTO_ESCALATED_SIREN");
                if (active) {
                    await handleVerifyAlert(active.id, "resolve");
                    return;
                }
            }
            showToast("12V Siren silenced.", "info");
            refreshDashboard();
        });

        el("thresholdRange").addEventListener("input", (e) => {
            thresholdDirty = true;
            el("thresholdReadout").textContent = `${Math.round(Number(e.target.value) * 100)}%`;
        });

        el("btnSaveThreshold").addEventListener("click", async () => {
            const val = Number(el("thresholdRange").value);
            await apiFetch("/api/node/control", {
                method: "POST",
                body: JSON.stringify({ node_id: NODE_ID, threat_threshold: val }),
            });
            thresholdDirty = false;
            showToast(`Safety threshold updated to ${Math.round(val * 100)}%.`, "info");
            refreshDashboard();
        });

        // Simulator buttons
        document.querySelectorAll(".sim-btn").forEach((btn) => {
            btn.addEventListener("click", async () => {
                const scenario = btn.dataset.scenario;
                try {
                    await apiFetch("/api/simulate", {
                        method: "POST",
                        body: JSON.stringify({ node_id: NODE_ID, scenario }),
                    });
                    showToast(`Executed scenario: ${scenario.replace(/_/g, " ")}`, "info");
                    await refreshDashboard();
                } catch (err) {
                    showToast(`Simulation error: ${err.message}`, "danger");
                }
            });
        });

        // Alert filters
        document.querySelectorAll(".alert-filter-btn").forEach((btn) => {
            btn.addEventListener("click", () => {
                document.querySelectorAll(".alert-filter-btn").forEach((b) => b.classList.remove("active"));
                btn.classList.add("active");
                currentFilter = btn.dataset.filter;
                if (currentData) renderAlertsTable(currentData.alerts);
            });
        });

        // Delegated clicks inside alerts table
        el("alertsTableBody").addEventListener("click", (e) => {
            const verifyBtn = e.target.closest(".verify-action-btn");
            if (verifyBtn) {
                handleVerifyAlert(Number(verifyBtn.dataset.id), verifyBtn.dataset.action);
                return;
            }
            const snapTrigger = e.target.closest(".inspect-snap-btn");
            if (snapTrigger) {
                openSnapshotModal(snapTrigger.dataset.alertId);
            }
        });

        // Live ESP32 API Tester form
        el("espTesterForm").addEventListener("submit", async (e) => {
            e.preventDefault();
            const payload = {
                node_id: NODE_ID,
                pir_trigger: 1,
                acoustic_class: el("testAcousticClass").value,
                acoustic_confidence: Number(el("testThreatScore").value),
                visual_label: el("testVisualLabel").value,
                visual_confidence: Number(el("testThreatScore").value),
                threat_score: Number(el("testThreatScore").value),
                power_source: el("testPowerSource").value,
                notes: el("testNotes").value,
            };
            try {
                const resp = await apiFetch("/api/esp/alert", {
                    method: "POST",
                    body: JSON.stringify(payload),
                });
                el("espTesterOutput").textContent = JSON.stringify(resp, null, 2);
                showToast(`Packet ${resp.packet_hash} logged (${resp.status})`, "info");
                await refreshDashboard();
            } catch (err) {
                el("espTesterOutput").textContent = JSON.stringify({ error: err.message }, null, 2);
            }
        });

        // Smooth 100ms timer for 15s grace-period countdown
        setInterval(() => {
            const now = Date.now();
            const dt = (now - lastTickTs) / 1000;
            lastTickTs = now;
            if (graceAlertId && graceRemaining > 0) {
                graceRemaining = Math.max(0, graceRemaining - dt);
                updateGraceCountdownUI();
                if (graceRemaining === 0) {
                    refreshDashboard();
                }
            }
        }, 100);

        // Initial load + 1.5s server polling
        el("btnRefreshPorts").addEventListener("click", loadSerialPorts);

        el("btnSerialConnect").addEventListener("click", async () => {
            const connected = currentData?.serial?.connected;
            try {
                if (connected) {
                    await apiFetch("/api/serial/disconnect", { method: "POST" });
                    showToast("Disconnected ESP32 USB Serial.", "secondary");
                } else {
                    const port = el("serialPortSelect").value;
                    if (!port) {
                        showToast("Select a COM port first (e.g. COM3).", "warning");
                        return;
                    }
                    await apiFetch("/api/serial/connect", {
                        method: "POST",
                        body: JSON.stringify({ port, baudrate: 115200 }),
                    });
                    showToast(`Connected to ESP32 on ${port}!`, "success");
                }
                await refreshDashboard();
            } catch (err) {
                showToast(err.message, "danger");
            }
        });

        document.querySelectorAll(".serial-cmd-btn").forEach((btn) => {
            btn.addEventListener("click", async () => {
                const cmd = btn.dataset.cmd;
                try {
                    await apiFetch("/api/serial/command", {
                        method: "POST",
                        body: JSON.stringify({ command: cmd }),
                    });
                    showToast(`Sent '${cmd}' to ESP32 over USB Serial.`, "info");
                    await refreshDashboard();
                } catch (err) {
                    showToast(err.message, "danger");
                }
            });
        });

        loadSerialPorts();
        refreshDashboard();
        setInterval(refreshDashboard, 1500);
    });
})();
