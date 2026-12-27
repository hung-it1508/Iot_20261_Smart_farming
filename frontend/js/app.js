/**
 * Smart Gardening Web Dashboard Client Logic (Bước 4 / Phase 4).
 * Kết nối trực tiếp với FastAPI REST API & SSE để:
 * - Cập nhật số đo cảm biến thời gian thực (F1, F3) — Độ ẩm đất & Phao mực nước.
 * - Vẽ biểu đồ lịch sử độ ẩm đất theo `measured_at` (F2, F3).
 * - Gửi lệnh điều khiển từ xa (STOP, SET_MODE, PUMP_ON, PUMP_OFF) và theo dõi tiến trình ACK (F4).
 * - Hiển thị thống kê thực nghiệm N1-N5 và phản hồi chuyển động mượt mà theo con trỏ.
 */

const DEVICE_ID = "esp32-01";

let soilChart = null;
let configLoadedOnce = false;
let isDeviceOnline = false;
let telemetryHistory = [];
let sseSource = null;
let isSseConnected = false;
let secondaryRefreshTimer = null;
let lastFullSyncAtMs = 0;

// ============================================================================
// 0. TOAST NOTIFICATIONS (THAY THẾ ALERT MẶC ĐỊNH)
// ============================================================================
function showToast(message, type = "info", durationMs = 4200) {
    const container = document.getElementById("toast-container");
    if (!container) return;

    const toast = document.createElement("div");
    toast.className = `toast toast-${type}`;

    const dot = document.createElement("span");
    dot.className = "toast-dot";

    const text = document.createElement("span");
    text.textContent = message;

    toast.appendChild(dot);
    toast.appendChild(text);
    container.appendChild(toast);

    setTimeout(() => {
        toast.classList.add("is-leaving");
        setTimeout(() => {
            if (toast.parentNode) toast.parentNode.removeChild(toast);
        }, 260);
    }, durationMs);
}

// ============================================================================
// 0B. MENU GÓC TRÁI & POPUP MODAL CHO 3 MỤC BÁO CÁO / NHẬT KÝ
// ============================================================================
function openSectionModal(sectionKey) {
    const backdrop = document.getElementById("section-modal-backdrop");
    if (!backdrop) return;

    const panels = backdrop.querySelectorAll("[data-modal-panel]");
    let matched = false;
    panels.forEach((panel) => {
        const isTarget = panel.getAttribute("data-modal-panel") === sectionKey;
        panel.classList.toggle("is-active", isTarget);
        if (isTarget) matched = true;
    });
    if (!matched) return;

    backdrop.classList.add("is-open");
    backdrop.setAttribute("aria-hidden", "false");
    document.body.classList.add("modal-open");

    const menuWrapper = document.getElementById("left-menu-wrapper");
    const menuBtn = document.getElementById("left-menu-btn");
    if (menuWrapper) {
        menuWrapper.classList.remove("is-open");
        menuWrapper.classList.add("is-suppressed");
    }
    if (menuBtn) {
        menuBtn.setAttribute("aria-expanded", "false");
        menuBtn.blur();
    }
}

function closeSectionModal() {
    const backdrop = document.getElementById("section-modal-backdrop");
    if (!backdrop) return;
    backdrop.classList.remove("is-open");
    backdrop.setAttribute("aria-hidden", "true");
    document.body.classList.remove("modal-open");
}

function initMenuAndModals() {
    const menuWrapper = document.getElementById("left-menu-wrapper");
    const menuBtn = document.getElementById("left-menu-btn");

    if (menuWrapper && menuBtn) {
        menuBtn.addEventListener("click", (evt) => {
            evt.stopPropagation();
            menuWrapper.classList.remove("is-suppressed");
            const isOpen = menuWrapper.classList.toggle("is-open");
            menuBtn.setAttribute("aria-expanded", String(isOpen));
        });

        menuWrapper.addEventListener("pointerleave", () => {
            menuWrapper.classList.remove("is-suppressed");
        });

        document.addEventListener("click", (evt) => {
            if (!menuWrapper.contains(evt.target)) {
                menuWrapper.classList.remove("is-open");
                menuBtn.setAttribute("aria-expanded", "false");
            }
        });
    }

    document.addEventListener("keydown", (evt) => {
        if (evt.key === "Escape") {
            closeSectionModal();
            if (menuWrapper && menuBtn) {
                menuWrapper.classList.remove("is-open");
                menuBtn.setAttribute("aria-expanded", "false");
            }
        }
    });
}

// ============================================================================
// 1. CHUYỂN ĐỘNG MƯỢT MÀ THEO CON TRỎ (SPOTLIGHT + DAMPED 3D TILT)
// ============================================================================
function initInteractiveMotion() {
    const prefersReduced =
        typeof window.matchMedia === "function" &&
        window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    const isCoarsePointer =
        typeof window.matchMedia === "function" &&
        window.matchMedia("(pointer: coarse)").matches;

    const cards = document.querySelectorAll(".interactive-card");
    cards.forEach((card) => {
        let rafId = null;
        let lastEvent = null;
        const allowTilt = card.hasAttribute("data-tilt") && !prefersReduced && !isCoarsePointer;

        const applyFrame = () => {
            rafId = null;
            if (!lastEvent) return;
            const rect = card.getBoundingClientRect();
            if (!rect.width || !rect.height) return;

            const relX = lastEvent.clientX - rect.left;
            const relY = lastEvent.clientY - rect.top;
            card.style.setProperty("--mx", `${relX.toFixed(1)}px`);
            card.style.setProperty("--my", `${relY.toFixed(1)}px`);

            if (allowTilt) {
                const normX = (relX / rect.width - 0.5) * 2;
                const normY = (relY / rect.height - 0.5) * 2;
                const maxTilt = 2.1;
                const rx = (-normY * maxTilt).toFixed(2);
                const ry = (normX * maxTilt).toFixed(2);
                card.style.setProperty("--rx", `${rx}deg`);
                card.style.setProperty("--ry", `${ry}deg`);
                card.style.setProperty("--ty", "-4px");
            }
        };

        card.addEventListener("pointermove", (evt) => {
            lastEvent = evt;
            if (!rafId) {
                rafId = window.requestAnimationFrame(applyFrame);
            }
        });

        card.addEventListener("pointerleave", () => {
            lastEvent = null;
            if (rafId) {
                window.cancelAnimationFrame(rafId);
                rafId = null;
            }
            if (allowTilt) {
                card.style.setProperty("--rx", "0deg");
                card.style.setProperty("--ry", "0deg");
                card.style.setProperty("--ty", "0px");
            }
        });
    });
}

// ============================================================================
// 2. KHỞI TẠO BIỂU ĐỒ ĐỘ ẨM ĐẤT (CHART.JS)
// ============================================================================
function initCharts() {
    const soilCanvas = document.getElementById("soilChart");
    if (!soilCanvas) return;

    const soilCtx = soilCanvas.getContext("2d");
    const soilGradient = soilCtx.createLinearGradient(0, 0, 0, 420);
    soilGradient.addColorStop(0, "rgba(34, 197, 94, 0.28)");
    soilGradient.addColorStop(0.65, "rgba(34, 197, 94, 0.06)");
    soilGradient.addColorStop(1, "rgba(34, 197, 94, 0.0)");

    soilChart = new Chart(soilCtx, {
        type: "line",
        data: {
            labels: [],
            datasets: [
                {
                    label: "Độ ẩm đất (%)",
                    data: [],
                    borderColor: "#34d399",
                    backgroundColor: soilGradient,
                    borderWidth: 2.25,
                    tension: 0.32,
                    fill: true,
                    pointRadius: 2.5,
                    pointHoverRadius: 6,
                    pointBackgroundColor: "#34d399",
                    pointBorderColor: "#090a0d",
                    pointBorderWidth: 1.5,
                    pointHoverBackgroundColor: "#6ee7b7",
                    pointHoverBorderColor: "#090a0d",
                    pointHoverBorderWidth: 2,
                },
                {
                    label: "Ngưỡng bật AUTO (35%)",
                    data: [],
                    borderColor: "#f59e0b",
                    borderDash: [5, 5],
                    borderWidth: 1.5,
                    pointRadius: 0,
                    pointHoverRadius: 0,
                    fill: false,
                },
                {
                    label: "Ngưỡng dừng AUTO (55%)",
                    data: [],
                    borderColor: "#38bdf8",
                    borderDash: [5, 5],
                    borderWidth: 1.5,
                    pointRadius: 0,
                    pointHoverRadius: 0,
                    fill: false,
                },
            ],
        },
        options: {
            responsive: true,
            maintainAspectRatio: false,
            animation: {
                duration: 280,
                easing: "easeOutQuart",
            },
            interaction: {
                mode: "index",
                intersect: false,
            },
            scales: {
                y: {
                    min: 0,
                    max: 100,
                    border: { display: false },
                    grid: { color: "rgba(255, 255, 255, 0.05)" },
                    ticks: {
                        color: "#8c94a3",
                        font: { family: "'JetBrains Mono', monospace", size: 11 },
                        callback: (v) => `${v}%`,
                    },
                },
                x: {
                    border: { display: false },
                    grid: { color: "rgba(255, 255, 255, 0.03)" },
                    ticks: {
                        color: "#8c94a3",
                        maxTicksLimit: 10,
                        font: { family: "'JetBrains Mono', monospace", size: 11 },
                    },
                },
            },
            plugins: {
                legend: {
                    align: "end",
                    labels: {
                        color: "#d1d5db",
                        boxWidth: 14,
                        boxHeight: 2,
                        usePointStyle: false,
                        padding: 16,
                        font: { family: "'Be Vietnam Pro', sans-serif", size: 12 },
                    },
                },
                tooltip: {
                    backgroundColor: "rgba(17, 19, 24, 0.96)",
                    titleColor: "#f3f4f6",
                    bodyColor: "#cbd5e1",
                    borderColor: "rgba(255, 255, 255, 0.12)",
                    borderWidth: 1,
                    padding: 12,
                    cornerRadius: 10,
                    displayColors: true,
                    titleFont: { family: "'JetBrains Mono', monospace", size: 12, weight: "600" },
                    bodyFont: { family: "'JetBrains Mono', monospace", size: 12 },
                },
            },
        },
    });
}

// ============================================================================
// 3. TẢI DỮ LIỆU TỔNG HỢP, LỊCH SỬ & CHỈ SỐ ĐỘ TIN CẬY
// ============================================================================
async function refreshDashboard() {
    lastFullSyncAtMs = Date.now();
    try {
        const [sumRes, telRes, alertRes, metRes] = await Promise.all([
            fetch(`/api/v1/devices/${DEVICE_ID}/summary`),
            fetch(`/api/v1/devices/${DEVICE_ID}/telemetry?limit=40`),
            fetch(`/api/v1/devices/${DEVICE_ID}/alerts?limit=20`),
            fetch(`/api/v1/devices/${DEVICE_ID}/metrics/reliability`),
        ]);

        if (sumRes.ok) {
            const summary = await sumRes.json();
            renderSummary(summary);
        }
        if (telRes.ok) {
            const telData = await telRes.json();
            telemetryHistory = sortedTelemetry(telData.items || []).slice(-40);
            renderCharts(telemetryHistory);
        }
        if (alertRes.ok) {
            const alertData = await alertRes.json();
            renderAlertsTable(alertData.items || []);
        }
        if (metRes.ok) {
            const metData = await metRes.json();
            renderReliabilityMetrics(metData);
        }
    } catch (err) {
        console.error("Dashboard refresh error:", err);
    }
}

async function refreshSecondaryData() {
    try {
        const [alertRes, metRes] = await Promise.all([
            fetch(`/api/v1/devices/${DEVICE_ID}/alerts?limit=20`),
            fetch(`/api/v1/devices/${DEVICE_ID}/metrics/reliability`),
        ]);
        if (alertRes.ok) {
            const alertData = await alertRes.json();
            renderAlertsTable(alertData.items || []);
        }
        if (metRes.ok) {
            const metData = await metRes.json();
            renderReliabilityMetrics(metData);
        }
    } catch (err) {
        console.error("Secondary refresh error:", err);
    }
}

function scheduleSecondaryRefresh(delayMs = 150) {
    if (secondaryRefreshTimer) {
        clearTimeout(secondaryRefreshTimer);
    }
    secondaryRefreshTimer = setTimeout(() => {
        secondaryRefreshTimer = null;
        refreshSecondaryData();
    }, delayMs);
}

function sortedTelemetry(items) {
    const timestamp = (row) => parseUtcDate(row.measured_at || row.received_at)?.getTime() ?? 0;
    return [...items].sort((a, b) => timestamp(a) - timestamp(b) || a.seq - b.seq);
}

function upsertTelemetryPoint(newTel) {
    if (!newTel) return;
    const idx = telemetryHistory.findIndex(
        (r) => (r.device_id || DEVICE_ID) === (newTel.device_id || DEVICE_ID)
            && r.boot_id === newTel.boot_id && r.seq === newTel.seq
    );
    if (idx >= 0) {
        telemetryHistory[idx] = newTel;
    } else {
        telemetryHistory.push(newTel);
    }
    telemetryHistory = sortedTelemetry(telemetryHistory).slice(-40);
    renderCharts(telemetryHistory);
}

function connectRealtimeStream() {
    if (sseSource) {
        sseSource.close();
        sseSource = null;
    }
    if (typeof EventSource === "undefined") {
        isSseConnected = false;
        return;
    }

    sseSource = new EventSource(`/api/v1/devices/${DEVICE_ID}/stream`);
    sseSource.onopen = () => {
        isSseConnected = true;
    };
    sseSource.onmessage = (evt) => {
        let msg = null;
        try {
            msg = JSON.parse(evt.data);
        } catch (err) {
            console.warn("Invalid SSE payload:", err);
            return;
        }
        isSseConnected = true;

        if (msg.summary) {
            renderSummary(msg.summary);
        }

        if (msg.event === "ack" && msg.ack) {
            const activeId = document.getElementById("ack-cmd-id").textContent;
            const cmdId = msg.ack.cmd_id || msg.ack.id;
            if (cmdId && cmdId === activeId) {
                updateAckBox({
                    ...msg.ack,
                    id: cmdId,
                    type: document.getElementById("ack-cmd-type").textContent,
                });
            }
        }

        if (msg.event === "ack" && msg.ack && isDeviceOnline) {
            const pumpBadge = document.getElementById("pump-badge");
            const pumpRotor = document.getElementById("pump-rotor");
            if (typeof msg.ack.pump_output_on === "boolean" && pumpBadge) {
                if (msg.ack.pump_output_on) {
                    pumpBadge.className = "badge badge-online";
                    pumpBadge.textContent = "BƠM: ĐANG CHẠY (ON)";
                    if (pumpRotor) pumpRotor.classList.add("is-running");
                } else {
                    pumpBadge.className = "badge badge-info";
                    pumpBadge.textContent = "BƠM: TẮT (OFF)";
                    if (pumpRotor) pumpRotor.classList.remove("is-running");
                }
            }
            if (msg.ack.control_mode) {
                highlightModeButtons(msg.ack.control_mode);
            }
            if (msg.ack.result === "REJECTED_LOW_WATER") {
                const tankBadge = document.getElementById("tank-badge");
                const tankText = document.getElementById("val-tank-text");
                const tankInterlock = document.getElementById("val-tank-interlock");
                const tankVisual = document.getElementById("tank-visual");
                if (tankBadge && tankText && tankInterlock) {
                    tankBadge.className = "badge badge-offline";
                    tankBadge.textContent = "LOW WATER";
                    tankText.textContent = "CẠN NƯỚC!";
                    tankText.style.color = "var(--accent-crimson-soft)";
                    tankInterlock.textContent = "ĐÃ KHÓA BƠM AN TOÀN";
                }
                if (tankVisual) {
                    tankVisual.className = "tank-visual state-low";
                }
            }
        }

        if (msg.telemetry) {
            upsertTelemetryPoint(msg.telemetry);
        }

        if (msg.event && msg.event !== "snapshot") {
            scheduleSecondaryRefresh(150);
        }
    };
    sseSource.onerror = () => {
        isSseConnected = false;
    };
}

function renderSummary(summary) {
    const dev = summary.device || {};
    const tel = summary.latest_telemetry;
    const cfg = summary.config || {};
    const openAlerts = summary.open_alerts || [];
    const recentCmds = summary.recent_commands || [];

    isDeviceOnline = Boolean(dev.online);
    const elDeviceId = document.getElementById("hdr-device-id");
    if (elDeviceId) elDeviceId.textContent = dev.id || DEVICE_ID;

    // Trạng thái kết nối: Online vs Chưa kết nối
    const onlineBadge = document.getElementById("hdr-online-badge");
    const onlineDot = document.getElementById("hdr-online-dot");
    const onlineText = document.getElementById("hdr-online-text");
    const disconnectedBanner = document.getElementById("device-disconnected-banner");
    const disconnectedText = document.getElementById("device-disconnected-text");

    if (isDeviceOnline) {
        onlineBadge.className = "badge badge-online";
        onlineDot.className = "dot dot-green";
        onlineText.textContent = "ĐÃ KẾT NỐI (ONLINE)";
        if (disconnectedBanner) disconnectedBanner.style.display = "none";
    } else {
        onlineBadge.className = "badge badge-offline";
        onlineDot.className = "dot dot-red";
        onlineText.textContent = "CHƯA KẾT NỐI";
        if (disconnectedBanner) {
            disconnectedBanner.style.display = "flex";
            if (!tel) {
                disconnectedText.textContent =
                    "Chưa có dữ liệu từ thiết bị thật hoặc giả lập. Đang chờ kết nối...";
            } else {
                disconnectedText.textContent = `Thiết bị đang ngắt kết nối! Dữ liệu bên dưới là bản ghi gần nhất lúc ${formatShortTime(tel.measured_at || tel.received_at)} (nguồn: ${tel.source || "UNKNOWN"}).`;
            }
        }
    }

    // Critical Alert Banner & Menu Alert Dot
    const banner = document.getElementById("critical-alert-banner");
    const menuAlertDot = document.getElementById("menu-alert-dot");
    if (openAlerts.length > 0) {
        banner.style.display = "flex";
        document.getElementById("critical-alert-text").textContent = openAlerts
            .map((a) => `${a.code} (${a.severity})`)
            .join(" | ");
        if (menuAlertDot) menuAlertDot.classList.add("has-alerts");
    } else {
        banner.style.display = "none";
        if (menuAlertDot) menuAlertDot.classList.remove("has-alerts");
    }

    // Config thresholds & Soil calibration reference points
    const startTh = cfg.thresholds?.start ?? 35;
    const stopTh = cfg.thresholds?.stop ?? 55;
    const maxCycleMs = cfg.max_cycle_ms ?? 20000;
    document.getElementById("val-thresholds").textContent = `${startTh}–${stopTh}%`;
    document.getElementById("val-max-cycle").textContent = maxCycleMs;

    const markerStart = document.getElementById("marker-start-th");
    const markerStop = document.getElementById("marker-stop-th");
    if (markerStart) markerStart.style.left = `${Math.min(100, Math.max(0, startTh))}%`;
    if (markerStop) markerStop.style.left = `${Math.min(100, Math.max(0, stopTh))}%`;

    const calibDry = cfg.soil_calibration?.dry_mv ?? cfg.thresholds?.soil_dry_mv ?? 2450;
    const calibWet = cfg.soil_calibration?.wet_mv ?? cfg.thresholds?.soil_wet_mv ?? 1250;
    const elCalibDry = document.getElementById("val-calib-dry");
    const elCalibWet = document.getElementById("val-calib-wet");
    if (elCalibDry) elCalibDry.textContent = calibDry;
    if (elCalibWet) elCalibWet.textContent = calibWet;

    if (!configLoadedOnce && cfg.thresholds) {
        document.getElementById("cfg-start-th").value = startTh;
        document.getElementById("cfg-stop-th").value = stopTh;
        document.getElementById("cfg-pulse-ms").value = cfg.pulse_ms ?? 5000;
        document.getElementById("cfg-soak-ms").value = cfg.soak_ms ?? 60000;
        configLoadedOnce = true;
    }

    const tankVisual = document.getElementById("tank-visual");
    const pumpRotor = document.getElementById("pump-rotor");
    const barCycle = document.getElementById("bar-cycle-pct");

    if (tel) {
        document.getElementById("hdr-boot-id").textContent = tel.boot_id;
        document.getElementById("hdr-seq").textContent = tel.seq;
        document.getElementById("hdr-time-source").textContent = tel.time_source;
        document.getElementById("hdr-source").textContent = tel.source;

        const s = tel.sensors || {};
        const st = tel.state || {};

        // 1. Soil Moisture
        const soilPct =
            s.soil_moisture_index !== null && s.soil_moisture_index !== undefined
                ? s.soil_moisture_index.toFixed(1)
                : "--";
        document.getElementById("val-soil-pct").textContent = soilPct;
        document.getElementById("val-soil-mv").textContent = s.soil_mv ?? "--";
        document.getElementById("val-soil-raw").textContent = s.soil_raw ?? "--";
        document.getElementById("bar-soil-pct").style.width = `${Math.min(100, Math.max(0, s.soil_moisture_index || 0))}%`;

        const soilBadge = document.getElementById("soil-status-badge");
        if (!isDeviceOnline) {
            soilBadge.className = "badge badge-offline";
            soilBadge.textContent = "CHƯA KẾT NỐI";
        } else if ((st.safety_flags || []).includes("SOIL_SENSOR_ERROR")) {
            soilBadge.className = "badge badge-offline";
            soilBadge.textContent = "LỖI CẢM BIẾN";
        } else if (s.soil_moisture_index < startTh) {
            soilBadge.className = "badge badge-warn";
            soilBadge.textContent = "ĐẤT KHÔ (<" + startTh + "%)";
        } else if (s.soil_moisture_index >= stopTh) {
            soilBadge.className = "badge badge-online";
            soilBadge.textContent = "ĐỦ ẨM (>=" + stopTh + "%)";
        } else {
            soilBadge.className = "badge badge-info";
            soilBadge.textContent = "BÌNH THƯỜNG";
        }

        // 2. Water Tank
        const tankBadge = document.getElementById("tank-badge");
        const tankText = document.getElementById("val-tank-text");
        const tankInterlock = document.getElementById("val-tank-interlock");
        const safetyFlags = Array.isArray(st.safety_flags) ? st.safety_flags : [];
        const hasLowWaterAlert = openAlerts.some((a) => a.code === "LOW_WATER");
        const tankOkEffective =
            Boolean(s.tank_ok) && !safetyFlags.includes("LOW_WATER") && !hasLowWaterAlert;

        if (!isDeviceOnline) {
            tankBadge.className = "badge badge-offline";
            tankBadge.textContent = "CHƯA KẾT NỐI";
            tankText.textContent = tankOkEffective ? "ĐỦ NƯỚC (Cũ)" : "CẠN NƯỚC (Cũ)";
            tankText.style.color = "var(--text-secondary)";
            tankInterlock.textContent = "Thiết bị chưa kết nối";
            if (tankVisual) tankVisual.className = "tank-visual state-offline";
        } else if (tankOkEffective) {
            tankBadge.className = "badge badge-online";
            tankBadge.textContent = "TANK OK";
            tankText.textContent = "ĐỦ NƯỚC";
            tankText.style.color = "var(--accent-emerald-soft)";
            tankInterlock.textContent = "Cho phép bơm hoạt động";
            if (tankVisual) tankVisual.className = "tank-visual state-ok";
        } else {
            tankBadge.className = "badge badge-offline";
            tankBadge.textContent = "LOW WATER";
            tankText.textContent = "CẠN NƯỚC!";
            tankText.style.color = "var(--accent-crimson-soft)";
            tankInterlock.textContent = "ĐÃ KHÓA BƠM AN TOÀN";
            if (tankVisual) tankVisual.className = "tank-visual state-low";
        }

        // 3. Pump & Mode
        const mode = st.control_mode || "DISABLED";
        const irrState = st.irrigation_state || "IDLE";
        const pumpOn = Boolean(st.pump_output_on);
        const cyclePumped = st.cycle_pumped_ms ?? 0;

        document.getElementById("val-mode-state").textContent = `${mode} / ${irrState}`;
        document.getElementById("val-cycle-pumped").textContent = cyclePumped;
        if (barCycle) {
            const pctCycle = maxCycleMs > 0 ? Math.min(100, Math.max(0, (cyclePumped / maxCycleMs) * 100)) : 0;
            barCycle.style.width = `${pctCycle}%`;
        }

        const pumpBadge = document.getElementById("pump-badge");
        if (!isDeviceOnline) {
            pumpBadge.className = "badge badge-offline";
            pumpBadge.textContent = "CHƯA KẾT NỐI";
            if (pumpRotor) pumpRotor.classList.remove("is-running");
        } else if (pumpOn) {
            pumpBadge.className = "badge badge-online";
            pumpBadge.textContent = "BƠM: ĐANG CHẠY (ON)";
            if (pumpRotor) pumpRotor.classList.add("is-running");
        } else {
            pumpBadge.className = "badge badge-info";
            pumpBadge.textContent = "BƠM: TẮT (OFF)";
            if (pumpRotor) pumpRotor.classList.remove("is-running");
        }

        highlightModeButtons(mode);
        document.getElementById("val-measured-at").textContent = formatShortTime(
            tel.measured_at || tel.received_at
        );
    } else {
        // Hoàn toàn chưa có dữ liệu từ thiết bị nào
        document.getElementById("hdr-boot-id").textContent = "--";
        document.getElementById("hdr-seq").textContent = "--";
        document.getElementById("hdr-time-source").textContent = "--";
        document.getElementById("hdr-source").textContent = "REAL (Đang chờ)";

        document.getElementById("val-soil-pct").textContent = "--";
        document.getElementById("val-soil-mv").textContent = "--";
        document.getElementById("val-soil-raw").textContent = "--";
        document.getElementById("bar-soil-pct").style.width = "0%";
        const soilBadge = document.getElementById("soil-status-badge");
        soilBadge.className = "badge badge-offline";
        soilBadge.textContent = "CHƯA KẾT NỐI";

        const tankBadge = document.getElementById("tank-badge");
        tankBadge.className = "badge badge-offline";
        tankBadge.textContent = "CHƯA KẾT NỐI";
        document.getElementById("val-tank-text").textContent = "Chưa kết nối";
        document.getElementById("val-tank-text").style.color = "var(--text-secondary)";
        document.getElementById("val-tank-interlock").textContent = "Chờ kết nối phần cứng...";
        if (tankVisual) tankVisual.className = "tank-visual state-offline";

        const pumpBadge = document.getElementById("pump-badge");
        pumpBadge.className = "badge badge-offline";
        pumpBadge.textContent = "CHƯA KẾT NỐI";
        document.getElementById("val-mode-state").textContent = "CHƯA KẾT NỐI";
        document.getElementById("val-cycle-pumped").textContent = "0";
        if (barCycle) barCycle.style.width = "0%";
        if (pumpRotor) pumpRotor.classList.remove("is-running");

        document.getElementById("val-measured-at").textContent = "Chưa có dữ liệu";

        highlightModeButtons(null);
    }

    // Recent Commands & Live ACK Tracker
    renderCommandsTable(recentCmds);
    if (recentCmds.length > 0) {
        updateAckBox(recentCmds[0]);
    }
}

function highlightModeButtons(activeMode) {
    ["DISABLED", "AUTO", "MANUAL"].forEach((m) => {
        const btn = document.getElementById(`btn-mode-${m}`);
        if (!btn) return;
        btn.className = "btn btn-mode";
        if (m === activeMode) {
            btn.classList.add(`active-${m.toLowerCase()}`);
        }
    });
}

function updateAckBox(cmd) {
    const pill = document.getElementById("ack-status-pill");
    pill.className = `status-pill st-${cmd.status}`;
    pill.textContent = cmd.status;
    document.getElementById("ack-cmd-id").textContent = cmd.id;
    document.getElementById("ack-cmd-type").textContent = cmd.type;
    document.getElementById("ack-cmd-result").textContent =
        cmd.result || "Đang chờ phản hồi từ ESP32...";
}

// ============================================================================
// 4. CẬP NHẬT BIỂU ĐỒ LỊCH SỬ ĐỘ ẨM ĐẤT (VẼ THEO measured_at)
// ============================================================================
function renderCharts(items) {
    items = sortedTelemetry(items || []);
    const countBadge = document.getElementById("chart-sample-count");
    if (countBadge) {
        countBadge.textContent = `${items ? items.length : 0} mẫu`;
    }

    if (!soilChart) return;

    if (!items || items.length === 0) {
        soilChart.data.labels = [];
        soilChart.data.datasets.forEach((ds) => (ds.data = []));
        soilChart.update();
        return;
    }

    const startTh = parseFloat(document.getElementById("cfg-start-th").value) || 35;
    const stopTh = parseFloat(document.getElementById("cfg-stop-th").value) || 55;

    const labels = items.map((r) => {
        const t = formatShortTime(r.measured_at || r.received_at);
        return r.is_buffered_replay ? `${t} (Bù)` : t;
    });

    soilChart.data.labels = labels;
    soilChart.data.datasets[0].data = items.map((r) => r.sensors?.soil_moisture_index ?? null);
    soilChart.data.datasets[1].label = `Ngưỡng bật AUTO (${startTh}%)`;
    soilChart.data.datasets[1].data = items.map(() => startTh);
    soilChart.data.datasets[2].label = `Ngưỡng dừng AUTO (${stopTh}%)`;
    soilChart.data.datasets[2].data = items.map(() => stopTh);
    soilChart.update();
}

// ============================================================================
// 5. GỬI LỆNH ĐIỀU KHIỂN TỪ XA (F4)
// ============================================================================
async function postCommand(type, payload = {}) {
    try {
        const res = await fetch(`/api/v1/devices/${DEVICE_ID}/commands`, {
            method: "POST",
            headers: {
                "Content-Type": "application/json",
            },
            body: JSON.stringify({ type, payload }),
        });
        if (!res.ok) {
            const err = await res.json();
            showToast("Lỗi gửi lệnh: " + (err.detail || res.statusText), "error");
            return;
        }
        const data = await res.json();
        if (data.mqtt_published === false) showToast(data.note, "error");
        if (data.command) {
            updateAckBox(data.command);
        }
        if (!isSseConnected) {
            setTimeout(refreshDashboard, 250);
        }
    } catch (e) {
        console.error("Failed to send command:", e);
        showToast("Không thể kết nối tới máy chủ Backend.", "error");
    }
}

function sendEmergencyStop() {
    if (!isDeviceOnline) {
        showToast(
            "Thiết bị hiện chưa kết nối. Đang gửi STOP; cần ACK để xác nhận thiết bị đã dừng bơm.",
            "warn"
        );
    }
    postCommand("STOP", {});
}

function sendSetMode(mode) {
    if (!isDeviceOnline) {
        showToast(
            "Thiết bị phần cứng hiện chưa kết nối. Lệnh SET_MODE đang chờ phần cứng.",
            "warn"
        );
    }
    postCommand("SET_MODE", { mode });
}

function sendManualPumpOn(durationMs) {
    if (!isDeviceOnline) {
        showToast(
            "Thiết bị phần cứng hiện chưa kết nối. Không thể kích hoạt máy bơm thật.",
            "warn"
        );
    }
    postCommand("PUMP_ON", { duration_ms: durationMs });
}

function sendManualPumpOff() {
    postCommand("PUMP_OFF", {});
}

async function saveIrrigationConfig() {
    const body = {
        start_threshold: parseFloat(document.getElementById("cfg-start-th").value),
        stop_threshold: parseFloat(document.getElementById("cfg-stop-th").value),
        pulse_ms: parseInt(document.getElementById("cfg-pulse-ms").value, 10),
        soak_ms: parseInt(document.getElementById("cfg-soak-ms").value, 10),
        max_cycle_ms: 20000,
        max_continuous_ms: 10000,
    };
    if (!Object.values(body).every(Number.isFinite)
        || body.start_threshold < 5 || body.start_threshold > 90
        || body.stop_threshold < 10 || body.stop_threshold > 95
        || body.start_threshold >= body.stop_threshold
        || body.pulse_ms < 1000 || body.pulse_ms > 10000
        || body.soak_ms <= 0) {
        showToast("Kiểm tra ngưỡng bật < ngưỡng dừng, thời gian bơm 1–10 giây và thời gian chờ > 0.", "error");
        return;
    }
    try {
        const res = await fetch(`/api/v1/devices/${DEVICE_ID}/config`, {
            method: "PUT",
            headers: {
                "Content-Type": "application/json",
            },
            body: JSON.stringify(body),
        });
        if (res.ok) {
            const result = await res.json();
            if (result.mqtt_published) {
                showToast("Đã lưu cấu hình và gửi yêu cầu đồng bộ.", "success");
            } else {
                showToast("Đã lưu trên máy chủ. Hãy gửi lại khi có MQTT để đồng bộ ESP32.", "error");
            }
            await refreshDashboard();
        } else {
            const err = await res.json();
            showToast("Không thể lưu cấu hình: " + (err.detail || res.statusText), "error");
        }
    } catch (e) {
        console.error("Save config error:", e);
        showToast("Lỗi kết nối khi lưu cấu hình.", "error");
    }
}

async function calibrateSoilSensor(action) {
    const fb = document.getElementById("soil-calib-feedback");
    if (fb) {
        fb.style.color = "var(--accent-amber-soft)";
        fb.textContent = "Đang hiệu chuẩn và đồng bộ xuống mạch...";
    }
    try {
        const res = await fetch(`/api/v1/devices/${DEVICE_ID}/calibrate-soil`, {
            method: "POST",
            headers: {
                "Content-Type": "application/json",
            },
            body: JSON.stringify({ action }),
        });
        const data = await res.json();
        if (!res.ok) {
            if (fb) {
                fb.style.color = "var(--accent-crimson-soft)";
                fb.textContent = "Lỗi: " + (data.detail || res.statusText);
            }
            return;
        }
        if (data.mqtt_published === false) {
            if (fb) fb.textContent = "Đã lưu trên máy chủ. Chưa gửi được hiệu chuẩn qua MQTT.";
            return;
        }
        if (data.sync_command) {
            updateAckBox(data.sync_command);
        }
        const dryMv = data.soil_calibration?.dry_mv ?? 2450;
        const wetMv = data.soil_calibration?.wet_mv ?? 1250;
        const pct = data.updated_moisture_pct;
        if (fb) {
            fb.style.color = "var(--accent-emerald-soft)";
            if (action === "DRY") {
                fb.textContent =
                    `Đã lưu mốc KHÔ (0%) = ${dryMv} mV` +
                    (pct !== null && pct !== undefined ? ` -> Độ ẩm: ${pct.toFixed(1)}%` : "");
            } else if (action === "WET") {
                fb.textContent =
                    `Đã lưu mốc ƯỚT (100%) = ${wetMv} mV` +
                    (pct !== null && pct !== undefined ? ` -> Độ ẩm: ${pct.toFixed(1)}%` : "");
            } else {
                fb.textContent = `Đã khôi phục mặc định (${dryMv} / ${wetMv} mV)`;
            }
        }
        await refreshDashboard();
    } catch (e) {
        console.error("Soil calibration error:", e);
        if (fb) {
            fb.style.color = "var(--accent-crimson-soft)";
            fb.textContent = "Lỗi kết nối tới máy chủ Backend";
        }
    }
}

// ============================================================================
// 6. HIỂN THỊ BẢNG LỆNH, CẢNH BÁO & CHỈ SỐ N1-N5
// ============================================================================
function escapeCell(value) {
    return String(value).replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;")
        .replaceAll('"', "&quot;").replaceAll("'", "&#39;");
}

function renderCommandsTable(commands) {
    const cmdBadge = document.getElementById("menu-cmd-count");
    if (cmdBadge) {
        cmdBadge.textContent = String(commands ? commands.length : 0);
    }
    const tbody = document.getElementById("tbl-commands-body");
    if (!commands || commands.length === 0) {
        tbody.innerHTML = `<tr><td colspan="5" class="empty-row">Chưa có lệnh nào</td></tr>`;
        return;
    }
    tbody.innerHTML = commands
        .map(
            (c) => `
        <tr>
            <td class="mono">${formatShortTime(c.created_at)}</td>
            <td class="mono">${c.id}</td>
            <td><strong>${c.type}</strong></td>
            <td><span class="status-pill st-${c.status}">${c.status}</span></td>
            <td>${escapeCell(c.result || "--")}</td>
        </tr>
    `
        )
        .join("");
}

function renderAlertsTable(alerts) {
    const alertBadge = document.getElementById("menu-alert-count");
    const menuAlertDot = document.getElementById("menu-alert-dot");
    const openCount = Array.isArray(alerts) ? alerts.filter((a) => !a.closed_at).length : 0;
    if (alertBadge) {
        if (openCount > 0) {
            alertBadge.textContent = `${openCount} mở`;
            alertBadge.classList.add("has-alert-badge");
        } else {
            alertBadge.textContent = String(alerts ? alerts.length : 0);
            alertBadge.classList.remove("has-alert-badge");
        }
    }
    if (menuAlertDot) {
        menuAlertDot.classList.toggle("has-alerts", openCount > 0);
    }

    const tbody = document.getElementById("tbl-alerts-body");
    if (!alerts || alerts.length === 0) {
        tbody.innerHTML = `<tr><td colspan="5" class="empty-row">Hệ thống an toàn, chưa có cảnh báo</td></tr>`;
        return;
    }
    tbody.innerHTML = alerts
        .map((a) => {
            const isOpen = !a.closed_at;
            return `
            <tr>
                <td><strong>${escapeCell(a.code)}</strong></td>
                <td><span class="status-pill ${a.severity === "CRITICAL" ? "st-REJECTED" : "st-PENDING"}">${a.severity}</span></td>
                <td class="mono">${formatShortTime(a.opened_at)}</td>
                <td class="mono">${a.closed_at ? formatShortTime(a.closed_at) : "--"}</td>
                <td><span class="status-pill ${isOpen ? "st-REJECTED" : "st-COMPLETED"}">${isOpen ? "ĐANG MỞ" : "ĐÃ ĐÓNG"}</span></td>
            </tr>
        `;
        })
        .join("");
}

function renderReliabilityMetrics(m) {
    document.getElementById("met-n1-p95").textContent =
        m.n1_online_telemetry_p95_ms !== null && m.n1_online_telemetry_p95_ms !== undefined
            ? `${m.n1_online_telemetry_p95_ms} ms`
            : "Chưa có số liệu";
    document.getElementById("met-n2-ratio").textContent = m.delivery_ratio_pct != null
        ? `${m.delivery_ratio_pct}% (Thiếu: ${m.missing_seq_count ?? "--"})` : "Chưa có số liệu";
    document.getElementById("met-dup-replay").textContent = `${m.duplicates_dropped_count ?? "--"} trùng / ${m.buffered_replay_samples_count ?? "--"} bù`;
    document.getElementById("met-n3-stop").textContent =
        m.n3_stop_command_p95_ms !== null && m.n3_stop_command_p95_ms !== undefined
            ? `${m.n3_stop_command_p95_ms} ms`
            : "Chưa có số liệu";
    document.getElementById("met-total-saved").textContent = `${m.unique_samples_saved ?? "--"} mẫu (Boot #${m.boot_id ?? "--"})`;
}

function parseUtcDate(isoStr) {
    if (!isoStr) return null;
    let normalized = String(isoStr).trim();
    if (/^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(\.\d+)?$/.test(normalized)) {
        normalized = normalized.replace(" ", "T") + "Z";
    }
    const d = new Date(normalized);
    return isNaN(d.getTime()) ? null : d;
}

function formatShortTime(isoStr) {
    if (!isoStr) return "--";
    const d = parseUtcDate(isoStr);
    if (!d) return isoStr;
    return d.toLocaleTimeString("vi-VN", {
        hour12: false,
        timeZone: "Asia/Ho_Chi_Minh",
    });
}

window.addEventListener("DOMContentLoaded", () => {
    initMenuAndModals();
    initInteractiveMotion();
    initCharts();
    refreshDashboard();
    connectRealtimeStream();
    setInterval(() => {
        if (!isSseConnected || Date.now() - lastFullSyncAtMs >= 10000) {
            refreshDashboard();
        }
    }, 1000);
});
