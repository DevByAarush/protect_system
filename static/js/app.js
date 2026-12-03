(() => {
    "use strict";

    const NODE_ID = "protect-esp32-01";
    const THEME_KEY = "protect-theme";

    let currentData = null;
    let graceRemaining = 0;
    let graceAlertId = null;
    let lastTickTs = Date.now();
    let localPorts = [];
    let snapshotModalInstance = null;

    const el = (id) => document.getElementById(id);

    function escapeHtml(str) {
        return String(str ?? "")
            .replace(/&/g, "&amp;")
            .replace(/</g, "&lt;")
            .replace(/>/g, "&gt;")
            .replace(/"/g, "&quot;");
    }

    function showToast(message, variant = "primary") {
        const container = el("toastContainer");
        const toastEl = document.createElement("div");
        toastEl.className = `toast align-items-center text-bg-${variant} border-0`;
        toastEl.setAttribute("role", "alert");
        toastEl.innerHTML = `
            <div class="d-flex">
                <div class="toast-body">${escapeHtml(message)}</div>
                <button type="button" class="btn-close btn-close-white me-2 m-auto" data-bs-dismiss="toast"></button>
            </div>
        `;
        container.appendChild(toastEl);
        const toast = new bootstrap.Toast(toastEl, { delay: 2800 });
        toast.show();
        toastEl.addEventListener("hidden.bs.toast", () => toastEl.remove());
    }

    function applyTheme(theme) {
        if (theme === "dark") {
            document.body.setAttribute("data-theme", "dark");
            el("themeIcon").textContent = "☀️";
            el("themeToggle").setAttribute("aria-label", "Switch to light mode");
        } else {
            document.body.removeAttribute("data-theme");
            el("themeIcon").textContent = "🌙";
            el("themeToggle").setAttribute("aria-label", "Switch to dark mode");
        }
        localStorage.setItem(THEME_KEY, theme);
    }

    function formatTime(isoStr) {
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
            throw new Error(json.error || `Request failed (${res.status})`);
        }
        return json;
    }

    function updateStateBadge(node) {
        const pill = el("operationalStatePill");
        const state = node.operational_state || "DISARMED";
        const map = {
            STANDBY: ["text-bg-success", "ARMED"],
            WAKEUP: ["text-bg-info", "MOTION DETECTED"],
            EVALUATING: ["text-bg-info", "EVALUATING"],
            GRACE_PERIOD: ["text-bg-warning", "VERIFYING"],
            SIREN_ACTIVE: ["text-bg-danger", "ALARM ACTIVE"],
            DISARMED: ["text-bg-secondary", "DISARMED"],
        };
        const [cls, label] = map[state] || ["text-bg-secondary", state];
        pill.className = `badge rounded-pill fs-6 px-3 py-2 ${cls}`;
        pill.textContent = label;
    }

    function renderDeviceStatus(node, serial) {
        updateStateBadge(node);
        el("lastSeenText").textContent = `Last update: ${formatTime(node.last_seen)}`;

        // Arm / Disarm button highlights
        el("btnArm").className = node.armed ? "btn btn-sm btn-success" : "btn btn-sm btn-outline-success";
        el("btnDisarm").className = !node.armed ? "btn btn-sm btn-secondary" : "btn btn-sm btn-outline-secondary";

        // Active alarm banner
        el("sirenActiveBanner").classList.toggle("d-none", !node.siren_active);

        // Connection badge
        const badge = el("espConnBadge");
        const tabStatus = el("serialTabStatus");
        const localGroup = el("localConnectGroup");
        const btnConn = el("btnSerialConnect");

        const isConnected = Boolean(serial && serial.connected);
        if (isConnected) {
            badge.className = "badge text-bg-success";
            badge.textContent = "ESP32 Module Connected";
            tabStatus.textContent = "Connected";
        } else {
            badge.className = "badge text-bg-secondary";
            badge.textContent = "ESP32 Module Not Connected";
            tabStatus.textContent = "Not Connected";
        }

        // Only show local USB Connect button when physical USB ports exist on this machine
        if (localPorts.length > 0 && !(serial && serial.remote_connected)) {
            localGroup.classList.remove("d-none");
            localGroup.classList.add("d-flex");
            if (serial && serial.local_connected) {
                btnConn.className = "btn btn-sm btn-outline-danger";
                btnConn.textContent = "Disconnect";
            } else {
                btnConn.className = "btn btn-sm btn-primary";
                btnConn.textContent = "Connect";
            }
        } else {
            localGroup.classList.add("d-none");
            localGroup.classList.remove("d-flex");
        }

        // 4 Clean Sensor Cards
        const doorEl = el("hwDoorState");
        const doorVal = (node.door_state || "closed").toUpperCase();
        doorEl.textContent = doorVal;
        doorEl.className = "sensor-value " + (doorVal === "OPEN" ? "text-danger" : "text-success");

        const p1El = el("hwPir1State");
        const p1Val = (node.pir1_state || "clear").toUpperCase().replace("_", " ");
        p1El.textContent = p1Val;
        p1El.className = "sensor-value " +
            (p1Val === "MOTION" ? "text-warning" : p1Val === "WARMING UP" ? "text-primary" : "text-success");

        const p2El = el("hwPir2State");
        const p2Val = (node.pir2_state || "clear").toUpperCase().replace("_", " ");
        p2El.textContent = p2Val;
        p2El.className = "sensor-value " +
            (p2Val === "MOTION" ? "text-warning" : p2Val === "WARMING UP" ? "text-primary" : "text-success");

        const buzEl = el("hwBuzzerText");
        buzEl.textContent = node.siren_active ? "ACTIVE" : "QUIET";
        buzEl.className = "sensor-value " + (node.siren_active ? "text-danger" : "text-muted");

        el("ledYellowDot").className = "led-dot" + (node.armed ? " yellow-on" : "");
        el("ledRedDot").className = "led-dot" + (node.siren_active ? " red-on" : "");
    }

    function renderGraceBanner(activeAlert) {
        const banner = el("gracePeriodBanner");
        if (!activeAlert) {
            banner.classList.add("d-none");
            graceAlertId = null;
            graceRemaining = 0;
            return;
        }

        banner.classList.remove("d-none");
        if (graceAlertId !== activeAlert.id) {
            graceAlertId = activeAlert.id;
            graceRemaining = Number(activeAlert.remaining_seconds ?? 15);
            lastTickTs = Date.now();
        } else {
            const serverRem = Number(activeAlert.remaining_seconds ?? 0);
            if (Math.abs(serverRem - graceRemaining) > 1.2) {
                graceRemaining = serverRem;
            }
        }
        el("graceCountdownNum").textContent = String(Math.max(0, Math.ceil(graceRemaining)));
        el("graceDetails").textContent = activeAlert.notes || "Verify before the alarm sounds.";
    }

    function statusBadge(status) {
        const map = {
            GRACE_PERIOD: `<span class="badge text-bg-warning">Verifying</span>`,
            DISMISSED_FALSE_POSITIVE: `<span class="badge text-bg-success">Dismissed</span>`,
            CONFIRMED_SIREN: `<span class="badge text-bg-danger">Alarm Active</span>`,
            AUTO_ESCALATED_SIREN: `<span class="badge text-bg-danger">Auto Escalated</span>`,
            RESOLVED: `<span class="badge text-bg-secondary">Resolved</span>`,
        };
        return map[status] || `<span class="badge text-bg-secondary">${escapeHtml(status)}</span>`;
    }

    function renderAlerts(alerts) {
        const tbody = el("alertsTableBody");
        const list = alerts || [];
        el("alertCountText").textContent = `${list.length} alert${list.length === 1 ? "" : "s"} logged`;

        if (list.length === 0) {
            tbody.innerHTML = `<tr><td colspan="5" class="text-center text-muted py-4">No alerts yet — waiting for ESP32 Module activity.</td></tr>`;
            return;
        }

        tbody.innerHTML = list
            .map((a) => {
                let actionBtn = `<button class="btn btn-sm btn-outline-secondary inspect-snap-btn" data-alert-id="${a.id}">View</button>`;
                if (a.status === "GRACE_PERIOD") {
                    actionBtn = `
                        <div class="d-flex gap-1">
                            <button class="btn btn-sm btn-success verify-action-btn" data-id="${a.id}" data-action="dismiss">Dismiss</button>
                            <button class="btn btn-sm btn-danger verify-action-btn" data-id="${a.id}" data-action="confirm_siren">Alarm</button>
                        </div>`;
                } else if (a.status === "CONFIRMED_SIREN" || a.status === "AUTO_ESCALATED_SIREN") {
                    actionBtn = `<button class="btn btn-sm btn-outline-danger verify-action-btn" data-id="${a.id}" data-action="resolve">Resolve</button>`;
                }

                return `
                    <tr>
                        <td class="small text-muted">${formatDateTime(a.created_at)}</td>
                        <td class="fw-semibold">${escapeHtml(a.acoustic_class.replace(/_/g, " "))}</td>
                        <td class="small text-muted">${escapeHtml(a.notes || a.visual_label)}</td>
                        <td>${statusBadge(a.status)}</td>
                        <td>${actionBtn}</td>
                    </tr>
                `;
            })
            .join("");
    }

    function renderLogs(serial, espEvents) {
        const consoleBox = el("serialConsoleBox");
        if (serial && serial.logs && serial.logs.length > 0) {
            const wasAtBottom = consoleBox.scrollHeight - consoleBox.scrollTop - consoleBox.clientHeight < 40;
            consoleBox.textContent = serial.logs
                .map((l) => `[${formatTime(l.ts)}] ${l.text}`)
                .join("\n");
            if (wasAtBottom) {
                consoleBox.scrollTop = consoleBox.scrollHeight;
            }
        } else {
            consoleBox.textContent = "Waiting for ESP32 Module...";
        }

        const evBody = el("espEventsBody");
        if (!espEvents || espEvents.length === 0) {
            evBody.innerHTML = `<tr><td colspan="4" class="text-center text-muted py-4">No events recorded yet.</td></tr>`;
            return;
        }
        evBody.innerHTML = espEvents
            .map((ev) => `
                <tr>
                    <td class="font-mono small">${escapeHtml(ev.sensor_id)}</td>
                    <td class="small text-muted">${escapeHtml(ev.event_type)}</td>
                    <td><span class="badge text-bg-light border font-mono">${escapeHtml(ev.state)}</span></td>
                    <td class="font-mono small text-muted">${ev.uptime_ms}ms</td>
                </tr>
            `)
            .join("");
    }

    async function loadLocalPorts() {
        try {
            const res = await apiFetch("/api/serial/ports");
            localPorts = res.ports || [];
            const sel = el("serialPortSelect");
            if (localPorts.length > 0) {
                sel.innerHTML = localPorts
                    .map((p) => `<option value="${escapeHtml(p.device)}">${escapeHtml(p.label || "ESP32 Module")}</option>`)
                    .join("");
            } else {
                sel.innerHTML = "";
            }
        } catch (err) {
            console.error("Device check error:", err);
        }
    }

    async function refreshDashboard() {
        try {
            const data = await apiFetch(`/api/dashboard?node_id=${encodeURIComponent(NODE_ID)}`);
            currentData = data;
            renderDeviceStatus(data.node, data.serial);
            renderGraceBanner(data.active_grace_alert);
            renderAlerts(data.alerts);
            renderLogs(data.serial, data.esp_events);
        } catch (err) {
            console.error("Dashboard refresh error:", err);
        }
    }

    async function handleVerifyAlert(alertId, action) {
        try {
            await apiFetch(`/api/alerts/${alertId}/verify`, {
                method: "POST",
                body: JSON.stringify({ action }),
            });
            if (action === "dismiss") showToast("Alert dismissed.", "success");
            else if (action === "confirm_siren") showToast("Alarm activated.", "danger");
            else showToast("Alert resolved.", "secondary");
            await refreshDashboard();
        } catch (err) {
            showToast(err.message, "danger");
        }
    }

    function openSnapshotModal(alertId) {
        if (!currentData) return;
        const a = currentData.alerts.find((item) => Number(item.id) === Number(alertId));
        if (!a) return;
        el("modalSnapTitle").textContent = `${a.packet_hash} — ${a.status}`;
        el("modalSnapImg").src = a.snapshot_path || "/static/snapshots/sample_shout_motion.svg";
        el("modalSnapDetails").innerHTML = `
            <div><strong>Time:</strong> ${formatDateTime(a.created_at)}</div>
            <div><strong>Notes:</strong> ${escapeHtml(a.notes || "None")}</div>
        `;
        if (!snapshotModalInstance) {
            snapshotModalInstance = new bootstrap.Modal(el("snapshotModal"));
        }
        snapshotModalInstance.show();
    }

    document.addEventListener("DOMContentLoaded", () => {
        // Initialize saved theme (defaults to light like devbyaarush.github.io)
        const savedTheme = localStorage.getItem(THEME_KEY) || "light";
        applyTheme(savedTheme);

        el("themeToggle").addEventListener("click", () => {
            const isDark = document.body.getAttribute("data-theme") === "dark";
            applyTheme(isDark ? "light" : "dark");
        });

        el("btnArm").addEventListener("click", async () => {
            try {
                await apiFetch("/api/node/control", {
                    method: "POST",
                    body: JSON.stringify({ node_id: NODE_ID, armed: true }),
                });
                showToast("ESP32 Module armed.", "success");
                refreshDashboard();
            } catch (err) {
                showToast(err.message, "danger");
            }
        });

        el("btnDisarm").addEventListener("click", async () => {
            try {
                await apiFetch("/api/node/control", {
                    method: "POST",
                    body: JSON.stringify({ node_id: NODE_ID, armed: false }),
                });
                showToast("ESP32 Module disarmed.", "secondary");
                refreshDashboard();
            } catch (err) {
                showToast(err.message, "danger");
            }
        });

        el("btnRefreshStatus").addEventListener("click", async () => {
            try {
                if (currentData?.serial?.connected) {
                    await apiFetch("/api/serial/command", {
                        method: "POST",
                        body: JSON.stringify({ command: "STATUS" }),
                    });
                    showToast("Requested status from ESP32 Module.", "primary");
                }
                await refreshDashboard();
            } catch (err) {
                showToast(err.message, "danger");
            }
        });

        el("btnSerialConnect").addEventListener("click", async () => {
            const isLocalConn = Boolean(currentData?.serial?.local_connected);
            try {
                if (isLocalConn) {
                    await apiFetch("/api/serial/disconnect", { method: "POST" });
                    showToast("ESP32 Module disconnected.", "secondary");
                } else {
                    const port = el("serialPortSelect").value;
                    if (!port) {
                        showToast("Plug in the ESP32 Module first.", "warning");
                        return;
                    }
                    await apiFetch("/api/serial/connect", {
                        method: "POST",
                        body: JSON.stringify({ port, baudrate: 115200 }),
                    });
                    showToast("ESP32 Module connected.", "success");
                }
                await refreshDashboard();
            } catch (err) {
                showToast(err.message, "danger");
            }
        });

        el("btnGraceDismiss").addEventListener("click", () => {
            if (graceAlertId) handleVerifyAlert(graceAlertId, "dismiss");
        });

        el("btnGraceConfirm").addEventListener("click", () => {
            if (graceAlertId) handleVerifyAlert(graceAlertId, "confirm_siren");
        });

        el("btnSilenceSirenBanner").addEventListener("click", async () => {
            try {
                await apiFetch("/api/node/control", {
                    method: "POST",
                    body: JSON.stringify({ node_id: NODE_ID, armed: false, siren_active: false }),
                });
                if (currentData?.alerts) {
                    const active = currentData.alerts.find((a) => a.status === "CONFIRMED_SIREN" || a.status === "AUTO_ESCALATED_SIREN");
                    if (active) {
                        await handleVerifyAlert(active.id, "resolve");
                        return;
                    }
                }
                showToast("ESP32 Module disarmed & silenced.", "secondary");
                refreshDashboard();
            } catch (err) {
                showToast(err.message, "danger");
            }
        });

        el("alertsTableBody").addEventListener("click", (e) => {
            const verifyBtn = e.target.closest(".verify-action-btn");
            if (verifyBtn) {
                handleVerifyAlert(Number(verifyBtn.dataset.id), verifyBtn.dataset.action);
                return;
            }
            const snapBtn = e.target.closest(".inspect-snap-btn");
            if (snapBtn) {
                openSnapshotModal(snapBtn.dataset.alertId);
            }
        });

        // 15s countdown smoother
        setInterval(() => {
            const now = Date.now();
            const dt = (now - lastTickTs) / 1000;
            lastTickTs = now;
            if (graceAlertId && graceRemaining > 0) {
                graceRemaining = Math.max(0, graceRemaining - dt);
                el("graceCountdownNum").textContent = String(Math.max(0, Math.ceil(graceRemaining)));
                if (graceRemaining === 0) {
                    refreshDashboard();
                }
            }
        }, 150);

        loadLocalPorts();
        refreshDashboard();
        setInterval(refreshDashboard, 1500);
    });
})();
