/**
 * ITMS Mobile Companion Engine
 * Handles IndexedDB offline caching, camera capture, signal sensing, and background sync.
 */

// Global CSRF token interceptor for mobile companion AJAX calls
(function () {
    const originalFetch = window.fetch;
    window.fetch = function (resource, init) {
        init = init || {};
        const method = (init.method || "GET").toUpperCase();
        if (["POST", "PUT", "PATCH", "DELETE"].includes(method)) {
            const tokenMeta = document.querySelector('meta[name="csrf-token"]');
            const token = tokenMeta ? tokenMeta.getAttribute("content") : "";
            if (token) {
                init.headers = init.headers || {};
                if (init.headers instanceof Headers) {
                    if (!init.headers.has("X-CSRFToken")) {
                        init.headers.append("X-CSRFToken", token);
                    }
                } else if (Array.isArray(init.headers)) {
                    if (!init.headers.some(h => h[0] === "X-CSRFToken")) {
                        init.headers.push(["X-CSRFToken", token]);
                    }
                } else if (!init.headers["X-CSRFToken"]) {
                    init.headers["X-CSRFToken"] = token;
                }
            }
        }
        return originalFetch.call(this, resource, init);
    };
})();

function escapeHtml(str) {
    if (str === null || str === undefined) return "";
    return String(str)
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;")
        .replace(/'/g, "&#039;");
}

// Line icon from core/static/core/icons (same helper as utils.js, which this page does not load).
function icon(name, extraClass = "") {
    if (!/^[a-z0-9-]+$/.test(name || "")) return "";
    return `<span class="ico ico-${name}${extraClass ? " " + extraClass : ""}" aria-hidden="true"></span>`;
}

// Remove emoji and pictographs from text (older saved scan history and server messages may carry them).
function stripEmoji(text) {
    return String(text == null ? "" : text)
        .replace(/[\p{Extended_Pictographic}\u{FE0F}\u{20E3}\u{2713}-\u{2716}\u{27A1}\u{2794}\u{25CF}\u{25B2}\u{25BC}\u{23F3}-\u{23F9}]/gu, "")
        .replace(/\s{2,}/g, " ")
        .trim();
}

// The quick install code calls these console helpers; this page does not load the console scripts.
if (typeof window.showToastNotification !== "function") {
    window.showToastNotification = function (message, type) {
        showMobileToast(message, type === "error" || type === "warning");
    };
}
if (typeof window.getCsrfToken !== "function") {
    window.getCsrfToken = function () {
        const meta = document.querySelector('meta[name="csrf-token"]');
        return meta ? meta.getAttribute("content") || "" : "";
    };
}

function getOrCreateDeviceId() {
    let id = localStorage.getItem("itms_mobile_device_id");
    if (!id) {
        const randBytes = new Uint8Array(4);
        window.crypto.getRandomValues(randBytes);
        const hex = Array.from(randBytes, b => b.toString(16).padStart(2, "0")).join("").toUpperCase();
        id = "DEV-" + Date.now().toString(36).toUpperCase() + "-" + hex;
        localStorage.setItem("itms_mobile_device_id", id);
    }
    return id;
}

function _detectClientOS(ua) {
    if (/Android/i.test(ua)) return "Android";
    if (/iPhone|iPad/i.test(ua)) return "iPhone";
    if (/Windows/i.test(ua)) return "Windows Device";
    return "Smartphone";
}

function _detectClientBrowser(ua) {
    if (/Edg/i.test(ua)) return "Edge";
    if (/Chrome/i.test(ua)) return "Chrome";
    if (/Safari/i.test(ua)) return "Safari";
    if (/Firefox/i.test(ua)) return "Firefox";
    return "Browser";
}

function getDeviceName() {
    const ua = navigator.userAgent;
    return `${_detectClientOS(ua)} (${_detectClientBrowser(ua)})`;
}

function getTodayIsoKey() {
    const d = new Date();
    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

function getInitialUturnBatchIndex() {
    const todayKey = getTodayIsoKey();
    try {
        const savedDate = localStorage.getItem("itms_uturn_batch_date");
        if (savedDate !== todayKey) {
            localStorage.setItem("itms_uturn_batch_date", todayKey);
            localStorage.setItem("itms_uturn_batch_index", "1");
            return 1;
        }
        const saved = localStorage.getItem("itms_uturn_batch_index");
        if (saved && !Number.isNaN(Number.parseInt(saved, 10))) {
            return Math.max(1, Number.parseInt(saved, 10));
        }
    } catch (e) {
        console.warn("Storage access notice:", e);
    }
    return 1;
}

function generateUturnSessionId(batchIndex) {
    return "UTURN-" + Date.now().toString(36).toUpperCase() + "-" + (batchIndex || 1);
}

// ============================================================================
// State Management
// ============================================================================
const MobileState = {
    mode: "conveyor", // 'conveyor' | 'uturn'
    isOnline: false,
    pingLatency: 0,
    heartbeatTimer: null,
    syncInProgress: false,

    // Device identity & server load protection
    deviceId: getOrCreateDeviceId(),
    deviceName: getDeviceName(),
    isBlockedByLimit: false,
    activeQualityReport: null,
    qualityOrientation: null,
    inspectedOrientation: null,

    // Conveyor State (1-by-1 Bike Inspection)
    conveyor: {
        sequence: 1,
        bikeId: "BIKE-" + Date.now().toString(36).toUpperCase(),
        frontBlob: null,
        frontUrl: null,
        rearBlob: null,
        rearUrl: null,
        isComplete: false,
    },

    // U-Turn Walk State (Isolated Batch per Walk Session)
    uturn: {
        batchIndex: getInitialUturnBatchIndex(),
        walkSessionId: generateUturnSessionId(getInitialUturnBatchIndex()),
        startLeg: "REAR", // 'REAR' | 'FRONT'
        startLegChosen: false,
        phase: "REAR", // 'REAR' | 'FRONT'
        rearCount: 0,
        frontCount: 0,
        totalPhotos: 0,
        recentTiles: [],
    },

    // Stock & Inventory Scanner State
    stock: {
        shiftSuffix: document.querySelector('meta[name="shift-suffix"]')?.getAttribute("content") || "",
        shiftDate: document.querySelector('meta[name="shift-date"]')?.getAttribute("content") || "",
        subMode: "DISPATCH", // 'DISPATCH' | 'DELIVERY' | 'RETURN' | 'AUDIT'
        category: "PSV",     // 'PSV' | 'PMO'
        queue: [],
        blockedPlates: [],
        syncedSessionPlates: new Set(),
        scanHistory: [],
        recentScansCooldown: new Map(), // plate -> timestamp
        isSyncing: false,
        serverDispatchTotal: null, // database-confirmed kits taken to the line this day (all phones)
        isProcessingScan: false, // SAFE LINK: locks scanner until current plate is fully processed & displayed
        idleTimer: null,
        autoSync: localStorage.getItem("itms_mobile_auto_sync") !== "false",
        cameraStream: null,
        cameraFacing: "environment",
        isScanning: false,
        lastScannedCode: "",
        lastScannedTime: 0,
        torchActive: false,
        scanLoopId: null,
        barcodeDetector: null,
    }
};

// ============================================================================
// Global Mobile Toast Notification Component
// ============================================================================
function showMobileToast(message, isWarning = false) {
    let toast = document.getElementById("mobile-toast");
    if (!toast) {
        toast = document.createElement("div");
        toast.id = "mobile-toast";
        toast.setAttribute("role", "status");
        toast.setAttribute("aria-live", "polite");
        document.body.appendChild(toast);
    }
    toast.className = "mc-toast" + (isWarning ? " warn" : "");
    toast.textContent = stripEmoji(message);
    toast.style.opacity = "1";
    if (window._mobileToastTimer) clearTimeout(window._mobileToastTimer);
    window._mobileToastTimer = setTimeout(() => {
        if (toast) toast.style.opacity = "0";
    }, 2800);
}

// ============================================================================
// IndexedDB Local Storage (Zero Data Loss Outbox)
// ============================================================================
const DB_NAME = "ITMS_Mobile_DB";
const DB_VERSION = 1;
const STORE_NAME = "outbox_queue";

function openOutboxDB() {
    return new Promise((resolve, reject) => {
        const req = indexedDB.open(DB_NAME, DB_VERSION);
        req.onupgradeneeded = (e) => {
            const db = e.target.result;
            if (!db.objectStoreNames.contains(STORE_NAME)) {
                const store = db.createObjectStore(STORE_NAME, { keyPath: "id" });
                store.createIndex("status", "status", { unique: false });
                store.createIndex("captured_at", "captured_at", { unique: false });
            }
        };
        req.onsuccess = () => resolve(req.result);
        req.onerror = () => reject(req.error);
    });
}

async function savePhotoToOutbox(item) {
    try {
        const db = await openOutboxDB();
        return new Promise((resolve, reject) => {
            const tx = db.transaction(STORE_NAME, "readwrite");
            const store = tx.objectStore(STORE_NAME);
            const req = store.put(item);
            req.onsuccess = () => resolve(item);
            req.onerror = () => reject(req.error);
        });
    } catch (err) {
        console.error("IndexedDB write error:", err);
        return null;
    }
}

async function getPendingOutboxItems() {
    try {
        const db = await openOutboxDB();
        return new Promise((resolve, reject) => {
            const tx = db.transaction(STORE_NAME, "readonly");
            const store = tx.objectStore(STORE_NAME);
            const req = store.getAll();
            req.onsuccess = () => {
                const items = req.result || [];
                const pending = items.filter(i => i.status === "pending" || i.status === "failed");
                resolve(pending);
            };
            req.onerror = () => reject(req.error);
        });
    } catch (err) {
        return [];
    }
}

async function getOutboxItem(id) {
    if (!id) return null;
    try {
        const db = await openOutboxDB();
        return new Promise((resolve, reject) => {
            const tx = db.transaction(STORE_NAME, "readonly");
            const store = tx.objectStore(STORE_NAME);
            const req = store.get(id);
            req.onsuccess = () => resolve(req.result || null);
            req.onerror = () => reject(req.error);
        });
    } catch (err) {
        console.error("IndexedDB read item error:", err);
        return null;
    }
}

async function markOutboxItemSynced(id, serverMeta = null) {
    if (!id) return false;
    try {
        const db = await openOutboxDB();
        return new Promise((resolve) => {
            const tx = db.transaction(STORE_NAME, "readwrite");
            const store = tx.objectStore(STORE_NAME);
            const getReq = store.get(id);
            getReq.onsuccess = () => {
                const existing = getReq.result;
                if (!existing) {
                    resolve(false);
                    return;
                }
                existing.status = "synced";
                existing.synced_at = new Date().toISOString();
                if (serverMeta && typeof serverMeta === "object") {
                    if (serverMeta.server_url) existing.server_url = serverMeta.server_url;
                    if (serverMeta.image_id) existing.image_id = serverMeta.image_id;
                    if (serverMeta.batch_id) existing.batch_id = serverMeta.batch_id;
                }
                store.put(existing);
            };
            getReq.onerror = () => resolve(false);
            tx.oncomplete = () => resolve(true);
            tx.onerror = () => resolve(false);
        });
    } catch (err) {
        console.error("IndexedDB markSynced error:", err);
        return false;
    }
}

async function deleteOutboxItem(id) {
    if (!id) return false;
    try {
        const db = await openOutboxDB();
        return new Promise((resolve) => {
            const tx = db.transaction(STORE_NAME, "readwrite");
            const store = tx.objectStore(STORE_NAME);
            store.delete(id);
            tx.oncomplete = () => resolve(true);
            tx.onerror = () => resolve(false);
        });
    } catch (err) {
        console.error("IndexedDB delete error:", err);
        return false;
    }
}

async function clearOutboxItemsForSession({
    uturnSessionId = null,
    bikeClientId = null,
    syncedOnly = false,
    staleSyncedOlderThanMs = null,
    activeUturnSessionId = null,
    activeBikeId = null,
} = {}) {
    try {
        const db = await openOutboxDB();
        return new Promise((resolve) => {
            const tx = db.transaction(STORE_NAME, "readwrite");
            const store = tx.objectStore(STORE_NAME);
            const req = store.getAll();
            const now = Date.now();
            req.onsuccess = () => {
                const items = req.result || [];
                items.forEach((item) => {
                    if (!item || !item.id) return;
                    if (syncedOnly && item.status !== "synced") return;

                    let shouldDelete = false;
                    if (uturnSessionId && item.uturn_session_id === uturnSessionId) {
                        shouldDelete = true;
                    } else if (bikeClientId && item.bike_client_id === bikeClientId) {
                        shouldDelete = true;
                    } else if (staleSyncedOlderThanMs && item.status === "synced") {
                        const isActiveUturn = activeUturnSessionId && item.uturn_session_id === activeUturnSessionId;
                        const isActiveBike = activeBikeId && item.bike_client_id === activeBikeId;
                        if (!isActiveUturn && !isActiveBike) {
                            const refIso = item.synced_at || item.captured_at;
                            const refTs = refIso ? Date.parse(refIso) : 0;
                            if (!refTs || (now - refTs) > staleSyncedOlderThanMs) {
                                shouldDelete = true;
                            }
                        }
                    }

                    if (shouldDelete) {
                        store.delete(item.id);
                    }
                });
            };
            req.onerror = () => resolve(false);
            tx.oncomplete = () => resolve(true);
            tx.onerror = () => resolve(false);
        });
    } catch (err) {
        console.warn("IndexedDB session cleanup error:", err);
        return false;
    }
}

async function refreshOutboxCount() {
    const pending = await getPendingOutboxItems();
    const count = pending.length;
    const countElem = document.getElementById("outbox-count-text");
    const iconElem = document.getElementById("outbox-icon");

    const tray = document.getElementById("outbox-tray");
    if (tray) tray.classList.toggle("has-pending", count > 0);
    if (countElem) {
        if (count === 0) {
            countElem.textContent = "All photos sent";
            if (iconElem) iconElem.innerHTML = icon("yes");
        } else {
            const noun = count === 1 ? "photo" : "photos";
            countElem.textContent = `${count} ${noun} waiting, ${MobileState.isOnline ? "sending now" : "saved on this phone"}`;
            if (iconElem) iconElem.innerHTML = icon("upload");
        }
    }

    renderOutboxDrawerItems(pending);
}

function renderOutboxDrawerItems(items) {
    const listElem = document.getElementById("outbox-items-list");
    if (!listElem) return;

    if (items.length === 0) {
        listElem.innerHTML = '<div class="empty-outbox-message">Nothing waiting. Every photo has been sent.</div>';
        return;
    }

    const statusWords = { pending: "Waiting", failed: "Will retry", uploading: "Sending" };
    listElem.innerHTML = items.map(item => {
        const side = String(item.orientation || "").toUpperCase() === "FRONT" ? "Front" : "Rear";
        const where = item.mode === "conveyor" ? `bike ${escapeHtml(item.sequence_number)}` : `walk photo ${escapeHtml(item.sequence_number)}`;
        return `
        <div class="outbox-item-row">
            <div>
                <strong>${side}</strong>, ${where}
                <span class="outbox-item-time tnum">${new Date(item.captured_at).toLocaleTimeString()}</span>
            </div>
            <span class="badge ${item.status === 'failed' ? 'badge-red' : 'badge-secondary'}">${statusWords[item.status] || escapeHtml(item.status)}</span>
        </div>`;
    }).join("");
}

// ============================================================================
// Network Heartbeat & Signal Sensing (Device Session Limits Protected)
// ============================================================================
async function pingServer() {
    const start = performance.now();
    try {
        const controller = new AbortController();
        const timeoutId = setTimeout(() => controller.abort(), 2500);

        const pingUrl = new URL("/api/mobile/ping/", window.location.origin);
        pingUrl.searchParams.set("device_id", MobileState.deviceId);
        pingUrl.searchParams.set("device_name", MobileState.deviceName);
        pingUrl.searchParams.set("mode", MobileState.mode);
        const resp = await fetch(pingUrl.toString(), {
            method: "GET",
            cache: "no-store",
            signal: controller.signal
        });
        clearTimeout(timeoutId);

        if (resp.status === 429) {
            // Server capacity limit reached
            const limitData = await resp.json();
            showDeviceLimitModal(limitData);
            setOnlineStatus(false, 0);
            return;
        }

        if (resp.ok) {
            hideDeviceLimitModal();
            const latency = Math.round(performance.now() - start);
            const data = await resp.json();
            setOnlineStatus(true, latency);
            if (data.today_uturn_batch_index && MobileState.uturn.totalPhotos === 0) {
                const sIdx = Number.parseInt(data.today_uturn_batch_index, 10);
                if (!Number.isNaN(sIdx) && sIdx !== MobileState.uturn.batchIndex) {
                    MobileState.uturn.batchIndex = sIdx;
                    MobileState.uturn.walkSessionId = generateUturnSessionId(sIdx);
                    updateUturnBatchIndicator();
                }
            }
            if (data.batch_label || data.batch_photos !== undefined) {
                updateBatchCapacityUI(data);
            }
        } else {
            setOnlineStatus(false, 0);
        }
    } catch (err) {
        setOnlineStatus(false, 0);
    }
}

function updateBatchCapacityUI(batchData) {
    // Batches roll over on the server without anything for the phone to show; kept as a hook for pingServer().
    return batchData;
}

function showDeviceLimitModal(data) {
    MobileState.isBlockedByLimit = true;
    const modal = document.getElementById("device-limit-modal");
    if (!modal) return;

    const maxCount = document.getElementById("limit-max-count");
    const infoElem = document.getElementById("active-device-info");

    if (maxCount && data.max_allowed) maxCount.textContent = data.max_allowed;
    if (infoElem && data.active_devices && data.active_devices.length > 0) {
        const modeWords = { conveyor: "bikes come to me", uturn: "walking to the bikes", stock: "scanning plates", order: "quick install" };
        infoElem.innerHTML = data.active_devices.map(d =>
            `<strong>${escapeHtml(d.device_name)}</strong> (${escapeHtml(d.client_ip || "local network")}), ${escapeHtml(modeWords[d.mode] || d.mode || "")}`
        ).join("<br>");
    } else if (infoElem) {
        infoElem.textContent = "Another phone is connected.";
    }

    modal.style.display = "flex";
}

function hideDeviceLimitModal() {
    MobileState.isBlockedByLimit = false;
    const modal = document.getElementById("device-limit-modal");
    if (modal) modal.style.display = "none";
}

function retryDeviceConnection() {
    void pingServer();
}

async function disconnectDeviceSession() {
    if (!confirm("Disconnect this phone? Another phone can then connect in its place.")) return;

    try {
        await fetch("/api/mobile/disconnect/", {
            method: "POST",
            headers: { "Content-Type": "application/x-www-form-urlencoded" },
            body: `device_id=${encodeURIComponent(MobileState.deviceId)}`
        });
    } catch (e) {}

    alert("This phone is disconnected. Close this page, or open it again to reconnect.");
    location.reload();
}

function setOnlineStatus(online, latency) {
    const wasOffline = !MobileState.isOnline && online;
    MobileState.isOnline = online;
    MobileState.pingLatency = latency;

    const pill = document.getElementById("signal-pill");
    const text = document.getElementById("signal-text");
    const banner = document.getElementById("network-alert-banner");

    if (pill && text) {
        pill.classList.remove("online", "weak", "offline");
        if (online) {
            if (latency < 100) {
                pill.classList.add("online");
                text.textContent = `Online (${latency}ms)`;
            } else {
                pill.classList.add("weak");
                text.textContent = `Weak (${latency}ms)`;
            }
            if (banner) banner.style.display = "none";
        } else {
            pill.classList.add("offline");
            text.textContent = MobileState.isBlockedByLimit ? "Another phone is connected" : "No signal";
            if (banner && !MobileState.isBlockedByLimit) banner.style.display = "flex";
        }
    }

    // Trigger auto-drain if transitioning back into Wi-Fi range
    if (wasOffline || (online && !MobileState.syncInProgress)) {
        void drainOutboxQueue();
    }
}

function startHeartbeat() {
    void pingServer();
    if (MobileState.heartbeatTimer) clearInterval(MobileState.heartbeatTimer);
    MobileState.heartbeatTimer = setInterval(() => {
        void pingServer();
    }, 3500);
}

// ============================================================================
// Outbox Synchronization Worker
// ============================================================================
async function drainOutboxQueue() {
    if (MobileState.syncInProgress || !MobileState.isOnline || MobileState.isBlockedByLimit) return;

    const pending = await getPendingOutboxItems();
    if (pending.length === 0) return;

    MobileState.syncInProgress = true;
    const btnSync = document.getElementById("btn-sync-now");
    if (btnSync) btnSync.textContent = "Sending...";

    for (const item of pending) {
        if (!MobileState.isOnline || MobileState.isBlockedByLimit) break;

        const formData = new FormData();
        formData.append("photo", item.blob, item.filename);
        formData.append("mode", item.mode);
        formData.append("orientation", item.orientation);
        formData.append("bike_client_id", item.bike_client_id || "");
        formData.append("sequence_number", item.sequence_number || "1");
        formData.append("captured_at", item.captured_at);
        formData.append("device_id", MobileState.deviceId);
        formData.append("device_name", MobileState.deviceName);
        if (item.uturn_session_id) {
            formData.append("uturn_session_id", item.uturn_session_id);
        }
        if (item.uturn_batch_index) {
            formData.append("uturn_batch_index", String(item.uturn_batch_index));
        }
        if (item.batch_label) {
            formData.append("batch_label", item.batch_label);
        }
        if (item.is_replacement) {
            formData.append("is_replacement", "true");
        }
        if (item.replace_sequence_number) {
            formData.append("replace_sequence_number", String(item.replace_sequence_number));
        }

        try {
            const resp = await fetch("/api/mobile/upload/", {
                method: "POST",
                body: formData
            });

            if (resp.status === 429) {
                const limitData = await resp.json();
                showDeviceLimitModal(limitData);
                break;
            }

            if (resp.ok) {
                const data = await resp.json();
                if (data.success) {
                    const rawVault = data.vault_file ? String(data.vault_file).replace(/\\/g, "/").replace(/^\/+/, "") : "";
                    const serverUrl = rawVault ? (rawVault.startsWith("media/") ? `/${rawVault}` : `/media/${rawVault}`) : null;

                    await markOutboxItemSynced(item.id, {
                        server_url: serverUrl,
                        image_id: data.image_id,
                        batch_id: data.batch_id,
                    });

                    if (item.mode === "uturn" && serverUrl && Array.isArray(MobileState.uturn.recentTiles)) {
                        const tile = MobileState.uturn.recentTiles.find(t => t.id === item.id);
                        if (tile && tile.serverUrl !== serverUrl) {
                            tile.serverUrl = serverUrl;
                            saveUturnSessionState();
                        }
                    }

                    await refreshOutboxCount();

                    // Update live batch capacity bar
                    if (data.batch_label || data.batch_photos !== undefined) {
                        updateBatchCapacityUI(data);
                    }

                    // If photo quality has blur or exposure defects, show correction advice
                    if (data.quality_report && data.quality_report.has_issues) {
                        showQualityWarning(data.quality_report, item.orientation);
                    }
                }
            } else if (resp.status === 400) {
                let errData = null;
                try {
                    errData = await resp.json();
                } catch (_) {}

                if (errData && errData.code === "LANDSCAPE_NOT_ALLOWED") {
                    await deleteOutboxItem(item.id);
                    await refreshOutboxCount();
                    showMobileToast(
                        errData.error || "Hold your phone upright (vertical/portrait). Landscape photos cannot be uploaded in Off-Conveyor mode.",
                        true
                    );
                    continue;
                }
                break;
            } else {
                // Stop drain on server error to avoid rapid retries
                break;
            }
        } catch (uploadErr) {
            console.warn("Upload connection dropped:", uploadErr);
            setOnlineStatus(false, 0);
            break;
        }
    }

    MobileState.syncInProgress = false;
    if (btnSync) btnSync.textContent = "Send now";
    await refreshOutboxCount();
}

function manualSyncOutbox(e) {
    if (e) e.stopPropagation();
    pingServer().then(() => {
        void drainOutboxQueue();
    }).catch(() => {});
}

function updateUturnBatchIndicator() {
    const indicator = document.getElementById("uturn-batch-indicator");
    if (indicator) {
        indicator.textContent = `Walk ${MobileState.uturn.batchIndex}`;
    }
}

// ============================================================================
// Mode Switching (Conveyor vs U-Turn vs Stock)
// ============================================================================
function switchMobileMode(mode) {
    if (mode !== "stock" && MobileState.stock && MobileState.stock.isScanning) {
        stopStockCameraScanner();
    }
    MobileState.mode = mode;

    document.querySelectorAll(".mode-btn").forEach(btn => {
        btn.classList.remove("active");
        if (btn.getAttribute("role") === "radio") btn.setAttribute("aria-checked", "false");
    });
    document.querySelectorAll(".mode-container").forEach(c => {
        c.classList.remove("active");
        c.style.display = "none";
    });

    // Header title, capture style switch and bottom tab follow the mode.
    const isCapture = (mode === "conveyor" || mode === "uturn");
    if (isCapture) MobileState.lastCaptureMode = mode;
    const titleEl = document.getElementById("mc-title");
    if (titleEl) titleEl.textContent = isCapture ? "Capture" : (mode === "stock" ? "Plate stock" : "Quick install");
    const seg = document.getElementById("mc-capture-seg");
    if (seg) seg.hidden = !isCapture;
    const capTab = document.getElementById("btn-tab-capture");
    if (capTab) capTab.classList.toggle("active", isCapture);
    const activeBtn = document.getElementById(`btn-mode-${mode}`);
    if (activeBtn && activeBtn.getAttribute("role") === "radio") activeBtn.setAttribute("aria-checked", "true");
    const scroller = document.getElementById("mc-scroll");
    if (scroller) scroller.scrollTop = 0;

    if (mode === "conveyor") {
        const btn = document.getElementById("btn-mode-conveyor");
        if (btn) btn.classList.add("active");
        const cont = document.getElementById("container-conveyor");
        if (cont) {
            cont.classList.add("active");
            cont.style.display = "block";
        }
    } else if (mode === "uturn") {
        const btn = document.getElementById("btn-mode-uturn");
        if (btn) btn.classList.add("active");
        const cont = document.getElementById("container-uturn");
        if (cont) {
            cont.classList.add("active");
            cont.style.display = "block";
        }
        updateUturnBatchIndicator();
        applyUturnPhaseUI(MobileState.uturn.phase);
        updateUturnShutterCounter();
    } else if (mode === "stock") {
        const btn = document.getElementById("btn-mode-stock");
        if (btn) btn.classList.add("active");
        const cont = document.getElementById("container-stock");
        if (cont) {
            cont.classList.add("active");
            cont.style.display = "block";
        }
        renderStockActivityFeed();
        renderBlockedPlatesTray();
        updateScannerStats();
        void syncBlockedPlatesWithServer();
    } else if (mode === "order") {
        const btn = document.getElementById("btn-mode-order");
        if (btn) btn.classList.add("active");
        const cont = document.getElementById("container-order");
        if (cont) {
            cont.classList.add("active");
            cont.style.display = "flex";
        }
        if (typeof loadMobilePendingOrdersList === "function") {
            loadMobilePendingOrdersList();
        }
    }
    document.querySelectorAll(".mc-tab").forEach(t => {
        if (t.classList.contains("active")) t.setAttribute("aria-current", "page");
        else t.removeAttribute("aria-current");
    });
}

// Bottom tab "Capture": back to the capture style used last (bikes come to me, or I walk to the bikes).
function openCaptureTab() {
    switchMobileMode(MobileState.lastCaptureMode === "uturn" ? "uturn" : "conveyor");
}

// Show only the tabs this person may use (capabilities at the active bond). The server enforces every rule.
async function applyMobileTabAccess() {
    try {
        const resp = await fetch("/api/me/capabilities/", { headers: { Accept: "application/json" } });
        if (!resp.ok) return;
        const data = await resp.json();
        if (!data || !data.success || data.enforced === false || data.is_platform_admin) return;
        const caps = new Set(data.capabilities || []);
        const tabs = Array.from(document.querySelectorAll(".mc-tab[data-cap]"));
        const allowed = t => (t.getAttribute("data-cap") || "").split(/\s+/).some(c => caps.has(c));
        if (!tabs.some(allowed)) return; // never leave the phone with no tabs at all
        tabs.forEach(t => t.classList.toggle("mc-hidden", !allowed(t)));
        const current = MobileState.mode;
        const currentTab = (current === "conveyor" || current === "uturn") ? document.getElementById("btn-tab-capture")
            : document.getElementById(`btn-mode-${current}`);
        if (currentTab && currentTab.classList.contains("mc-hidden")) {
            const first = tabs.find(allowed);
            if (first) first.click();
        }
    } catch (e) {
        console.debug("Tab access check skipped:", e);
    }
}

// ============================================================================
// MODE 3: Stock QR & Barcode Scanner Actions
// ============================================================================
function setStockSubMode(subMode) {
    MobileState.stock.subMode = subMode;
    const pillDispatch = document.getElementById("pill-stock-dispatch");
    const pillDelivery = document.getElementById("pill-stock-delivery");
    const pillReturn = document.getElementById("pill-stock-return");
    const pillAudit = document.getElementById("pill-stock-audit");

    [[pillDispatch, "DISPATCH"], [pillDelivery, "DELIVERY"], [pillReturn, "RETURN"], [pillAudit, "AUDIT"]].forEach(([pill, key]) => {
        if (!pill) return;
        pill.classList.toggle("active", subMode === key);
        pill.setAttribute("aria-pressed", subMode === key ? "true" : "false");
    });

    const titleMap = {
        "DISPATCH": "Dispatch to the line",
        "DELIVERY": "Delivery into stock",
        "RETURN": "Returns from the line",
        "AUDIT": "Audit count",
    };
    const titleElem = document.getElementById("stock-target-title");
    if (titleElem) titleElem.textContent = titleMap[subMode] || "Scan plates";
    updateScannerStats();
}


function updateMobileStockStatusBadge(cleanPlate, stockStatus, category, isBlocked) {
    const viewport = document.getElementById("stock-camera-viewport");
    const liveBadge = document.getElementById("stock-scan-live-badge");
    const statusPill = document.getElementById("stock-live-badge-status");
    const plateSpan = document.getElementById("stock-live-badge-plate");
    const catSpan = document.getElementById("stock-live-badge-cat");
    const descDiv = document.getElementById("stock-live-badge-desc");

    const insCard = document.getElementById("stock-live-inspector-card");
    const insPlate = document.getElementById("mobile-ins-plate");
    const insStatus = document.getElementById("mobile-ins-status");
    const insCat = document.getElementById("mobile-ins-cat");
    const insDesc = document.getElementById("mobile-ins-desc");

    const badgeText = stripEmoji(stockStatus.badge || (isBlocked ? "Not on stock" : "On stock"));
    const badgeDesc = stockStatus.desc || (isBlocked ? "Not in stock. Set the box aside." : "In stock. Ready to take to the line.");
    const statusCode = stockStatus.code || (isBlocked ? "NOT_ON_STOCK" : "ON_STOCK");

    // Viewport aim-frame glow classes
    if (viewport) {
        viewport.classList.remove("detected-error", "detected-on-stock", "detected-not-on-stock", "detected-dispatched", "detected-installed", "detected");
        if (isBlocked) {
            viewport.classList.add("detected-not-on-stock");
        } else if (statusCode === "DISPATCHED") {
            viewport.classList.add("detected-dispatched");
        } else if (statusCode === "ALREADY_INSTALLED") {
            viewport.classList.add("detected-installed");
        } else {
            viewport.classList.add("detected-on-stock");
        }
        setTimeout(() => {
            if (viewport) viewport.classList.remove("detected-error", "detected-on-stock", "detected-not-on-stock", "detected-dispatched", "detected-installed", "detected");
        }, 1200);
    }

    // Viewport Live Badge
    if (liveBadge && statusPill && plateSpan) {
        plateSpan.textContent = cleanPlate;
        plateSpan.className = "plate" + (category === "PMO" ? " pmo" : "");
        if (catSpan) catSpan.textContent = category || "PSV";
        statusPill.textContent = badgeText;
        if (descDiv) descDiv.textContent = badgeDesc;

        liveBadge.classList.toggle("bad", !!isBlocked);

        liveBadge.style.display = "block";
        if (window._liveBadgeTimer) clearTimeout(window._liveBadgeTimer);
        window._liveBadgeTimer = setTimeout(() => {
            if (liveBadge) liveBadge.style.display = "none";
        }, 3500);
    }

    // Persistent Inspector Card
    if (insCard && insPlate) {
        insCard.style.display = "block";
        insCard.classList.toggle("bad", !!isBlocked);
        insPlate.textContent = cleanPlate;
        insPlate.className = "plate" + (category === "PMO" ? " pmo" : "");
        if (insCat) {
            insCat.textContent = category || "PSV";
            insCat.className = `badge ${category === "PMO" ? "badge-yellow" : "badge-muted"}`;
        }
        if (insStatus) {
            insStatus.textContent = badgeText;
            insStatus.className = `badge ${stockStatus.badge_class || (isBlocked ? "badge-red" : "badge-green")}`;
        }
        if (insDesc) {
            insDesc.textContent = badgeDesc;
        }
    }
}

function setStockCategory(cat) {
    MobileState.stock.category = cat;
    const btnPsv = document.getElementById("btn-cat-psv");
    const btnPmo = document.getElementById("btn-cat-pmo");
    if (btnPsv) btnPsv.classList.toggle("active", cat === "PSV");
    if (btnPmo) btnPmo.classList.toggle("active", cat === "PMO");
    if (btnPsv) btnPsv.setAttribute("aria-checked", cat === "PSV" ? "true" : "false");
    if (btnPmo) btnPmo.setAttribute("aria-checked", cat === "PMO" ? "true" : "false");
}

// ============================================================================
// MODE 3: Stock Live Camera QR & Barcode Scanner Engine
// ============================================================================

function extractPlateFromScannedCode(rawCode) {
    if (!rawCode) return "";
    let str = rawCode.trim();

    // 1. If it's a URL, extract search query params or URL path segment
    if (str.startsWith("http://") || str.startsWith("https://")) {
        try {
            const url = new URL(str);
            const codeParam = url.searchParams.get("code") || url.searchParams.get("kit") || url.searchParams.get("plate");
            if (codeParam) str = codeParam;
            else {
                const parts = url.pathname.split("/").filter(Boolean);
                if (parts.length > 0) str = parts[parts.length - 1];
            }
        } catch (e) {}
    }

    // 2. Remove common system prefixes (e.g. "IK-", "KIT:", "PLATE:", "REG:")
    str = str.replace(/^(KIT:|PLATE:|REG:|IK-)/i, "");

    // 3. Match Ugandan vehicle registration format (e.g. UMA 711PW, UMA711PW, UFX 123A)
    const match = str.match(/([A-Z]{3})\s*([0-9]{3,4})\s*([A-Z]{1,2})/i) || str.match(/([A-Z]{2,3})[0-9]{3,4}[A-Z]{1,2}/i);
    if (match) {
        return match[0].replace(/\s+/g, "").toUpperCase();
    }

    // 4. Fallback: sanitize alphanumeric string
    return str.replace(/[^A-Za-z0-9]/g, "").toUpperCase();
}

function playScanBeep(success = true) {
    try {
        const audioCtx = new (window.AudioContext || window.webkitAudioContext)();
        const osc = audioCtx.createOscillator();
        const gain = audioCtx.createGain();
        osc.connect(gain);
        gain.connect(audioCtx.destination);

        if (success) {
            osc.type = "sine";
            osc.frequency.setValueAtTime(880, audioCtx.currentTime);
            osc.frequency.setValueAtTime(1320, audioCtx.currentTime + 0.08);
            gain.gain.setValueAtTime(0.18, audioCtx.currentTime);
            gain.gain.exponentialRampToValueAtTime(0.01, audioCtx.currentTime + 0.22);
            osc.start(audioCtx.currentTime);
            osc.stop(audioCtx.currentTime + 0.22);
        } else {
            osc.type = "sawtooth";
            osc.frequency.setValueAtTime(240, audioCtx.currentTime);
            gain.gain.setValueAtTime(0.2, audioCtx.currentTime);
            gain.gain.exponentialRampToValueAtTime(0.01, audioCtx.currentTime + 0.28);
            osc.start(audioCtx.currentTime);
            osc.stop(audioCtx.currentTime + 0.28);
        }
    } catch (e) {
        // AudioContext may be restricted before user gesture
    }
}

function resetStockIdleTimer() {
    if (MobileState.stock.idleTimer) clearTimeout(MobileState.stock.idleTimer);
    MobileState.stock.idleTimer = setTimeout(() => {
        if (MobileState.stock.isScanning) {
            stopStockCameraScanner();
            if (typeof showMobileToast === "function") {
                showMobileToast("Camera paused after 3 minutes with no scans. Tap Start camera to go on.", true);
            }
        }
    }, 180000);
}

async function toggleStockCameraScanner() {
    if (MobileState.stock.isScanning) {
        stopStockCameraScanner();
    } else {
        await startStockCameraScanner();
    }
}

async function startStockCameraScanner() {
    const video = document.getElementById("stock-scanner-video");
    const viewport = document.getElementById("stock-camera-viewport");
    const btnToggle = document.getElementById("btn-toggle-stock-camera");
    const btnTorch = document.getElementById("btn-stock-torch");
    const btnFlip = document.getElementById("btn-stock-flip");

    // Check if running on non-secure HTTP context on mobile
    const isLocal = (window.location.hostname === "localhost" || window.location.hostname === "127.0.0.1");
    if (!window.isSecureContext && !isLocal) {
        const httpsUrl = `https://${window.location.hostname}:443/mobile/`;
        if (confirm("The live camera only works on the secure (https) address.\n\nOpen the secure address now?\n\n(If the phone browser warns you, tap Advanced, then Proceed.)")) {
            window.location.href = httpsUrl;
            return;
        }
    }

    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
        const httpsUrl = `https://${window.location.hostname}:443/mobile/`;
        if (confirm("This phone browser blocks the camera on this address.\n\nTap OK to open the secure (https) address.")) {
            window.location.href = httpsUrl;
        } else {
            alert("The camera is off on this address. Type plates in the box below, or open the secure (https) address.");
        }
        return;
    }

    try {
        if (btnToggle) {
            btnToggle.innerHTML = `<span class="spinner-border"></span><span>Opening camera...</span>`;
            btnToggle.disabled = true;
        }

        const constraints = {
            video: {
                facingMode: { ideal: MobileState.stock.cameraFacing },
                width: { ideal: 1280, min: 640 },
                height: { ideal: 720, min: 480 },
                focusMode: { ideal: "continuous" },
                advanced: [{ focusMode: "continuous" }]
            },
            audio: false,
        };

        const stream = await navigator.mediaDevices.getUserMedia(constraints);
        MobileState.stock.cameraStream = stream;
        const trackObj = stream.getVideoTracks()[0];
        if (trackObj && trackObj.applyConstraints) {
            trackObj.applyConstraints({
                advanced: [{ focusMode: "continuous" }]
            }).catch(() => {});
        }
        MobileState.stock.isScanning = true;
        MobileState.stock.isProcessingScan = false;
        resetStockIdleTimer();

        if (video) {
            video.srcObject = stream;
            await video.play();
        }

        if (viewport) {
            viewport.style.display = "flex";
        }

        // Check torch capability
        const track = stream.getVideoTracks()[0];
        if (track && track.getCapabilities && track.getCapabilities().torch) {
            if (btnTorch) btnTorch.style.display = "inline-flex";
        } else {
            if (btnTorch) btnTorch.style.display = "none";
        }
        if (btnFlip) btnFlip.style.display = "inline-flex";

        if (btnToggle) {
            btnToggle.disabled = false;
            btnToggle.classList.add("running");
            btnToggle.innerHTML = `${icon("stop")}<span>Stop camera</span>`;
        }

        // Initialize BarcodeDetector if available
        if ("BarcodeDetector" in window && !MobileState.stock.barcodeDetector) {
            try {
                MobileState.stock.barcodeDetector = new BarcodeDetector({
                    formats: ["qr_code", "code_128", "code_39", "ean_13", "data_matrix", "upc_a"],
                });
            } catch (e) {
                console.warn("BarcodeDetector initialization failed, using canvas fallback:", e);
            }
        }

        startStockScanLoop();
        showMobileToast("Camera on. Point it at the plate QR code or barcode.");
    } catch (err) {
        console.error("Camera access error:", err);
        let errorMsg = `Cannot access camera: ${err.message || err.name}.`;
        if (err.name === "NotAllowedError" || err.name === "PermissionDeniedError") {
            errorMsg = "Camera permission was refused. Allow the camera in your browser settings (tap the lock next to the address).";
        } else if (err.name === "NotFoundError" || err.name === "DevicesNotFoundError") {
            errorMsg = "No camera found on this phone. Type plates in the box below.";
        } else if (err.name === "NotReadableError" || err.name === "TrackStartError") {
            errorMsg = "Another app or tab is using the camera. Close it and try again.";
        }
        alert(errorMsg);
        if (btnToggle) {
            btnToggle.disabled = false;
            btnToggle.classList.remove("running");
            btnToggle.innerHTML = `${icon("scan")}<span>Start camera</span>`;
        }
        MobileState.stock.isScanning = false;
    }
}

function stopStockCameraScanner() {
    if (MobileState.stock.idleTimer) {
        clearTimeout(MobileState.stock.idleTimer);
        MobileState.stock.idleTimer = null;
    }

    if (MobileState.stock.scanLoopId) {
        cancelAnimationFrame(MobileState.stock.scanLoopId);
        MobileState.stock.scanLoopId = null;
    }

    if (MobileState.stock.cameraStream) {
        MobileState.stock.cameraStream.getTracks().forEach(track => {
            try { track.stop(); } catch(e){}
        });
        MobileState.stock.cameraStream = null;
    }

    MobileState.stock.isScanning = false;
    MobileState.stock.torchActive = false;
    MobileState.stock.isProcessingScan = false;

    const viewport = document.getElementById("stock-camera-viewport");
    const video = document.getElementById("stock-scanner-video");
    const btnToggle = document.getElementById("btn-toggle-stock-camera");
    const btnTorch = document.getElementById("btn-stock-torch");
    const btnFlip = document.getElementById("btn-stock-flip");

    if (video) video.srcObject = null;
    if (viewport) {
        viewport.style.display = "none";
        viewport.classList.remove("detected");
    }
    if (btnTorch) {
        btnTorch.style.display = "none";
        btnTorch.classList.remove("on");
    }
    if (btnFlip) btnFlip.style.display = "none";

    if (btnToggle) {
        btnToggle.disabled = false;
        btnToggle.classList.remove("running");
        btnToggle.innerHTML = `${icon("scan")}<span>Start camera</span>`;
    }
}

// Ensure camera stops cleanly when navigating away or switching apps
document.addEventListener("visibilitychange", () => {
    if (document.hidden && MobileState.stock && MobileState.stock.isScanning) {
        stopStockCameraScanner();
    }
});
window.addEventListener("pagehide", () => {
    if (MobileState.stock && MobileState.stock.isScanning) {
        stopStockCameraScanner();
    }
});

function toggleStockTorch() {
    if (!MobileState.stock.cameraStream) return;
    const track = MobileState.stock.cameraStream.getVideoTracks()[0];
    if (!track || !track.applyConstraints) return;

    MobileState.stock.torchActive = !MobileState.stock.torchActive;
    track.applyConstraints({
        advanced: [{ torch: MobileState.stock.torchActive }]
    }).then(() => {
        const btnTorch = document.getElementById("btn-stock-torch");
        if (btnTorch) {
            btnTorch.classList.toggle("on", MobileState.stock.torchActive);
        }
    }).catch(err => {
        console.warn("Torch error:", err);
    });
}

function flipStockCamera() {
    MobileState.stock.cameraFacing = (MobileState.stock.cameraFacing === "environment") ? "user" : "environment";
    stopStockCameraScanner();
    startStockCameraScanner();
}

function startStockScanLoop() {
    const video = document.getElementById("stock-scanner-video");
    const canvas = document.getElementById("stock-scanner-canvas");
    if (!video) return;

    let isDetecting = false;
    let lastDetectTick = 0;

    async function tick(timestamp) {
        if (!MobileState.stock.isScanning) return;

        // SAFE LINK: If previous scan is still processing network round-trip, skip frame detection
        if (MobileState.stock.isProcessingScan) {
            MobileState.stock.scanLoopId = requestAnimationFrame(tick);
            return;
        }

        // Throttle detection loop to every 100ms (10 scans/sec)
        // Eliminates CPU thermal throttling and frame drops on mobile devices
        if (timestamp - lastDetectTick >= 100 && video.readyState === video.HAVE_ENOUGH_DATA && !isDetecting) {
            lastDetectTick = timestamp;
            isDetecting = true;
            try {
                if (MobileState.stock.barcodeDetector) {
                    const barcodes = await MobileState.stock.barcodeDetector.detect(video);
                    if (barcodes && barcodes.length > 0) {
                        const raw = barcodes[0].rawValue;
                        if (raw && !MobileState.stock.isProcessingScan) {
                            await handleStockBarcodeDetected(raw);
                        }
                    }
                } else if (canvas) {
                    canvas.width = Math.min(640, video.videoWidth);
                    canvas.height = Math.min(480, video.videoHeight);
                    const ctx = canvas.getContext("2d");
                    ctx.drawImage(video, 0, 0, canvas.width, canvas.height);
                    if (window.jsQR) {
                        const imgData = ctx.getImageData(0, 0, canvas.width, canvas.height);
                        const code = window.jsQR(imgData.data, imgData.width, imgData.height);
                        if (code && code.data && !MobileState.stock.isProcessingScan) {
                            await handleStockBarcodeDetected(code.data);
                        }
                    }
                }
            } catch (err) {
                // Frame decode error; continue scanning next frame
            } finally {
                isDetecting = false;
            }
        }

        if (MobileState.stock.isScanning) {
            MobileState.stock.scanLoopId = requestAnimationFrame(tick);
        }
    }

    MobileState.stock.scanLoopId = requestAnimationFrame(tick);
}

function showScanDetectionBanner(text, isError = false) {
    const viewport = document.getElementById("stock-camera-viewport");
    const liveBadge = document.getElementById("stock-scan-live-badge");
    const detectedSpan = document.getElementById("stock-last-detected") || document.getElementById("stock-live-badge-plate");
    const statusSpan = document.getElementById("stock-live-badge-status");
    if (viewport) {
        viewport.classList.remove("detected-error", "detected");
        viewport.classList.add(isError ? "detected-error" : "detected");
        setTimeout(() => {
            viewport.classList.remove("detected-error", "detected");
        }, 450);
    }
    if (liveBadge) {
        if (detectedSpan) detectedSpan.textContent = text;
        if (statusSpan && isError) {
            statusSpan.textContent = "Check this";
        }
        liveBadge.classList.toggle("bad", !!isError);
        liveBadge.style.display = "block";
        if (window._liveBadgeTimer) clearTimeout(window._liveBadgeTimer);
        window._liveBadgeTimer = setTimeout(() => {
            if (liveBadge) liveBadge.style.display = "none";
        }, 2400);
    }
}

async function handleStockBarcodeDetected(rawCode) {
    if (!rawCode) return;
    const cleanPlate = extractPlateFromScannedCode(rawCode);
    if (!cleanPlate || cleanPlate.length < 3) return;

    // SAFE LINK: Lock scanner until this scan result is completely fetched, verified and displayed
    if (MobileState.stock.isProcessingScan) return;
    MobileState.stock.isProcessingScan = true;
    resetStockIdleTimer();

    const hintElem = document.getElementById("stock-scan-hint");
    if (hintElem) hintElem.textContent = "Checking the plate...";

    try {
        const now = Date.now();

        // 1. Per-Plate Debounce Cooldown: 1800ms
        const lastSeen = MobileState.stock.recentScansCooldown.get(cleanPlate) || 0;
        if (now - lastSeen < 1800) {
            return;
        }

        const isOutboundDispatch = (MobileState.stock.subMode === "DISPATCH");
        const isAlreadySynced = MobileState.stock.syncedSessionPlates.has(cleanPlate);
        const isBlocked = isOutboundDispatch && MobileState.stock.blockedPlates.includes(cleanPlate);

        // 2. Duplicate Detection:
        if (isAlreadySynced) {
            MobileState.stock.recentScansCooldown.set(cleanPlate, now);
            showScanDetectionBanner(`${cleanPlate} already scanned`, true);
            playScanBeep(false);
            if (navigator.vibrate) navigator.vibrate([140, 70, 140]);
            showMobileToast(`${cleanPlate} was already scanned and saved.`, true);
            return;
        }

        // Debounce blocked alert if scanned within 5 seconds
        if (isOutboundDispatch && isBlocked && (now - lastSeen < 5000)) {
            MobileState.stock.recentScansCooldown.set(cleanPlate, now);
            showScanDetectionBanner(`${cleanPlate} not on stock`, true);
            playScanBeep(false);
            if (navigator.vibrate) navigator.vibrate([140, 70, 140]);
            showMobileToast(`${cleanPlate} is not on stock. Set the box aside.`, true);
            return;
        }

        MobileState.stock.recentScansCooldown.set(cleanPlate, now);
        const category = MobileState.stock.category || "PSV";
        const suffix = MobileState.stock.shiftSuffix || "";

        // 3. Mode Handling:
        if (isOutboundDispatch) {
            // DISPATCH: Requires Stock Inspection Check first!
            updateMobileStockStatusBadge(cleanPlate, { badge: "Checking", desc: "Checking the stock...", code: "CHECKING" }, category, false);

            try {
                const inspectRes = await fetch(`/api/stock/inspect/?plate=${encodeURIComponent(cleanPlate)}&date_suffix=${encodeURIComponent(suffix)}&check_itms_live=true&sub_mode=${encodeURIComponent(MobileState.stock.subMode)}`);
                const inspectData = await inspectRes.json();
                noteServerDispatchSummary(inspectData);

                if (inspectData.success) {
                    if (inspectData.date_suffix) {
                        MobileState.stock.shiftSuffix = inspectData.date_suffix;
                    }
                    const isItemBlocked = Boolean(inspectData.is_blocked);

                    if (isItemBlocked) {
                        // NOT ON STOCK
                        playScanBeep(false);
                        if (navigator.vibrate) navigator.vibrate([200, 100, 200]);
                        if (!MobileState.stock.blockedPlates.includes(cleanPlate)) {
                            MobileState.stock.blockedPlates.push(cleanPlate);
                        }
                        updateMobileStockStatusBadge(cleanPlate, { badge: "Not on stock", desc: "Not in stock. Set the box aside.", code: "NOT_ON_STOCK" }, category, true);

                        MobileState.stock.scanHistory.unshift({
                            plate: cleanPlate,
                            category: category,
                            status: "NOT_ON_STOCK",
                            statusBadge: "Not on stock",
                            badgeClass: "badge-red",
                            timestamp: now,
                            desc: "Not in stock. Set the box aside."
                        });

                        saveStockQueueToStorage();
                        renderBlockedPlatesTray();
                        renderStockActivityFeed();
                        updateScannerStats();
                        showMobileToast(`${cleanPlate} is not on stock. Set the box aside.`, true);
                        return;
                    }

                    // Plate is in stock! Send direct dispatch to server
                    if (isBlocked && !isItemBlocked) {
                        MobileState.stock.blockedPlates = MobileState.stock.blockedPlates.filter(p => p !== cleanPlate);
                    }
                }
            } catch (err) {
                console.warn("Stock inspection network fallback:", err);
            }

            // Direct Outbound Dispatch API Call
            try {
                const dispatchRes = await fetch("/api/stock/dispatch/", {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({
                        plates: [cleanPlate],
                        plate_category: category,
                        date_suffix: suffix,
                        operator_name: MobileState.deviceName,
                        auto_create_kits: true,
                        check_itms_live: true
                    })
                });
                const dispatchData = await dispatchRes.json();
                noteServerDispatchSummary(dispatchData);

                if (dispatchData.success) {
                    playScanBeep(true);
                    if (navigator.vibrate) navigator.vibrate(60);

                    MobileState.stock.syncedSessionPlates.add(cleanPlate);
                    MobileState.stock.blockedPlates = MobileState.stock.blockedPlates.filter(p => p !== cleanPlate);

                    updateMobileStockStatusBadge(cleanPlate, { badge: "Taken to the line", desc: "Taken to the line", code: "DISPATCHED" }, category, false);

                    MobileState.stock.scanHistory.unshift({
                        plate: cleanPlate,
                        category: category,
                        status: "DISPATCHED",
                        statusBadge: "Taken to the line",
                        badgeClass: "badge-green",
                        timestamp: now,
                        desc: "Taken to the line"
                    });

                    saveStockQueueToStorage();
                    renderBlockedPlatesTray();
                    renderStockActivityFeed();
                    updateScannerStats();
                    showMobileToast(`${cleanPlate} taken to the line`);
                } else {
                    // Server rejection
                    const blocked = dispatchData.rejected_not_on_stock || dispatchData.blocked_plates || [];
                    if (blocked.length > 0) {
                        blocked.forEach(p => {
                            if (!MobileState.stock.blockedPlates.includes(p)) {
                                MobileState.stock.blockedPlates.push(p);
                            }
                        });
                        playScanBeep(false);
                        if (navigator.vibrate) navigator.vibrate([200, 100, 200]);
                        updateMobileStockStatusBadge(cleanPlate, { badge: "Not on stock", desc: "Refused: not on stock", code: "NOT_ON_STOCK" }, category, true);

                        MobileState.stock.scanHistory.unshift({
                            plate: cleanPlate,
                            category: category,
                            status: "NOT_ON_STOCK",
                            statusBadge: "Not on stock",
                            badgeClass: "badge-red",
                            timestamp: now,
                            desc: "Refused: not on stock"
                        });

                        saveStockQueueToStorage();
                        renderBlockedPlatesTray();
                        renderStockActivityFeed();
                        updateScannerStats();
                        showMobileToast(`${cleanPlate} is not on stock. Set the box aside.`, true);
                    } else {
                        playScanBeep(false);
                        showMobileToast(dispatchData.error || "Dispatch failed", true);
                    }
                }
            } catch (err) {
                playScanBeep(false);
                showMobileToast(`No connection: ${err.message}`, true);
            }

        } else {
            // NON-DISPATCH (DELIVERY, RETURN, AUDIT): No stock check required!
            let endpoint = "/api/stock/delivery/";
            let payload = {
                plates: [cleanPlate],
                delivery_number: `DEL-MOB-${Date.now().toString(36).toUpperCase()}`,
                plate_category: category,
                date_suffix: suffix,
                operator_name: MobileState.deviceName,
                auto_create_kits: true
            };

            if (MobileState.stock.subMode === "RETURN") {
                endpoint = "/api/stock/return/";
                payload = {
                    plates: [cleanPlate],
                    reason: "LINE_ROLLOVER",
                    date_suffix: suffix,
                    operator_name: MobileState.deviceName,
                    notes: "Mobile Companion uninstalled plates return"
                };
            } else if (MobileState.stock.subMode === "AUDIT") {
                endpoint = "/api/stock/audit/";
                payload = {
                    plates: [cleanPlate],
                    date_suffix: suffix,
                    operator_name: MobileState.deviceName,
                    notes: "Mobile safe room physical audit"
                };
            }

            try {
                const resp = await fetch(endpoint, {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify(payload)
                });
                const data = await resp.json();

                if (data.success) {
                    playScanBeep(true);
                    if (navigator.vibrate) navigator.vibrate(60);

                    MobileState.stock.syncedSessionPlates.add(cleanPlate);

                    const statusLabel = MobileState.stock.subMode === "DELIVERY" ? "Received" : MobileState.stock.subMode === "RETURN" ? "Returned" : "Counted";
                    updateMobileStockStatusBadge(cleanPlate, { badge: statusLabel, desc: `${statusLabel} and saved` }, category, false);

                    MobileState.stock.scanHistory.unshift({
                        plate: cleanPlate,
                        category: category,
                        status: MobileState.stock.subMode,
                        statusBadge: statusLabel,
                        badgeClass: "badge-green",
                        timestamp: now,
                        desc: `${statusLabel} and saved`
                    });

                    saveStockQueueToStorage();
                    renderStockActivityFeed();
                    updateScannerStats();
                    showMobileToast(`${cleanPlate}: ${statusLabel.toLowerCase()}`);
                } else {
                    playScanBeep(false);
                    showMobileToast(data.error || "Operation failed", true);
                }
            } catch (err) {
                playScanBeep(false);
                showMobileToast(`No connection: ${err.message}`, true);
            }
        }
    } finally {
        // Safe link unlock: release lock after 600ms so UI results are fully visible before next scan
        setTimeout(() => {
            MobileState.stock.isProcessingScan = false;
            const hintElem = document.getElementById("stock-scan-hint");
            if (hintElem && MobileState.stock.isScanning) {
                hintElem.textContent = "Point at the plate QR code or barcode";
            }
        }, 600);
    }
}

function submitSingleStockPlate() {
    const input = document.getElementById("input-stock-barcode");
    if (!input) return;
    const raw = input.value.trim().toUpperCase();
    if (!raw) return;

    handleStockBarcodeDetected(raw);
    input.value = "";
    input.focus();
}

function noteServerDispatchSummary(data) {
    const total = data && data.dispatch_summary ? Number(data.dispatch_summary.total) : NaN;
    if (Number.isFinite(total)) MobileState.stock.serverDispatchTotal = total;
}

function updateScannerStats() {
    const scannedElem = document.getElementById("stat-scanned-count");
    const dispatchedElem = document.getElementById("stat-dispatched-count");
    const blockedElem = document.getElementById("stat-blocked-count");
    const labelElem = document.getElementById("stat-processed-label");

    const sessionDispatched = MobileState.stock.syncedSessionPlates ? MobileState.stock.syncedSessionPlates.size : 0;
    const blockedCount = MobileState.stock.blockedPlates ? MobileState.stock.blockedPlates.length : 0;
    const scannedCount = sessionDispatched + blockedCount;
    // To the line: the server's confirmed total for the day (every phone), once a scan has reported it.
    const serverTotal = MobileState.stock.serverDispatchTotal;
    const useServer = MobileState.stock.subMode === "DISPATCH" && Number.isFinite(serverTotal);
    const dispatchedCount = useServer ? serverTotal : sessionDispatched;

    if (scannedElem) scannedElem.textContent = scannedCount;
    if (dispatchedElem) {
        dispatchedElem.textContent = dispatchedCount;
        dispatchedElem.title = useServer ? "Confirmed by the server for this day, all phones" : "Taken to the line on this phone";
    }
    if (blockedElem) blockedElem.textContent = blockedCount;
    const blockedCard = document.getElementById("stat-blocked-card");
    if (blockedCard) blockedCard.classList.toggle("has-blocked", blockedCount > 0);

    if (labelElem) {
        const map = {
            "DISPATCH": "To the line",
            "DELIVERY": "Received",
            "RETURN": "Returned",
            "AUDIT": "Counted",
        };
        labelElem.textContent = map[MobileState.stock.subMode] || "Processed";
    }
}

function renderStockActivityFeed() {
    const listElem = document.getElementById("stock-activity-list");
    const countElem = document.getElementById("stock-activity-count");
    if (!listElem) return;

    const history = MobileState.stock.scanHistory || [];
    if (countElem) countElem.textContent = history.length;

    if (history.length === 0) {
        listElem.innerHTML = `<div class="activity-empty">No plates scanned yet. Start the camera or type a plate.</div>`;
        return;
    }

    listElem.innerHTML = history.slice(0, 30).map((item) => {
        const isBlocked = item.status === "NOT_ON_STOCK";
        const timeStr = item.timestamp ? new Date(item.timestamp).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : "";
        const plateCls = item.category === "PMO" ? "plate pmo" : "plate";
        return `
            <div class="activity-row${isBlocked ? " bad" : ""}">
                <span class="${plateCls}${isBlocked ? " bad" : ""}">${escapeHtml(item.plate)}</span>
                <span class="activity-status">${escapeHtml(stripEmoji(item.statusBadge))}</span>
                <span class="activity-time tnum">${timeStr}</span>
            </div>
        `;
    }).join("");
}

function clearStockActivityHistory() {
    if ((MobileState.stock.scanHistory || []).length === 0 && (MobileState.stock.syncedSessionPlates || []).size === 0) return;
    if (confirm("Clear the recent scans list and the counts on this phone?")) {
        MobileState.stock.scanHistory = [];
        MobileState.stock.syncedSessionPlates.clear();
        saveStockQueueToStorage();
        renderStockActivityFeed();
        updateScannerStats();
        showMobileToast("Recent scans cleared.");
    }
}

function dismissBlockedPlate(plate) {
    MobileState.stock.blockedPlates = MobileState.stock.blockedPlates.filter(p => p !== plate);
    saveStockQueueToStorage();
    renderBlockedPlatesTray();
    updateScannerStats();
}

function toggleBlockedDrawer() {
    const tray = document.getElementById("stock-blocked-tray");
    if (!tray) return;
    if (MobileState.stock.blockedPlates && MobileState.stock.blockedPlates.length > 0) {
        tray.style.display = "block";
        tray.scrollIntoView({ behavior: "smooth", block: "nearest" });
    } else {
        showMobileToast("Nothing is waiting: every scanned plate is on stock.");
    }
}

function saveStockQueueToStorage() {
    try {
        localStorage.setItem("itms_mobile_blocked_plates", JSON.stringify(MobileState.stock.blockedPlates));
        localStorage.setItem("itms_mobile_scan_history", JSON.stringify((MobileState.stock.scanHistory || []).slice(0, 50)));
        localStorage.setItem("itms_mobile_synced_plates", JSON.stringify(Array.from(MobileState.stock.syncedSessionPlates)));
        if (MobileState.stock.shiftSuffix) {
            localStorage.setItem("itms_mobile_blocked_shift", MobileState.stock.shiftSuffix);
        }
    } catch (e) {
        console.warn("Could not save stock state to localStorage:", e);
    }
}

function loadStockQueueFromStorage() {
    try {
        const savedHistory = localStorage.getItem("itms_mobile_scan_history");
        if (savedHistory) {
            const parsed = JSON.parse(savedHistory);
            if (Array.isArray(parsed)) {
                MobileState.stock.scanHistory = parsed;
            }
        }
        const savedSynced = localStorage.getItem("itms_mobile_synced_plates");
        if (savedSynced) {
            const parsed = JSON.parse(savedSynced);
            if (Array.isArray(parsed)) {
                MobileState.stock.syncedSessionPlates = new Set(parsed);
            }
        }
        const savedShift = localStorage.getItem("itms_mobile_blocked_shift") || "";
        const currentShift = MobileState.stock.shiftSuffix || "";
        const savedBlocked = localStorage.getItem("itms_mobile_blocked_plates");
        if (savedBlocked && (!savedShift || !currentShift || savedShift === currentShift)) {
            const parsedBlocked = JSON.parse(savedBlocked);
            if (Array.isArray(parsedBlocked)) {
                MobileState.stock.blockedPlates = parsedBlocked;
            }
        }
    } catch (e) {
        console.warn("Could not load stock state from localStorage:", e);
    }
    renderBlockedPlatesTray();
    renderStockActivityFeed();
    updateScannerStats();
    void syncBlockedPlatesWithServer();
}

async function syncBlockedPlatesWithServer(recheckLive = false) {
    const suffix = MobileState.stock.shiftSuffix || "";
    try {
        const url = `/api/stock/blocked-plates/?date_suffix=${encodeURIComponent(suffix)}${recheckLive ? "&recheck=1" : ""}`;
        const resp = await fetch(url);
        if (!resp.ok) return;
        const data = await resp.json();
        if (data && data.success && Array.isArray(data.blocked_plates)) {
            if (data.date_suffix) {
                MobileState.stock.shiftSuffix = data.date_suffix;
            }
            const resolved = Array.isArray(data.resolved_plates) ? data.resolved_plates : [];
            if (resolved.length > 0) {
                resolved.forEach(p => MobileState.stock.recentScansCooldown.delete(p));
                const banner = document.getElementById("mobile-resolved-banner");
                if (banner) {
                    banner.style.display = "block";
                    banner.textContent = `Now on stock: ${resolved.join(", ")}`;
                }
                showMobileToast(`${resolved.length} now on stock: ${resolved.join(", ")}`);
            }
            MobileState.stock.blockedPlates = data.blocked_plates.filter(Boolean);
            saveStockQueueToStorage();
            renderBlockedPlatesTray();
            updateScannerStats();
        }
    } catch (err) {
        console.debug("Blocked plates sync notice:", err);
    }
}

async function recheckMobileBlockedPlates() {
    const btn = document.getElementById("btn-mobile-recheck-blocked");
    if (btn) {
        btn.disabled = true;
        btn.textContent = "Checking...";
    }
    try {
        await syncBlockedPlatesWithServer(true);
    } finally {
        if (btn) {
            btn.disabled = false;
            btn.textContent = "Check again";
        }
    }
}

function renderBlockedPlatesTray() {
    const tray = document.getElementById("stock-blocked-tray");
    const countLbl = document.getElementById("lbl-mobile-blocked-count");
    const listElem = document.getElementById("mobile-blocked-list");
    if (!tray || !countLbl || !listElem) return;

    const blocked = MobileState.stock.blockedPlates;
    countLbl.textContent = blocked.length;
    updateScannerStats();

    if (blocked.length === 0) {
        tray.style.display = "none";
        return;
    }

    tray.style.display = "block";
    listElem.replaceChildren();
    blocked.forEach((p) => {
        const item = document.createElement("div");
        item.className = "blocked-chip";

        const span = document.createElement("span");
        span.className = "plate bad";
        span.textContent = p;

        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "blocked-chip-x";
        btn.title = `Remove ${p} from this list`;
        btn.setAttribute("aria-label", `Remove ${p} from this list`);
        btn.innerHTML = icon("no");
        btn.addEventListener("click", () => dismissBlockedPlate(p));

        item.appendChild(span);
        item.appendChild(btn);
        listElem.appendChild(item);
    });
}

// Backward compatibility stubs for legacy calls
function syncStockScansToServer() {}
function addPlateToStockQueue(plate) {}
function removeStockPlate(idx) {}
function clearStockQueue() {}
function renderStockQueueList() {}

function shareBlockedPlatesWhatsApp() {
    const blocked = MobileState.stock.blockedPlates;
    if (blocked.length === 0) {
        showMobileToast("No plates are waiting.", true);
        return;
    }
    const lines = [
        "*Stock transfer request*",
        `Facility: ${(document.querySelector('meta[name="active-bond"]') || {}).content || "this bond"}`,
        `Shift: ${new Date().toLocaleDateString()}`,
        `Plates not on stock: ${blocked.length}`,
        "",
        "*Plates not on stock (boxes set aside):*",
        ...blocked.map((p, i) => `${i + 1}. ${p}`),
        "",
        "*All plates:*",
        blocked.join(" "),
        "",
        "_Please move these kits into warehouse stock in ITMS._"
    ];
    const text = lines.join("\n");
    const url = `https://api.whatsapp.com/send?text=${encodeURIComponent(text)}`;
    window.open(url, "_blank");
}

// ============================================================================
// MODE 1: On-Conveyor Actions (1-by-1 Bike Guided Pair Capture)
// ============================================================================
function triggerNativeCapture(orientation) {
    const inputId = orientation === "FRONT" ? "input-native-front" : "input-native-rear";
    const inputElem = document.getElementById(inputId);
    if (inputElem) {
        inputElem.value = "";
        inputElem.click();
    }
}

/**
 * Decodes an image file with EXIF orientation applied ("from-image") so
 * width and height reflect the true upright display dimensions.
 */
async function decodeUprightImageSource(file) {
    if (!file || !file.type || !file.type.startsWith("image/")) {
        return null;
    }

    if (typeof createImageBitmap === "function") {
        try {
            const bitmap = await createImageBitmap(file, { imageOrientation: "from-image" });
            if (bitmap && bitmap.width > 0 && bitmap.height > 0) {
                return {
                    source: bitmap,
                    width: bitmap.width,
                    height: bitmap.height,
                    cleanup: () => {
                        try { bitmap.close(); } catch (_) {}
                    },
                };
            }
            if (bitmap) {
                try { bitmap.close(); } catch (_) {}
            }
        } catch (err) {
            console.debug("createImageBitmap(from-image) fallback to Image+FileReader:", err);
        }
    }

    return new Promise((resolve) => {
        const img = new Image();
        const reader = new FileReader();
        reader.onload = (e) => {
            img.onload = () => {
                const w = img.naturalWidth || img.width;
                const h = img.naturalHeight || img.height;
                if (w > 0 && h > 0) {
                    resolve({
                        source: img,
                        width: w,
                        height: h,
                        cleanup: () => {},
                    });
                } else {
                    resolve(null);
                }
            };
            img.onerror = () => resolve(null);
            img.src = e.target.result;
        };
        reader.onerror = () => resolve(null);
        reader.readAsDataURL(file);
    });
}

async function getUprightImageDimensions(file) {
    const decoded = await decodeUprightImageSource(file);
    if (!decoded) return null;
    try {
        return { width: decoded.width, height: decoded.height };
    } finally {
        decoded.cleanup();
    }
}

/**
 * Compresses and downsamples high-resolution mobile camera photos before upload.
 * Reduces 12MP-48MP images (10MB-20MB) to crisp Full HD ~1920px (~350KB-500KB)
 * preserving 100% OCR sharpness while preventing server OOM-kills and eliminating cellular network lag.
 * When options.normalizeOrientation is true, bakes EXIF orientation onto canvas even for small JPEGs.
 */
async function compressImageForUpload(file, maxDimension = 1920, quality = 0.85, options = {}) {
    if (!file || !file.type || !file.type.startsWith("image/")) {
        return file;
    }
    const normalizeOrientation = Boolean(options && options.normalizeOrientation);
    if (!normalizeOrientation && file.size < 450 * 1024) {
        return file;
    }

    const decoded = await decodeUprightImageSource(file);
    if (!decoded) {
        return file;
    }

    let w = decoded.width;
    let h = decoded.height;
    if (w > maxDimension || h > maxDimension) {
        if (w > h) {
            h = Math.round((h * maxDimension) / w);
            w = maxDimension;
        } else {
            w = Math.round((w * maxDimension) / h);
            h = maxDimension;
        }
    }

    const canvas = document.createElement("canvas");
    canvas.width = w;
    canvas.height = h;
    const ctx = canvas.getContext("2d");
    if (!ctx) {
        decoded.cleanup();
        return file;
    }

    try {
        ctx.drawImage(decoded.source, 0, 0, w, h);
    } finally {
        decoded.cleanup();
    }

    const targetName = `${(file.name || "photo").replace(/\.[^.]+$/, "")}.jpg`;
    return new Promise((resolve) => {
        canvas.toBlob(
            (blob) => {
                if (blob && (normalizeOrientation || blob.size < file.size)) {
                    const compressed = new File([blob], targetName, {
                        type: "image/jpeg",
                        lastModified: file.lastModified || Date.now(),
                    });
                    resolve(compressed);
                } else {
                    resolve(file);
                }
            },
            "image/jpeg",
            quality
        );
    });
}

async function handleNativeFileCaptured(inputElem, orientation) {
    if (!inputElem.files || inputElem.files.length === 0) return;

    const rawFile = inputElem.files[0];
    const file = await compressImageForUpload(rawFile);
    const previewUrl = URL.createObjectURL(file);
    const nowIso = new Date().toISOString();

    const isFront = (orientation === "FRONT");
    const previewImg = document.getElementById(isFront ? "img-preview-front" : "img-preview-rear");
    const placeholder = document.getElementById(isFront ? "placeholder-front" : "placeholder-rear");
    const statusTag = document.getElementById(isFront ? "status-tag-front" : "status-tag-rear");
    const card = document.getElementById(isFront ? "card-front" : "card-rear");
    const btnView = document.getElementById(isFront ? "btn-view-front" : "btn-view-rear");

    if (previewImg && placeholder) {
        previewImg.src = previewUrl;
        previewImg.style.display = "block";
        placeholder.style.display = "none";
    }

    if (btnView) {
        btnView.style.display = "inline-block";
    }

    if (statusTag) {
        statusTag.textContent = "Taken";
    }

    if (card) {
        card.classList.add("completed");
    }

    if (isFront) {
        MobileState.conveyor.frontBlob = file;
        MobileState.conveyor.frontUrl = previewUrl;
    } else {
        MobileState.conveyor.rearBlob = file;
        MobileState.conveyor.rearUrl = previewUrl;
    }

    // Save item to IndexedDB immediately before upload
    const outboxItem = {
        id: `conveyor_${MobileState.conveyor.bikeId}_${orientation}`,
        bike_client_id: MobileState.conveyor.bikeId,
        mode: "conveyor",
        orientation: orientation,
        sequence_number: MobileState.conveyor.sequence,
        blob: file,
        filename: `${orientation.toLowerCase()}_bike_${MobileState.conveyor.sequence}.jpg`,
        captured_at: nowIso,
        status: "pending"
    };

    await savePhotoToOutbox(outboxItem);
    await refreshOutboxCount();

    // Fast client-side sharpness pre-check (<35ms on mobile)
    estimateImageSharpness(file).then(sharpness => {
        if (sharpness < 35) {
            showQualityWarning({
                is_blurry: true,
                sharpness_score: sharpness,
                has_issues: true,
            }, orientation);
        }
    });

    // Haptic feedback
    if (navigator.vibrate) navigator.vibrate(100);

    // Update Conveyor Stepper Logic
    updateConveyorStepper();

    // Trigger sync
    drainOutboxQueue();
}

// Fast Client-side Laplacian Sharpness Estimator
function estimateImageSharpness(file) {
    return new Promise((resolve) => {
        const img = new Image();
        const url = URL.createObjectURL(file);
        img.onload = () => {
            try {
                const canvas = document.createElement("canvas");
                const w = 240;
                const h = Math.max(120, Math.round(img.height * (w / img.width)));
                canvas.width = w;
                canvas.height = h;
                const ctx = canvas.getContext("2d");
                ctx.drawImage(img, 0, 0, w, h);
                const imgData = ctx.getImageData(0, 0, w, h);
                const d = imgData.data;

                // Grayscale conversion
                const gray = new Float32Array(w * h);
                for (let i = 0; i < d.length; i += 4) {
                    gray[i / 4] = 0.299 * d[i] + 0.587 * d[i + 1] + 0.114 * d[i + 2];
                }

                // 2D discrete Laplacian kernel variance
                let sum = 0, sumSq = 0, count = 0;
                for (let y = 1; y < h - 1; y++) {
                    for (let x = 1; x < w - 1; x++) {
                        const idx = y * w + x;
                        const lap = gray[idx - w] + gray[idx + w] + gray[idx - 1] + gray[idx + 1] - 4 * gray[idx];
                        sum += lap;
                        sumSq += lap * lap;
                        count++;
                    }
                }
                const mean = sum / count;
                const variance = (sumSq / count) - (mean * mean);
                URL.revokeObjectURL(url);
                resolve(Math.round(variance));
            } catch (e) {
                URL.revokeObjectURL(url);
                resolve(100);
            }
        };
        img.onerror = () => {
            URL.revokeObjectURL(url);
            resolve(100);
        };
        img.src = url;
    });
}

// Quality & Defocus Correction Alert Handlers
function showQualityWarning(report, orientation) {
    MobileState.activeQualityReport = report;
    MobileState.qualityOrientation = orientation;

    const card = document.getElementById("quality-correction-card");
    if (!card) return;

    const title = document.getElementById("quality-warn-title");
    const score = document.getElementById("quality-warn-score");
    const desc = document.getElementById("quality-warn-desc");

    if (report.is_blurry) {
        if (title) title.textContent = "Photo is blurry";
        if (score) score.textContent = `Sharpness ${report.sharpness_score} of 100`;
        if (desc) desc.textContent = "The camera moved or the plate was out of focus. The plate letters must be clear for ITMS.";
    } else if (report.is_underexposed) {
        if (title) title.textContent = "Photo is too dark";
        if (score) score.textContent = "Not enough light";
        if (desc) desc.textContent = "There is not enough light on the plate. Turn on the flash or use the workshop lights.";
    } else if (report.is_overexposed) {
        if (title) title.textContent = "Glare on the plate";
        if (score) score.textContent = "Too much light";
        if (desc) desc.textContent = "Light reflects off the plate so it cannot be read. Hold the phone at a slightly different angle.";
    }

    card.style.display = "flex";

    // Highlight preview card with warning border
    const cardElem = document.getElementById(orientation === "FRONT" ? "card-front" : "card-rear");
    if (cardElem) cardElem.classList.add("has-quality-warning");

    if (navigator.vibrate) navigator.vibrate([150, 80, 150]);
}

function dismissQualityWarning() {
    const card = document.getElementById("quality-correction-card");
    if (card) card.style.display = "none";
    ["card-front", "card-rear"].forEach(id => {
        const c = document.getElementById(id);
        if (c) c.classList.remove("has-quality-warning");
    });
}

function handleQualityRetake() {
    dismissQualityWarning();
    const orientation = MobileState.qualityOrientation || (MobileState.conveyor.rearBlob ? "REAR" : "FRONT");
    triggerNativeCapture(orientation);
}

// Photo Inspector Lightbox Modal Handlers
function inspectConveyorPhoto(e, orientation) {
    if (e) e.stopPropagation();
    const isFront = (orientation === "FRONT");
    const url = isFront ? MobileState.conveyor.frontUrl : MobileState.conveyor.rearUrl;
    if (!url) return;

    openPhotoInspector(orientation, url, `Bike ${MobileState.conveyor.sequence}, ${orientation === "FRONT" ? "front" : "rear"}`);
}

function handlePreviewCardClick(orientation) {
    const isFront = (orientation === "FRONT");
    const blob = isFront ? MobileState.conveyor.frontBlob : MobileState.conveyor.rearBlob;
    if (blob) {
        inspectConveyorPhoto(null, orientation);
    } else {
        triggerNativeCapture(orientation);
    }
}

async function openPhotoInspector(orientation, url, customTitle, context = null) {
    MobileState.inspectedOrientation = orientation;
    MobileState.inspectedContext = context;
    const modal = document.getElementById("photo-lightbox-modal");
    const img = document.getElementById("lightbox-img");
    const title = document.getElementById("lightbox-title");
    const counter = document.getElementById("lightbox-counter");
    const sharpText = document.getElementById("lightbox-sharpness-text");
    const expText = document.getElementById("lightbox-exposure-text");
    const sharpPill = document.getElementById("lightbox-sharpness-pill");
    const expPill = document.getElementById("lightbox-exposure-pill");
    const prevBtn = document.getElementById("lightbox-nav-prev");
    const nextBtn = document.getElementById("lightbox-nav-next");

    // Revoke previous on-demand inspection object URL if exists
    if (MobileState.activeInspectorBlobUrl) {
        URL.revokeObjectURL(MobileState.activeInspectorBlobUrl);
        MobileState.activeInspectorBlobUrl = null;
    }

    let activeSrc = url || "";
    const itemId = (context && context.id) || (typeof orientation === "object" && orientation ? orientation.id : null);
    let fallbackServerUrl = (context && context.serverUrl) || "";
    if (!fallbackServerUrl && itemId && Array.isArray(MobileState.uturn.recentTiles)) {
        const matchedTile = MobileState.uturn.recentTiles.find(t => t.id === itemId);
        if (matchedTile && matchedTile.serverUrl) {
            fallbackServerUrl = matchedTile.serverUrl;
        }
    }

    if (itemId) {
        try {
            const outboxItem = await getOutboxItem(itemId);
            if (outboxItem && outboxItem.blob) {
                activeSrc = URL.createObjectURL(outboxItem.blob);
                MobileState.activeInspectorBlobUrl = activeSrc;
            } else if (!activeSrc && ((outboxItem && outboxItem.server_url) || fallbackServerUrl)) {
                activeSrc = (outboxItem && outboxItem.server_url) || fallbackServerUrl;
            }
        } catch (e) {
            console.warn("Could not load photo on-demand from IndexedDB:", e);
            if (!activeSrc && fallbackServerUrl) activeSrc = fallbackServerUrl;
        }
    } else if (!activeSrc && fallbackServerUrl) {
        activeSrc = fallbackServerUrl;
    }

    if (img) img.src = activeSrc;
    if (title) {
        const titleSpan = title.querySelector("span") || title;
        titleSpan.textContent = customTitle || `${orientation === "FRONT" ? "Front" : "Rear"} photo`;
    }

    // Build sequential navigation list
    let list = [];
    let currentIdx = -1;

    if (context && context.mode === "uturn") {
        list = MobileState.uturn.recentTiles || [];
        if (context.id) {
            currentIdx = list.findIndex(t => t.id === context.id);
        }
        if (currentIdx === -1 && context.seqNum) {
            currentIdx = list.findIndex(t => t.orientation === orientation && t.seqNum === context.seqNum);
        }
    } else if (MobileState.mode === "conveyor") {
        if (MobileState.conveyor.frontUrl || MobileState.conveyor.frontBlob) {
            list.push({
                mode: "conveyor",
                orientation: "FRONT",
                url: MobileState.conveyor.frontUrl,
                blob: MobileState.conveyor.frontBlob,
                title: `Bike ${MobileState.conveyor.sequence}, front`
            });
        }
        if (MobileState.conveyor.rearUrl || MobileState.conveyor.rearBlob) {
            list.push({
                mode: "conveyor",
                orientation: "REAR",
                url: MobileState.conveyor.rearUrl,
                blob: MobileState.conveyor.rearBlob,
                title: `Bike ${MobileState.conveyor.sequence}, rear`
            });
        }
        currentIdx = list.findIndex(item => item.orientation === orientation);
    }

    MobileState.inspectedList = list;
    MobileState.inspectedIndex = currentIdx;

    if (counter) {
        if (list.length > 0 && currentIdx !== -1) {
            counter.textContent = `${currentIdx + 1} of ${list.length}`;
        } else {
            counter.textContent = "";
        }
    }

    if (prevBtn) {
        prevBtn.style.display = (list.length > 1) ? "flex" : "none";
        prevBtn.disabled = (currentIdx <= 0);
    }
    if (nextBtn) {
        nextBtn.style.display = (list.length > 1) ? "flex" : "none";
        nextBtn.disabled = (currentIdx >= list.length - 1);
    }

    const report = MobileState.activeQualityReport;
    if (report) {
        if (sharpText) sharpText.textContent = `Sharpness ${report.sharpness_score}${report.is_blurry ? ", blurry" : ", clear"}`;
        if (expText) expText.textContent = report.is_underexposed ? "Too dark" : report.is_overexposed ? "Glare" : "Light is fine";
        if (sharpPill) sharpPill.className = `metric-pill ${report.is_blurry ? 'critical' : 'good'}`;
        if (expPill) expPill.className = `metric-pill ${report.is_underexposed || report.is_overexposed ? 'warning' : 'good'}`;
    } else {
        if (sharpText) sharpText.textContent = "Sharp";
        if (expText) expText.textContent = "Light is fine";
        if (sharpPill) sharpPill.className = "metric-pill good";
        if (expPill) expPill.className = "metric-pill good";
    }

    const btnRetake = document.getElementById("lightbox-btn-retake");
    if (btnRetake) {
        if (context && context.mode === "uturn" && context.seqNum) {
            btnRetake.textContent = `Take ${context.orientation === "FRONT" ? "front" : "rear"} ${context.seqNum} again`;
        } else {
            btnRetake.textContent = "Take it again";
        }
    }

    if (modal) modal.style.display = "flex";
}

async function navigatePhotoInspector(direction) {
    const list = MobileState.inspectedList || [];
    if (list.length <= 1) return;
    const currentIdx = (MobileState.inspectedIndex !== undefined && MobileState.inspectedIndex >= 0) ? MobileState.inspectedIndex : 0;
    const newIdx = currentIdx + direction;
    if (newIdx < 0 || newIdx >= list.length) return;

    const item = list[newIdx];
    if (!item) return;

    if (MobileState.activeInspectorBlobUrl) {
        URL.revokeObjectURL(MobileState.activeInspectorBlobUrl);
        MobileState.activeInspectorBlobUrl = null;
    }

    if (item.mode === "conveyor") {
        let url = item.url;
        if (!url && item.blob) {
            url = URL.createObjectURL(item.blob);
            if (item.orientation === "FRONT") MobileState.conveyor.frontUrl = url;
            else MobileState.conveyor.rearUrl = url;
        }
        await openPhotoInspector(item.orientation, url, item.title, { mode: "conveyor", orientation: item.orientation });
    } else {
        let itemUrl = item.url || null;
        const title = item.title || walkPhotoTitle(item.orientation, item.seqNum);
        const targetTile = item.tileElement || document.querySelector(`.mini-tile[data-orientation="${item.orientation}"][data-seq-num="${item.seqNum}"]`);
        const ctx = {
            mode: "uturn",
            orientation: item.orientation,
            seqNum: item.seqNum,
            id: item.id,
            tileElement: targetTile
        };
        await openPhotoInspector(item.orientation, itemUrl, title, ctx);
    }
}

function closePhotoInspector() {
    const modal = document.getElementById("photo-lightbox-modal");
    if (modal) modal.style.display = "none";
    const img = document.getElementById("lightbox-img");
    if (img) img.src = "";
    if (MobileState.activeInspectorBlobUrl) {
        URL.revokeObjectURL(MobileState.activeInspectorBlobUrl);
        MobileState.activeInspectorBlobUrl = null;
    }
}

function handleLightboxRetake() {
    const ctx = MobileState.inspectedContext;
    closePhotoInspector();
    if (MobileState.mode === "conveyor") {
        const orientation = MobileState.inspectedOrientation || "FRONT";
        triggerNativeCapture(orientation);
    } else {
        if (ctx && ctx.mode === "uturn") {
            MobileState.uturn.replacingTile = { ...ctx };
            showMobileToast(`Taking ${ctx.orientation === "FRONT" ? "front" : "rear"} ${ctx.seqNum} again`);
        }
        triggerUturnCapture();
    }
}

function updateConveyorStepper() {
    const bikeLabel = document.getElementById("conveyor-bike-label");
    if (bikeLabel) {
        bikeLabel.textContent = `Bike ${MobileState.conveyor.sequence}`;
    }

    const hasFront = !!MobileState.conveyor.frontBlob;
    const hasRear = !!MobileState.conveyor.rearBlob;
    const capturedCount = (hasFront ? 1 : 0) + (hasRear ? 1 : 0);

    // Progress shows on the Front / Rear step marks (#pill-step-front, #pill-step-rear).

    // Step pills
    const pillFront = document.getElementById("pill-step-front");
    const checkFront = document.getElementById("check-step-front");
    const pillRear = document.getElementById("pill-step-rear");
    const checkRear = document.getElementById("check-step-rear");

    if (pillFront && checkFront) {
        if (hasFront) {
            pillFront.classList.remove("active");
            pillFront.classList.add("completed");
            checkFront.innerHTML = icon("yes");
        } else {
            pillFront.classList.add("active");
            pillFront.classList.remove("completed");
            checkFront.innerHTML = "";
        }
    }

    if (pillRear && checkRear) {
        if (hasRear) {
            pillRear.classList.remove("active");
            pillRear.classList.add("completed");
            checkRear.innerHTML = icon("yes");
        } else if (hasFront) {
            pillRear.classList.add("active");
            pillRear.classList.remove("completed");
            checkRear.innerHTML = "";
        } else {
            pillRear.classList.remove("active", "completed");
            checkRear.innerHTML = "";
        }
    }

    // Smart Shutter Hero Button
    const btnSmart = document.getElementById("btn-conveyor-smart");
    const smartIcon = document.getElementById("conveyor-smart-icon");
    const smartTitle = document.getElementById("conveyor-smart-title");

    if (btnSmart) {
        btnSmart.classList.remove("shutter-step-front", "shutter-step-rear", "shutter-step-complete");
        if (!hasFront) {
            btnSmart.classList.add("shutter-step-front");
            if (smartIcon) smartIcon.innerHTML = icon("camera");
            if (smartTitle) smartTitle.textContent = "Take front photo";
        } else if (!hasRear) {
            btnSmart.classList.add("shutter-step-rear");
            if (smartIcon) smartIcon.innerHTML = icon("camera");
            if (smartTitle) smartTitle.textContent = "Take rear photo";
        } else {
            btnSmart.classList.add("shutter-step-complete");
            if (smartIcon) smartIcon.innerHTML = icon("chevron-right");
            if (smartTitle) smartTitle.textContent = "Both done. Next bike";
        }
    }

    // Which photo box is next, and the "Bike N / Step x of 2" line
    const cardFront = document.getElementById("card-front");
    const cardRear = document.getElementById("card-rear");
    if (cardFront) cardFront.classList.toggle("is-next", !hasFront);
    if (cardRear) cardRear.classList.toggle("is-next", hasFront && !hasRear);

    // Advance to next bike button
    const btnNext = document.getElementById("btn-next-bike");
    if (btnNext) {
        const isPairComplete = (hasFront && hasRear);
        btnNext.disabled = !isPairComplete;
        if (isPairComplete) {
            btnNext.classList.add("ready");
        } else {
            btnNext.classList.remove("ready");
        }
    }
}

function handleConveyorSmartShutter() {
    const hasFront = !!MobileState.conveyor.frontBlob;
    const hasRear = !!MobileState.conveyor.rearBlob;

    if (!hasFront) {
        triggerNativeCapture("FRONT");
    } else if (!hasRear) {
        triggerNativeCapture("REAR");
    } else {
        advanceToNextBike();
    }
}

function advanceToNextBike() {
    const hasFront = !!MobileState.conveyor.frontBlob;
    const hasRear = !!MobileState.conveyor.rearBlob;

    if (!hasFront || !hasRear) {
        alert("Take both the front and the rear photo before moving to the next bike.");
        return;
    }

    const completedBikeId = MobileState.conveyor.bikeId;
    if (MobileState.conveyor.frontUrl && MobileState.conveyor.frontUrl.startsWith("blob:")) {
        URL.revokeObjectURL(MobileState.conveyor.frontUrl);
    }
    if (MobileState.conveyor.rearUrl && MobileState.conveyor.rearUrl.startsWith("blob:")) {
        URL.revokeObjectURL(MobileState.conveyor.rearUrl);
    }
    if (completedBikeId) {
        void clearOutboxItemsForSession({ bikeClientId: completedBikeId, syncedOnly: true });
    }

    // Advance sequence and re-initialize conveyor motorcycle state
    MobileState.conveyor.sequence += 1;
    MobileState.conveyor.bikeId = "BIKE-" + Date.now().toString(36).toUpperCase();
    MobileState.conveyor.frontBlob = null;
    MobileState.conveyor.frontUrl = null;
    MobileState.conveyor.rearBlob = null;
    MobileState.conveyor.rearUrl = null;
    MobileState.conveyor.isComplete = false;

    // Reset preview thumbnail cards
    ["front", "rear"].forEach(side => {
        const previewImg = document.getElementById(`img-preview-${side}`);
        const placeholder = document.getElementById(`placeholder-${side}`);
        const statusTag = document.getElementById(`status-tag-${side}`);
        const card = document.getElementById(`card-${side}`);
        const btnView = document.getElementById(`btn-view-${side}`);

        if (previewImg) { previewImg.src = ""; previewImg.style.display = "none"; }
        if (placeholder) { placeholder.style.display = "block"; }
        if (statusTag) { statusTag.textContent = "Not taken"; }
        if (card) { card.classList.remove("completed", "has-quality-warning"); }
        if (btnView) { btnView.style.display = "none"; }
    });

    dismissQualityWarning();
    updateConveyorStepper();

    if (navigator.vibrate) navigator.vibrate([60, 40, 60]);

    // Ensure outbox queue is draining in background
    drainOutboxQueue();
}


// ============================================================================
// MODE 2: Off-Conveyor (U-Turn Yard Walk) Actions & State Management
// ============================================================================

function walkPhotoTitle(orientation, seqNum) {
    return `Walk photo: ${orientation === "FRONT" ? "front" : "rear"} ${seqNum}`;
}

function handleUturnShutterClick() {
    // If starting a fresh walk batch and direction not selected, prompt user
    if (MobileState.uturn.totalPhotos === 0 && !MobileState.uturn.startLegChosen) {
        openStartLegModal();
        return;
    }
    // Direction already set / in progress: trigger camera immediately
    triggerUturnCapture();
}

function openStartLegModal() {
    const modal = document.getElementById("start-leg-modal");
    if (modal) modal.style.display = "flex";
}

function closeStartLegModal() {
    const modal = document.getElementById("start-leg-modal");
    if (modal) modal.style.display = "none";
}

function chooseStartLegAndCapture(orientation) {
    const clean = orientation.toUpperCase() === "FRONT" ? "FRONT" : "REAR";
    MobileState.uturn.startLeg = clean;
    MobileState.uturn.phase = clean;
    MobileState.uturn.startLegChosen = true;

    closeStartLegModal();
    applyUturnPhaseUI(MobileState.uturn.phase);
    updateUturnShutterCounter();
    saveUturnSessionState();

    showMobileToast(`Starting with the ${clean === "REAR" ? "rears" : "fronts"}`);
    triggerUturnCapture();
}

function setUturnStartLeg(orientation) {
    if (MobileState.uturn.totalPhotos > 0) {
        showMobileToast("The starting side cannot change once this walk has photos.", true);
        return;
    }
    const clean = orientation.toUpperCase() === "FRONT" ? "FRONT" : "REAR";
    MobileState.uturn.startLeg = clean;
    MobileState.uturn.phase = clean;
    MobileState.uturn.startLegChosen = true;

    applyUturnPhaseUI(MobileState.uturn.phase);
    updateUturnShutterCounter();
    saveUturnSessionState();
}

function applyUturnPhaseUI(phase) {
    const roadRear = document.getElementById("road-step-rear");
    const roadFront = document.getElementById("road-step-front");
    const guidanceBar = document.getElementById("uturn-guidance-bar");
    const guidanceIcon = document.getElementById("uturn-guidance-icon");
    const instruction = document.getElementById("uturn-instruction-text");
    const shutter = document.getElementById("btn-big-shutter");
    const shutterIcon = document.getElementById("shutter-icon");
    const shutterText = document.getElementById("shutter-main-text");
    const turnaroundCallout = document.getElementById("turnaround-callout");
    const returnMatchBanner = document.getElementById("return-match-banner");

    const startLeg = MobileState.uturn.startLeg || "REAR";
    const isOutbound = (phase === startLeg);
    const outboundCount = (startLeg === "REAR") ? MobileState.uturn.rearCount : MobileState.uturn.frontCount;

    // Road step numbers & orientation flow
    const rearStepNum = document.querySelector("#road-step-rear .step-num");
    const frontStepNum = document.querySelector("#road-step-front .step-num");
    if (startLeg === "FRONT") {
        if (frontStepNum) frontStepNum.textContent = "1";
        if (rearStepNum) rearStepNum.textContent = "2";
    } else {
        if (rearStepNum) rearStepNum.textContent = "1";
        if (frontStepNum) frontStepNum.textContent = "2";
    }

    if (startLeg === "REAR") {
        if (phase === "FRONT") {
            if (roadRear) { roadRear.classList.remove("active"); roadRear.classList.add("completed"); }
            if (roadFront) { roadFront.classList.add("active"); roadFront.classList.remove("completed"); }
        } else {
            if (roadRear) { roadRear.classList.add("active"); roadRear.classList.remove("completed"); }
            if (roadFront) { roadFront.classList.remove("active", "completed"); }
        }
    } else {
        if (phase === "REAR") {
            if (roadFront) { roadFront.classList.remove("active"); roadFront.classList.add("completed"); }
            if (roadRear) { roadRear.classList.add("active"); roadRear.classList.remove("completed"); }
        } else {
            if (roadFront) { roadFront.classList.add("active"); roadFront.classList.remove("completed"); }
            if (roadRear) { roadRear.classList.remove("active", "completed"); }
        }
    }

    if (MobileState.uturn.totalPhotos === 0 && !MobileState.uturn.startLegChosen) {
        if (guidanceBar) guidanceBar.className = "uturn-guidance-bar";
        if (guidanceIcon) guidanceIcon.innerHTML = icon("info");
        if (instruction) instruction.textContent = "Tap Take photo, then choose which side you start with.";
        if (turnaroundCallout) turnaroundCallout.style.display = "none";
        if (returnMatchBanner) returnMatchBanner.style.display = "none";
    } else if (!isOutbound) {
        if (guidanceBar) guidanceBar.className = "uturn-guidance-bar return-mode";
        if (guidanceIcon) guidanceIcon.innerHTML = icon("swap");
        const returnLegName = (phase === "REAR") ? "rears" : "fronts";
        if (instruction) instruction.innerHTML = `Walking back: take all the <strong>${returnLegName}</strong>, in the same order.`;

        if (turnaroundCallout) turnaroundCallout.style.display = "none";
        if (returnMatchBanner) returnMatchBanner.style.display = "flex";
        const returnLegBtn = document.querySelector(".btn-switch-back");
        if (returnLegBtn) {
            returnLegBtn.textContent = `Switch back to ${startLeg === "REAR" ? "rears" : "fronts"}`;
        }
    } else {
        if (guidanceBar) guidanceBar.className = "uturn-guidance-bar";
        if (guidanceIcon) guidanceIcon.innerHTML = icon("info");
        const outboundLegName = (phase === "REAR") ? "rears" : "fronts";
        if (instruction) instruction.innerHTML = `Walking out: take all the <strong>${outboundLegName}</strong>.`;

        if (returnMatchBanner) returnMatchBanner.style.display = "none";
        if (turnaroundCallout) {
            turnaroundCallout.style.display = (outboundCount > 0) ? "flex" : "none";
            const turnaroundLabel = document.getElementById("turnaround-btn-label");
            if (turnaroundLabel) {
                turnaroundLabel.textContent = `Turn around: start the ${phase === "REAR" ? "fronts" : "rears"}`;
            }
        }
    }

    if (shutter) {
        shutter.classList.remove("shutter-step-rear", "shutter-rear", "shutter-step-front", "shutter-front");
        if (MobileState.uturn.totalPhotos === 0 && !MobileState.uturn.startLegChosen) {
            shutter.classList.add("shutter-step-rear");
        } else if (phase === "FRONT") {
            shutter.classList.add("shutter-step-front");
        } else {
            shutter.classList.add("shutter-step-rear");
        }
    }
    if (shutterIcon) shutterIcon.innerHTML = icon("camera");
    if (shutterText) {
        if (MobileState.uturn.totalPhotos === 0 && !MobileState.uturn.startLegChosen) {
            shutterText.textContent = "Take photo";
        } else {
            const count = (phase === "REAR") ? MobileState.uturn.rearCount : MobileState.uturn.frontCount;
            const newLabel = `Take ${phase === "REAR" ? "rear" : "front"} ${count + 1}`;
            shutterText.textContent = newLabel;
            if (shutter) shutter.setAttribute("title", newLabel);
        }
    }
}

function saveUturnSessionState() {
    try {
        const state = {
            active: MobileState.uturn.totalPhotos > 0,
            walkSessionId: MobileState.uturn.walkSessionId,
            batchIndex: MobileState.uturn.batchIndex,
            startLeg: MobileState.uturn.startLeg || "REAR",
            startLegChosen: MobileState.uturn.startLegChosen || false,
            phase: MobileState.uturn.phase,
            rearCount: MobileState.uturn.rearCount,
            frontCount: MobileState.uturn.frontCount,
            totalPhotos: MobileState.uturn.totalPhotos,
            recentTiles: (MobileState.uturn.recentTiles || []).map(t => ({
                id: t.id,
                orientation: t.orientation,
                seqNum: t.seqNum,
                timestamp: t.timestamp || new Date().toISOString()
            })),
            lastUpdated: new Date().toISOString(),
        };
        localStorage.setItem("itms_uturn_session_state", JSON.stringify(state));
    } catch (e) {
        console.warn("Could not save uturn session state to localStorage:", e);
    }
}

async function loadUturnSessionFromStorage() {
    try {
        const raw = localStorage.getItem("itms_uturn_session_state");
        if (!raw) return false;
        const saved = JSON.parse(raw);
        if (!saved || !saved.active || !saved.walkSessionId || saved.totalPhotos <= 0) {
            return false;
        }

        MobileState.uturn.walkSessionId = saved.walkSessionId;
        MobileState.uturn.batchIndex = saved.batchIndex || getInitialUturnBatchIndex();
        MobileState.uturn.startLeg = saved.startLeg || "REAR";
        MobileState.uturn.startLegChosen = saved.startLegChosen !== undefined ? saved.startLegChosen : (saved.totalPhotos > 0);
        MobileState.uturn.phase = saved.phase || MobileState.uturn.startLeg;
        MobileState.uturn.rearCount = saved.rearCount || 0;
        MobileState.uturn.frontCount = saved.frontCount || 0;
        MobileState.uturn.totalPhotos = saved.totalPhotos || 0;
        MobileState.uturn.recentTiles = saved.recentTiles || [];

        // Apply visual phase UI & counters
        setUturnStartLeg(MobileState.uturn.startLeg);
        applyUturnPhaseUI(MobileState.uturn.phase);
        updateUturnBatchIndicator();
        updateUturnShutterCounter();

        // Restore preview tiles
        restoreUturnPreviewTiles(saved.recentTiles);

        // Notify user of seamless session restoration
        showMobileToast(`Walk ${MobileState.uturn.batchIndex} picked up again: ${MobileState.uturn.rearCount} rears, ${MobileState.uturn.frontCount} fronts`);

        // Verify with server in background
        void verifyUturnSessionWithServer(saved.walkSessionId);
        return true;
    } catch (e) {
        console.warn("Error loading uturn session from storage:", e);
        return false;
    }
}

function restoreUturnPreviewTiles(tiles) {
    const strip = document.getElementById("uturn-recent-strip");
    if (!strip || !Array.isArray(tiles) || tiles.length === 0) return;

    const emptyMsg = strip.querySelector(".empty-strip-msg");
    if (emptyMsg) emptyMsg.remove();

    strip.innerHTML = "";
    const slice = tiles.slice(-20).reverse();
    slice.forEach(t => {
        const tile = document.createElement("div");
        tile.className = "mini-tile";
        tile.dataset.orientation = t.orientation;
        tile.dataset.seqNum = t.seqNum;
        if (t.id) tile.dataset.id = t.id;
        tile.onclick = () => {
            openPhotoInspector(t.orientation, null, walkPhotoTitle(t.orientation, t.seqNum), {
                mode: "uturn",
                orientation: t.orientation,
                seqNum: t.seqNum,
                id: t.id,
                tileElement: tile
            });
        };

        const img = document.createElement("img");
        img.alt = t.orientation;
        if (t.id) {
            getOutboxItem(t.id).then(item => {
                if (item && item.blob) {
                    const tempUrl = URL.createObjectURL(item.blob);
                    img.src = tempUrl;
                    img.onload = () => { URL.revokeObjectURL(tempUrl); };
                } else if ((item && item.server_url) || t.serverUrl) {
                    img.src = (item && item.server_url) || t.serverUrl;
                }
            }).catch(() => {
                if (t.serverUrl) img.src = t.serverUrl;
            });
        } else if (t.serverUrl) {
            img.src = t.serverUrl;
        }
        tile.appendChild(img);

        const badge = document.createElement("span");
        badge.className = "mini-tile-badge";
        badge.classList.toggle("front", t.orientation === "FRONT");
        badge.textContent = `${t.orientation === "FRONT" ? "F" : "R"}${t.seqNum}`;
        tile.appendChild(badge);

        strip.appendChild(tile);
    });

    const btnUndo = document.getElementById("btn-undo-snap");
    if (btnUndo) btnUndo.style.display = tiles.length > 0 ? "inline-flex" : "none";
}

async function verifyUturnSessionWithServer(sessionId) {
    if (!sessionId) return;
    try {
        const resp = await fetch(`/api/mobile/uturn/session_status/?session_id=${encodeURIComponent(sessionId)}`);
        if (!resp.ok) return;
        const data = await resp.json();
        if (data && data.success && data.exists) {
            console.log(`[U-Turn] Server verified: ${data.total_photos} photos (${data.rear_count} rears, ${data.front_count} fronts)`);
        }
    } catch (e) {
        console.warn("[U-Turn] Server session verification notice:", e);
    }
}

function toggleUturnTurnaround() {
    const isRear = (MobileState.uturn.phase === "REAR");
    MobileState.uturn.phase = isRear ? "FRONT" : "REAR";

    applyUturnPhaseUI(MobileState.uturn.phase);
    updateUturnShutterCounter();
    saveUturnSessionState();

    if (navigator.vibrate) navigator.vibrate([80, 40, 80]);
}

function confirmTurnaround() {
    const startLeg = MobileState.uturn.startLeg || "REAR";
    const outbound = (startLeg === "REAR") ? MobileState.uturn.rearCount : MobileState.uturn.frontCount;
    const legName = (startLeg === "REAR") ? "Rears" : "Fronts";
    const returnLegName = (startLeg === "REAR") ? "Fronts" : "Rears";
    if (outbound === 0) {
        showMobileToast(`Take some ${legName.toLowerCase()} before you turn around.`, true);
        return;
    }
    if (navigator.vibrate) navigator.vibrate([60]);
    toggleUturnTurnaround();
    showMobileToast(`Now taking the ${returnLegName.toLowerCase()}`);
}

function confirmSwitchBack() {
    const outboundLeg = MobileState.uturn.startLeg || "REAR";
    const legName = (outboundLeg === "REAR") ? "Rears" : "Fronts";
    if (navigator.vibrate) navigator.vibrate([60]);
    MobileState.uturn.phase = outboundLeg;
    applyUturnPhaseUI(MobileState.uturn.phase);
    updateUturnShutterCounter();
    saveUturnSessionState();
    showMobileToast(`Back to the ${legName.toLowerCase()}`);
}

function safeSwitchLeg(targetLeg) {
    if (MobileState.uturn.phase === targetLeg) return;
    const targetName = (targetLeg === "REAR") ? "Rears" : "Fronts";
    if (MobileState.uturn.totalPhotos === 0) {
        setUturnStartLeg(targetLeg);
        return;
    }
    if (navigator.vibrate) navigator.vibrate([60]);
    MobileState.uturn.phase = targetLeg;
    applyUturnPhaseUI(MobileState.uturn.phase);
    updateUturnShutterCounter();
    saveUturnSessionState();
    showMobileToast(`Now taking the ${targetName.toLowerCase()}`);
}

function updateUturnShutterCounter() {
    const counterElem = document.getElementById("shutter-counter");
    const badgeRear = document.getElementById("road-rear-badge");
    const badgeFront = document.getElementById("road-front-badge");
    const totalElem = document.getElementById("uturn-total-count");
    const matchText = document.getElementById("return-match-text");
    const matchPercent = document.getElementById("return-match-percent");
    const matchFill = document.getElementById("match-progress-fill");
    const btnFinish = document.getElementById("btn-finish-uturn");
    const btnAbort = document.getElementById("btn-abort-uturn");
    const shutterText = document.getElementById("shutter-main-text");
    const shutter = document.getElementById("btn-big-shutter");

    const rears = MobileState.uturn.rearCount;
    const fronts = MobileState.uturn.frontCount;
    const total = MobileState.uturn.totalPhotos;
    const startLeg = MobileState.uturn.startLeg || "REAR";
    const otherLeg = (startLeg === "REAR") ? "FRONT" : "REAR";
    const isOutbound = (MobileState.uturn.phase === startLeg);
    const outboundCount = (startLeg === "REAR") ? rears : fronts;
    const returnCount = (startLeg === "REAR") ? fronts : rears;

    if (badgeRear) badgeRear.textContent = `${rears} ${rears === 1 ? "rear" : "rears"}`;
    if (badgeFront) badgeFront.textContent = `${fronts} ${fronts === 1 ? "front" : "fronts"}`;
    if (totalElem) totalElem.textContent = total;

    if (shutterText) {
        if (total === 0 && !MobileState.uturn.startLegChosen) {
            shutterText.textContent = "Take photo";
        } else if (MobileState.uturn.phase === "REAR") {
            shutterText.textContent = `Take rear ${rears + 1}`;
        } else {
            shutterText.textContent = `Take front ${fronts + 1}`;
        }
    }

    if (shutter) {
        shutter.classList.remove("shutter-step-rear", "shutter-rear", "shutter-step-front", "shutter-front");
        if (total === 0 && !MobileState.uturn.startLegChosen) {
            shutter.classList.add("shutter-step-rear");
        } else if (MobileState.uturn.phase === "FRONT") {
            shutter.classList.add("shutter-step-front");
        } else {
            shutter.classList.add("shutter-step-rear");
        }
    }

    if (btnAbort) {
        btnAbort.style.display = (total > 0) ? "inline-flex" : "none";
    }

    // Road step titles
    const titleRear = document.querySelector("#road-step-rear .road-title");
    const titleFront = document.querySelector("#road-step-front .road-title");
    if (titleRear) titleRear.textContent = "Rears";
    if (titleFront) titleFront.textContent = "Fronts";

    if (counterElem) {
        if (isOutbound) {
            counterElem.textContent = `Bike ${outboundCount + 1}`;
        } else {
            const targetBike = outboundCount - returnCount;
            counterElem.textContent = targetBike > 0 ? `Bike ${targetBike}` : `Extra bike ${returnCount + 1}`;
        }
    }

    // Match tracking bar calculation
    if (matchText && matchPercent && matchFill) {
        const pct = outboundCount > 0 ? Math.min(100, Math.round((returnCount / outboundCount) * 100)) : 0;
        matchText.textContent = `Matching ${returnCount} of ${outboundCount} bikes`;
        matchPercent.textContent = `${pct}%`;
        matchFill.style.width = `${pct}%`;
    }

    if (btnFinish) {
        btnFinish.disabled = (total === 0);
        if (outboundCount > 0 && returnCount === 0) {
            btnFinish.classList.remove("ready");
            const missingLeg = (startLeg === "REAR") ? "Fronts" : "Rears";
            btnFinish.textContent = `Take the ${missingLeg.toLowerCase()} next (${outboundCount} ${startLeg === "REAR" ? "rears" : "fronts"} taken)`;
        } else if (returnCount > 0 && outboundCount === 0) {
            btnFinish.classList.remove("ready");
            btnFinish.textContent = "This walk is not complete";
        } else if (rears > 0 && fronts === rears) {
            btnFinish.classList.add("ready");
            btnFinish.textContent = `Finish walk: all ${rears} bikes have both photos`;
        } else if (rears > 0 && fronts > 0) {
            btnFinish.classList.remove("ready");
            btnFinish.textContent = `Finish walk: ${Math.min(rears, fronts)} bikes paired, ${Math.abs(rears - fronts)} photos without a partner`;
        } else {
            btnFinish.classList.remove("ready");
            btnFinish.textContent = `Finish this walk (${total} photos)`;
        }
    }
}

function triggerUturnCapture() {
    const input = document.getElementById("input-native-uturn");
    if (input) {
        input.value = "";
        input.click();
    }
}

async function handleNativeUturnFileCaptured(inputElem) {
    if (!inputElem.files || inputElem.files.length === 0) return;

    const rawFile = inputElem.files[0];
    const dims = await getUprightImageDimensions(rawFile);
    if (dims && dims.width > dims.height) {
        inputElem.value = "";
        MobileState.uturn.replacingTile = null;
        if (navigator.vibrate) navigator.vibrate([120, 60, 120]);
        showMobileToast("Hold your phone upright (vertical/portrait). Landscape photos cannot be uploaded in Off-Conveyor mode.", true);
        return;
    }

    const file = await compressImageForUpload(rawFile, 1920, 0.85, { normalizeOrientation: true });
    const replacing = MobileState.uturn.replacingTile;
    MobileState.uturn.replacingTile = null; // Clear flag immediately

    const nowIso = new Date().toISOString();

    if (replacing) {
        // IN-PLACE REPLACEMENT: Do NOT increment counters or sequence
        const orientation = replacing.orientation;
        const seqNum = replacing.seqNum;
        const itemId = replacing.id || `uturn_${Date.now()}_${orientation}_${seqNum}`;

        // 1. Delete old item from Outbox (IndexedDB)
        if (replacing.id) {
            await deleteOutboxItem(replacing.id);
        }

        // 2. Prepare replacement outbox item
        const outboxItem = {
            id: itemId,
            mode: "uturn",
            orientation: orientation,
            sequence_number: seqNum,
            blob: file,
            filename: `uturn_${orientation.toLowerCase()}_${seqNum}.jpg`,
            captured_at: nowIso,
            status: "pending",
            uturn_session_id: MobileState.uturn.walkSessionId,
            uturn_batch_index: MobileState.uturn.batchIndex,
            batch_label: `Walk Batch #${MobileState.uturn.batchIndex}`,
            is_replacement: true,
            replace_sequence_number: String(seqNum),
        };

        // 3. Update in recentTiles array (lightweight metadata only)
        if (Array.isArray(MobileState.uturn.recentTiles)) {
            const rIdx = MobileState.uturn.recentTiles.findIndex(
                t => t.id === replacing.id || (t.orientation === orientation && t.seqNum === seqNum)
            );
            if (rIdx !== -1) {
                MobileState.uturn.recentTiles[rIdx] = {
                    id: itemId,
                    orientation: orientation,
                    seqNum: seqNum,
                    timestamp: nowIso
                };
            }
        }

        // 4. Update the DOM tile in recent strip
        let targetTile = replacing.tileElement;
        if (!targetTile || !targetTile.parentNode) {
            targetTile = document.querySelector(`.mini-tile[data-orientation="${orientation}"][data-seq-num="${seqNum}"]`);
        }
        if (targetTile) {
            const img = targetTile.querySelector("img");
            if (img && file) {
                const tempUrl = URL.createObjectURL(file);
                img.src = tempUrl;
                img.onload = () => URL.revokeObjectURL(tempUrl);
            }
            targetTile.dataset.id = itemId;
            targetTile.onclick = () => openPhotoInspector(orientation, null, walkPhotoTitle(orientation, seqNum), {
                mode: "uturn",
                orientation: orientation,
                seqNum: seqNum,
                id: itemId,
                tileElement: targetTile
            });
            targetTile.classList.add("just-replaced");
            setTimeout(() => { if (targetTile) targetTile.classList.remove("just-replaced"); }, 2500);
        }

        saveUturnSessionState();
        await savePhotoToOutbox(outboxItem);
        await refreshOutboxCount();
        updateUturnShutterCounter();

        showMobileToast(`${orientation === "FRONT" ? "Front" : "Rear"} ${seqNum} replaced`);
        if (navigator.vibrate) navigator.vibrate(100);
        drainOutboxQueue();
        return;
    }

    // NORMAL APPEND (New photo in sequence)
    const orientation = MobileState.uturn.phase;
    if (orientation === "REAR") {
        MobileState.uturn.rearCount += 1;
    } else {
        MobileState.uturn.frontCount += 1;
    }
    MobileState.uturn.totalPhotos += 1;

    const seqNum = (orientation === "REAR") ? MobileState.uturn.rearCount : MobileState.uturn.frontCount;
    const itemId = `uturn_${Date.now()}_${orientation}_${seqNum}`;

    const outboxItem = {
        id: itemId,
        mode: "uturn",
        orientation: orientation,
        sequence_number: seqNum,
        blob: file,
        filename: `uturn_${orientation.toLowerCase()}_${seqNum}.jpg`,
        captured_at: nowIso,
        status: "pending",
        uturn_session_id: MobileState.uturn.walkSessionId,
        uturn_batch_index: MobileState.uturn.batchIndex,
        batch_label: `Walk Batch #${MobileState.uturn.batchIndex}`,
    };

    // Store in recent tiles for undo / retake (lightweight metadata only - zero memory Blobs!)
    MobileState.uturn.recentTiles.push({
        id: itemId,
        orientation: orientation,
        seqNum: seqNum,
        timestamp: nowIso
    });

    saveUturnSessionState();

    await savePhotoToOutbox(outboxItem);
    await refreshOutboxCount();

    // Show turnaround callout if on outbound leg and at least 1 outbound photo snapped (works for FRONT or REAR start)
    const turnaroundCallout = document.getElementById("turnaround-callout");
    const startLeg = MobileState.uturn.startLeg || "REAR";
    const outboundCount = (startLeg === "REAR") ? MobileState.uturn.rearCount : MobileState.uturn.frontCount;
    if (turnaroundCallout && MobileState.uturn.phase === startLeg && outboundCount > 0) {
        turnaroundCallout.style.display = "flex";
        const turnaroundLabel = document.getElementById("turnaround-btn-label");
        if (turnaroundLabel) {
            turnaroundLabel.textContent = `Turn around: start the ${startLeg === "REAR" ? "fronts" : "rears"}`;
        }
    }

    // Show undo button
    const btnUndo = document.getElementById("btn-undo-snap");
    if (btnUndo) btnUndo.style.display = "inline-flex";

    // Add mini preview tile
    addMiniPreviewTile(file, orientation, seqNum, itemId);
    updateUturnShutterCounter();

    if (navigator.vibrate) navigator.vibrate(100);

    drainOutboxQueue();
}

function addMiniPreviewTile(file, orientation, seqNum, itemId = null) {
    const strip = document.getElementById("uturn-recent-strip");
    if (!strip) return;

    // Remove empty placeholder message if present
    const emptyMsg = strip.querySelector(".empty-strip-msg");
    if (emptyMsg) emptyMsg.remove();

    const tile = document.createElement("div");
    tile.className = "mini-tile";
    tile.dataset.orientation = orientation;
    tile.dataset.seqNum = seqNum;
    if (itemId) tile.dataset.id = itemId;

    tile.onclick = () => openPhotoInspector(orientation, null, walkPhotoTitle(orientation, seqNum), {
        mode: "uturn",
        orientation: orientation,
        seqNum: seqNum,
        id: itemId,
        tileElement: tile
    });

    const img = document.createElement("img");
    img.alt = orientation;
    if (file) {
        const tempUrl = URL.createObjectURL(file);
        img.src = tempUrl;
        img.onload = () => { URL.revokeObjectURL(tempUrl); };
    }
    tile.appendChild(img);

    const badge = document.createElement("span");
    badge.className = "mini-tile-badge";
    badge.classList.toggle("front", orientation === "FRONT");
    badge.textContent = `${orientation === "FRONT" ? "F" : "R"}${seqNum}`;
    tile.appendChild(badge);

    strip.prepend(tile);
}

async function undoLastUturnSnap() {
    if (!MobileState.uturn.recentTiles || MobileState.uturn.recentTiles.length === 0) return;

    const last = MobileState.uturn.recentTiles.pop();
    if (!last) return;

    if (navigator.vibrate) navigator.vibrate([60]);
    showMobileToast(`Removed the last photo (${last.orientation === "FRONT" ? "front" : "rear"} ${last.seqNum})`);

    // Decrement counters
    if (last.orientation === "REAR") {
        MobileState.uturn.rearCount = Math.max(0, MobileState.uturn.rearCount - 1);
    } else {
        MobileState.uturn.frontCount = Math.max(0, MobileState.uturn.frontCount - 1);
    }
    MobileState.uturn.totalPhotos = Math.max(0, MobileState.uturn.totalPhotos - 1);

    // Delete from IndexedDB
    await deleteOutboxItem(last.id);

    // Also tell server to purge unsubmitted photo if it was already uploaded
    try {
        fetch("/api/mobile/uturn/undo_snap/", {
            method: "POST",
            headers: { "Content-Type": "application/x-www-form-urlencoded" },
            body: `uturn_session_id=${encodeURIComponent(MobileState.uturn.walkSessionId)}&orientation=${encodeURIComponent(last.orientation)}&sequence_number=${encodeURIComponent(last.seqNum)}`
        }).catch(() => {});
    } catch (e) {}

    // Remove first child from preview strip
    const strip = document.getElementById("uturn-recent-strip");
    if (strip && strip.firstElementChild && !strip.firstElementChild.classList.contains("empty-strip-msg")) {
        strip.removeChild(strip.firstElementChild);
        if (strip.children.length === 0) {
            strip.innerHTML = '<div class="empty-strip-msg">Your photos show here as you take them.</div>';
        }
    }

    const btnUndo = document.getElementById("btn-undo-snap");
    if (btnUndo && MobileState.uturn.recentTiles.length === 0) {
        btnUndo.style.display = "none";
    }

    // Update Turnaround card visibility if outbound count becomes 0
    const turnaroundCallout = document.getElementById("turnaround-callout");
    const startLeg = MobileState.uturn.startLeg || "REAR";
    const outboundCount = (startLeg === "REAR") ? MobileState.uturn.rearCount : MobileState.uturn.frontCount;
    if (turnaroundCallout && MobileState.uturn.phase === startLeg && outboundCount === 0) {
        turnaroundCallout.style.display = "none";
    }

    saveUturnSessionState();
    updateUturnShutterCounter();
    await refreshOutboxCount();
    if (navigator.vibrate) navigator.vibrate(50);
}

async function abortUturnBatch() {
    const total = MobileState.uturn.totalPhotos;
    const batchIdx = MobileState.uturn.batchIndex;
    const sessionId = MobileState.uturn.walkSessionId;

    if (!confirm(`Discard walk ${batchIdx} and its ${total} photos?\n\nThe walk is cleared so no half-finished pairs are made.`)) {
        return;
    }

    // Call server to abort session
    try {
        await fetch("/api/mobile/uturn/abort_session/", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
                uturn_session_id: sessionId,
                batch_index: batchIdx,
                device_id: MobileState.deviceId
            })
        });
    } catch (e) {
        console.warn("Server abort call warning:", e);
    }

    // Clear local storage and IndexedDB outbox items for this session
    try {
        localStorage.removeItem("itms_uturn_session_state");
        await clearOutboxItemsForSession({ uturnSessionId: sessionId });
    } catch (e) {
        console.warn("Outbox cleanup error on abort:", e);
    }

    // Reset local state (keep batchIndex so user can retry Batch #N, or start clean)
    MobileState.uturn.walkSessionId = generateUturnSessionId(MobileState.uturn.batchIndex);
    MobileState.uturn.rearCount = 0;
    MobileState.uturn.frontCount = 0;
    MobileState.uturn.totalPhotos = 0;
    MobileState.uturn.recentTiles = [];
    MobileState.uturn.phase = "REAR";
    MobileState.uturn.startLeg = "REAR";
    MobileState.uturn.startLegChosen = false;

    const strip = document.getElementById("uturn-recent-strip");
    if (strip) strip.innerHTML = '<div class="empty-strip-msg">Your photos show here as you take them.</div>';
    applyUturnPhaseUI("REAR");
    updateUturnBatchIndicator();
    updateUturnShutterCounter();
    await refreshOutboxCount();

    showMobileToast(`Walk ${batchIdx} discarded. You can start a new walk.`);
}

async function finishUturnBatch() {
    const total = MobileState.uturn.totalPhotos;
    const rears = MobileState.uturn.rearCount;
    const fronts = MobileState.uturn.frontCount;
    const btnFinish = document.getElementById("btn-finish-uturn");

    if (total === 0) {
        showMobileToast("This walk has no photos yet.", true);
        return;
    }

    // 1. Drain pending outbox uploads for this session first
    const pending = await getPendingOutboxItems();
    const sessionPending = pending.filter(i => i.uturn_session_id === MobileState.uturn.walkSessionId);
    if (sessionPending.length > 0) {
        showMobileToast(`Sending the last ${sessionPending.length} photo(s). Please wait.`);
        if (btnFinish) {
            btnFinish.disabled = true;
            btnFinish.innerHTML = `<span class="spinner-border"></span><span>Sending ${sessionPending.length} photo(s)...</span>`;
        }
        await drainOutboxQueue();
        const stillPending = await getPendingOutboxItems();
        const stillSession = stillPending.filter(i => i.uturn_session_id === MobileState.uturn.walkSessionId);
        if (stillSession.length > 0) {
            if (btnFinish) {
                btnFinish.disabled = false;
                updateUturnShutterCounter();
            }
            showMobileToast(`${stillSession.length} photo(s) are not sent yet. Check the signal, then finish.`, true);
            return;
        }
    }

    // 2. Completeness validation: Block single-orientation completion!
    if (rears > 0 && fronts === 0) {
        alert(
            `This walk cannot finish yet.\n\n` +
            `Only ${rears} rear photo(s) were taken and no fronts.\n\n` +
            `Each bike needs its front photo, taken walking back.\n\n` +
            `Tap "Turn around" to take the fronts, or "Discard this walk".`
        );
        return;
    }

    if (fronts > 0 && rears === 0) {
        alert(
            `This walk cannot finish yet.\n\n` +
            `Only ${fronts} front photo(s) were taken and no rears.\n\n` +
            `Each bike needs its rear photo too.`
        );
        return;
    }

    // 3. Count asymmetry confirmation
    if (rears !== fronts) {
        const matched = Math.min(rears, fronts);
        const surplus = Math.abs(rears - fronts);
        const surplusType = rears > fronts ? "Rears" : "Fronts";
        if (!confirm(
            `The counts do not match.\n\n` +
            `${rears} rears and ${fronts} fronts.\n` +
            `${matched} bikes will be paired.\n` +
            `${surplus} ${surplusType.toLowerCase()} will have no partner.\n\n` +
            `Finish this walk anyway?`
        )) {
            return;
        }
    } else {
        if (!confirm(`Finish walk ${MobileState.uturn.batchIndex}? ${total} photos, ${rears} bikes.`)) {
            return;
        }
    }

    const completedSessionId = MobileState.uturn.walkSessionId;
    const completedBatchIndex = MobileState.uturn.batchIndex;

    if (btnFinish) {
        btnFinish.disabled = true;
        btnFinish.innerHTML = `<span class="spinner-border"></span><span>Pairing the photos...</span>`;
    }

    try {
        const resp = await fetch("/api/mobile/uturn/finish_batch/", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
                uturn_session_id: completedSessionId,
                batch_index: completedBatchIndex,
                device_id: MobileState.deviceId,
                allow_incomplete: (rears !== fronts)
            })
        });

        const data = await resp.json();
        if (!resp.ok || !data.success) {
            throw new Error(data.error || "The server could not finish the walk");
        }

        // Successfully sealed on server! Now delete this session's local images & state from IndexedDB
        localStorage.removeItem("itms_uturn_session_state");
        await clearOutboxItemsForSession({ uturnSessionId: completedSessionId });

        MobileState.uturn.batchIndex += 1;
        MobileState.uturn.walkSessionId = generateUturnSessionId(MobileState.uturn.batchIndex);
        try {
            localStorage.setItem("itms_uturn_batch_date", getTodayIsoKey());
            localStorage.setItem("itms_uturn_batch_index", String(MobileState.uturn.batchIndex));
        } catch (e) {}

        // Also sweep any stale (>24h) already-synced photos from old completed sessions
        void clearOutboxItemsForSession({
            staleSyncedOlderThanMs: 24 * 60 * 60 * 1000,
            activeUturnSessionId: MobileState.uturn.walkSessionId,
            activeBikeId: MobileState.conveyor.bikeId,
        });

        // Reset counters for next walk
        MobileState.uturn.rearCount = 0;
        MobileState.uturn.frontCount = 0;
        MobileState.uturn.totalPhotos = 0;
        MobileState.uturn.recentTiles = [];
        MobileState.uturn.phase = "REAR";
        MobileState.uturn.startLeg = "REAR";
        MobileState.uturn.startLegChosen = false;

        const strip = document.getElementById("uturn-recent-strip");
        if (strip) strip.innerHTML = '<div class="empty-strip-msg">Your photos show here as you take them.</div>';
        applyUturnPhaseUI("REAR");
        updateUturnBatchIndicator();
        updateUturnShutterCounter();
        await refreshOutboxCount();

        const pairsCreated = data.pairs_count !== undefined ? data.pairs_count : Math.min(rears, fronts);
        showMobileToast(`Walk ${completedBatchIndex} finished: ${pairsCreated} bikes paired. Next is walk ${MobileState.uturn.batchIndex}.`);

    } catch (finishErr) {
        console.error("Error finishing uturn batch:", finishErr);
        alert(`The walk could not be finished: ${finishErr.message}\n\nYour photos are kept safe on this phone. Please try again.`);
        if (btnFinish) {
            btnFinish.disabled = false;
            updateUturnShutterCounter();
        }
    }
}

// ============================================================================
// Drawer Toggle
// ============================================================================
function toggleOutboxDrawer() {
    const tray = document.getElementById("outbox-tray");
    const drawer = document.getElementById("outbox-drawer-content");
    if (!tray || !drawer) return;

    const isOpen = (drawer.style.display !== "none");
    if (isOpen) {
        drawer.style.display = "none";
        tray.classList.remove("open");
    } else {
        drawer.style.display = "block";
        tray.classList.add("open");
        void refreshOutboxCount();
    }
}

function checkSecureContextBanner() {
    const banner = document.getElementById("https-alert-banner");
    const switchBtn = document.getElementById("btn-switch-to-https");
    if (!banner) return;

    const isLocal = (window.location.hostname === "localhost" || window.location.hostname === "127.0.0.1");
    if (window.location.protocol === "http:" && !isLocal) {
        const httpsUrl = `https://${window.location.hostname}:443/mobile/`;
        if (switchBtn) {
            switchBtn.href = httpsUrl;
        }
        banner.style.display = "flex";
    } else {
        banner.style.display = "none";
    }
}

// ============================================================================
// Initialization
// ============================================================================
function initMobileCompanion() {
    if ("serviceWorker" in navigator && window.isSecureContext) {
        navigator.serviceWorker.register("/sw.js", { scope: "/" }).catch(() => {});
    }

    try {
        checkSecureContextBanner();
    } catch (e) {
        console.error("Error in checkSecureContextBanner:", e);
    }

    try {
        const urlParams = new URLSearchParams(window.location.search);
        const reqMode = urlParams.get("mode");
        const reqOrder = urlParams.get("order") || urlParams.get("order_number") || urlParams.get("plate");
        if (reqMode === "order" || reqOrder) {
            switchMobileMode("order");
            if (reqOrder) {
                const sInput = document.getElementById("m-order-search-input");
                if (sInput) sInput.value = reqOrder;
                lookupMobileOrder(reqOrder);
            }
        }
    } catch (e) {
        console.warn("[MobileCompanion] Error processing URL parameters:", e);
    }
    try {
        updateConveyorStepper();
    } catch (e) {
        console.error("Error in updateConveyorStepper:", e);
    }
    try {
        updateUturnShutterCounter();
    } catch (e) {
        console.error("Error in updateUturnShutterCounter:", e);
    }
    try {
        updateUturnBatchIndicator();
    } catch (e) {
        console.error("Error in updateUturnBatchIndicator:", e);
    }
    try {
        void refreshOutboxCount();
    } catch (e) {
        console.error("Error in refreshOutboxCount:", e);
    }
    try {
        loadStockQueueFromStorage();
    } catch (e) {
        console.error("Error in loadStockQueueFromStorage:", e);
    }
    try {
        void loadUturnSessionFromStorage().then(() => {
            void clearOutboxItemsForSession({
                staleSyncedOlderThanMs: 24 * 60 * 60 * 1000,
                activeUturnSessionId: MobileState.uturn.walkSessionId,
                activeBikeId: MobileState.conveyor.bikeId,
            });
        });
    } catch (e) {
        console.error("Error in loadUturnSessionFromStorage:", e);
    }
    try {
        startHeartbeat();
    } catch (e) {
        console.error("Error in startHeartbeat:", e);
    }
    try {
        initLightboxGestures();
    } catch (e) {
        console.error("Error in initLightboxGestures:", e);
    }
    try {
        const dayEl = document.getElementById("mc-day");
        const iso = MobileState.stock.shiftDate;
        if (dayEl && /^\d{4}-\d{2}-\d{2}$/.test(iso)) {
            const d = new Date(`${iso}T12:00:00`);
            dayEl.textContent = d.toLocaleDateString("en-GB", { weekday: "short", day: "numeric", month: "short" });
        }
    } catch (e) {
        console.debug("Day label notice:", e);
    }
    void applyMobileTabAccess();
}

function initLightboxGestures() {
    const modal = document.getElementById("photo-lightbox-modal");
    if (!modal) return;

    let touchStartX = 0;
    let touchStartY = 0;

    modal.addEventListener("touchstart", (e) => {
        if (e.touches && e.touches[0]) {
            touchStartX = e.touches[0].clientX;
            touchStartY = e.touches[0].clientY;
        }
    }, { passive: true });

    modal.addEventListener("touchend", (e) => {
        if (e.changedTouches && e.changedTouches[0]) {
            const diffX = e.changedTouches[0].clientX - touchStartX;
            const diffY = e.changedTouches[0].clientY - touchStartY;
            if (Math.abs(diffX) > 40 && Math.abs(diffX) > Math.abs(diffY)) {
                if (diffX < 0) {
                    navigatePhotoInspector(1); // Swipe left -> Next
                } else {
                    navigatePhotoInspector(-1); // Swipe right -> Prev
                }
            }
        }
    }, { passive: true });

    window.addEventListener("keydown", (e) => {
        const m = document.getElementById("photo-lightbox-modal");
        if (m && m.style.display !== "none") {
            if (e.key === "ArrowLeft") {
                navigatePhotoInspector(-1);
            } else if (e.key === "ArrowRight") {
                navigatePhotoInspector(1);
            } else if (e.key === "Escape") {
                closePhotoInspector();
            }
        }
    });
}

// ============================================================================
// Mode 4: Single Order Quick Fitment & Submission
// ============================================================================

window.MobileOrderState = {
    currentOrder: null,
    frontPhotoId: null,
    rearPhotoId: null,
    isSubmitting: false,
};

let mobileOrderSearchTimeout = null;

async function handleMobileOrderSearchInput(query) {
    const listEl = document.getElementById("m-order-autocomplete-list");
    if (!listEl) return;

    if (mobileOrderSearchTimeout) clearTimeout(mobileOrderSearchTimeout);

    const q = (query || "").trim();
    if (!q || q.length < 2) {
        listEl.innerHTML = "";
        listEl.style.display = "none";
        return;
    }

    mobileOrderSearchTimeout = setTimeout(async () => {
        try {
            const resp = await fetch(`/api/orders/?search=${encodeURIComponent(q)}&strict_day=1&include_archived=0&limit=10`, {
                headers: { Accept: "application/json" }
            });
            if (!resp.ok) return;
            const data = await resp.json();
            const orders = (data && data.orders) ? data.orders : [];

            if (orders.length === 0) {
                listEl.innerHTML = `<div class="ac-empty">Not found on this computer. Tap <strong>Find</strong> to look it up in ITMS.</div>`;
                listEl.style.display = "block";
                return;
            }

            listEl.replaceChildren();
            orders.forEach(o => {
                const plate = o.registration_number || "NO PLATE";
                const num = o.order_number || "";
                const st = o.status || "Pending";
                const isInstalled = String(st).toUpperCase().includes("INSTALLED");

                const item = document.createElement("div");
                item.className = "m-order-autocomplete-item";
                item.setAttribute("role", "button");
                item.tabIndex = 0;
                item.addEventListener("click", () => selectMobileOrderAutocomplete(num || plate));

                const leftCol = document.createElement("div");
                leftCol.className = "ac-main";
                const plateDiv = document.createElement("span");
                plateDiv.className = "plate";
                plateDiv.textContent = plate;

                const subDiv = document.createElement("span");
                subDiv.className = "ac-sub tnum";
                subDiv.textContent = `Order ${num}${o.vin ? ', VIN ' + o.vin.substring(0, 10) : ''}`;

                leftCol.appendChild(plateDiv);
                leftCol.appendChild(subDiv);

                const badge = document.createElement("span");
                badge.className = "ac-status" + (isInstalled ? " done" : "");
                badge.textContent = st;

                item.appendChild(leftCol);
                item.appendChild(badge);
                listEl.appendChild(item);
            });
            listEl.style.display = "block";
        } catch (err) {
            console.warn("Autocomplete error:", err);
        }
    }, 250);
}

function selectMobileOrderAutocomplete(ident) {
    const listEl = document.getElementById("m-order-autocomplete-list");
    if (listEl) listEl.style.display = "none";
    const input = document.getElementById("m-order-search-input");
    if (input) input.value = ident;
    lookupMobileOrder(ident);
}

// Global click outside to dismiss autocomplete dropdown
document.addEventListener("click", (e) => {
    const listEl = document.getElementById("m-order-autocomplete-list");
    const input = document.getElementById("m-order-search-input");
    if (listEl && listEl.style.display !== "none") {
        if (!listEl.contains(e.target) && e.target !== input) {
            listEl.style.display = "none";
        }
    }
});

async function loadMobilePendingOrdersList() {
    const picker = document.getElementById("m-order-picker-select");
    if (!picker) return;
    try {
        const resp = await fetch("/api/itms/orders/?source=auto&tab=active", {
            headers: { Accept: "application/json" }
        });
        if (!resp.ok) {
            console.warn("[MobileCompanion] Active orders endpoint returned status:", resp.status);
            return;
        }
        const data = await resp.json();
        if (data && data.success && Array.isArray(data.orders)) {
            const currentSelected = window.MobileOrderState?.currentOrder?.order_number || "";
            picker.replaceChildren();
            const defaultOpt = document.createElement("option");
            defaultOpt.value = "";
            defaultOpt.textContent = `Choose an order (${data.orders.length} open)`;
            picker.appendChild(defaultOpt);
            data.orders.forEach(o => {
                const opt = document.createElement("option");
                const num = o.order_number || "";
                const plate = o.registration_number || "NO PLATE";
                const st = o.order_status || o.status || "Pending";
                opt.value = num || plate;
                opt.textContent = `${plate}, order ${num} (${st})`;
                if (currentSelected && (num === currentSelected || plate === currentSelected)) {
                    opt.selected = true;
                }
                picker.appendChild(opt);
            });
        }
    } catch (e) {
        console.warn("[MobileCompanion] Error loading active orders:", e);
    }
}

function clearSelectedMobileOrder() {
    if (window.MobileOrderState.frontPhotoId) {
        deleteOutboxItem(window.MobileOrderState.frontPhotoId).catch(() => {});
    }
    if (window.MobileOrderState.rearPhotoId) {
        deleteOutboxItem(window.MobileOrderState.rearPhotoId).catch(() => {});
    }
    window.MobileOrderState.currentOrder = null;
    window.MobileOrderState.frontPhotoId = null;
    window.MobileOrderState.rearPhotoId = null;

    const profileCard = document.getElementById("m-order-profile-card");
    if (profileCard) profileCard.style.display = "none";

    const sInput = document.getElementById("m-order-search-input");
    if (sInput) sInput.value = "";

    const autoList = document.getElementById("m-order-autocomplete-list");
    if (autoList) autoList.style.display = "none";

    const picker = document.getElementById("m-order-picker-select");
    if (picker) picker.value = "";

    const fInput = document.getElementById("m-order-front-serial");
    const rInput = document.getElementById("m-order-rear-serial");
    const gInput = document.getElementById("m-order-gps-id");
    const fbInput = document.getElementById("m-order-fb-id");
    const rbInput = document.getElementById("m-order-rb-id");
    const oldPlateLabel = document.getElementById("m-order-old-plate-label");
    if (fInput) fInput.value = "";
    if (rInput) rInput.value = "";
    if (gInput) gInput.value = "";
    if (fbInput) fbInput.value = "";
    if (rbInput) rbInput.value = "";
    if (oldPlateLabel) oldPlateLabel.style.display = "none";

    resetMobileOrderPhotoDropzone("front");
    resetMobileOrderPhotoDropzone("rear");

    try {
        const url = new URL(window.location.href);
        url.searchParams.delete("order");
        url.searchParams.delete("order_number");
        url.searchParams.delete("plate");
        window.history.replaceState({}, "", url.toString());
    } catch (e) {
        // ignore
    }
}

function populateMobileHardwareDatalist(datalistId, options) {
    const dl = document.getElementById(datalistId);
    if (!dl) return;
    dl.innerHTML = "";
    if (!Array.isArray(options)) return;
    options.forEach((opt) => {
        if (!opt) return;
        const val = opt.serial || opt.value;
        if (!val) return;
        const optionEl = document.createElement("option");
        optionEl.value = val;
        if (opt.text && opt.text !== val) {
            optionEl.label = opt.text;
            optionEl.textContent = opt.text;
        }
        dl.appendChild(optionEl);
    });
}

function mobileStageWords(rawStage) {
    const st = String(rawStage || "").toUpperCase();
    if (st.includes("INSTALLED")) return "Installed";
    if (st.includes("CONFIRM")) return "Confirmed";
    if (st.includes("SUBMIT")) return "Submitted";
    const m = st.match(/STAGE_?(\d)/);
    if (m) return `Step ${m[1]}`;
    return String(rawStage || "").replace(/_/g, " ").toLowerCase().replace(/^\w/, c => c.toUpperCase());
}

async function lookupMobileOrder(targetQuery) {
    const input = document.getElementById("m-order-search-input");
    const query = (typeof targetQuery === "string" && targetQuery.trim()) ? targetQuery.trim() : (input ? input.value : "").trim();
    if (input && query) input.value = query;

    if (!query) {
        showToastNotification("Type an order number or a plate first.", "error");
        return;
    }

    const btn = document.getElementById("btn-m-order-lookup");
    const origText = btn ? btn.innerHTML : "";
    if (btn) {
        btn.disabled = true;
        btn.innerHTML = `<span class="spinner-border"></span> Finding`;
    }

    try {
        const url = `/api/itms/orders/${encodeURIComponent(query)}/install/`;
        const resp = await fetch(url, { headers: { Accept: "application/json" } });
        const data = await resp.json();

        if (!data.success) {
            showToastNotification(data.error || "Order not found.", "error");
            return;
        }

        window.MobileOrderState.currentOrder = data.order || {};
        window.MobileOrderState.frontPhotoFile = null;
        window.MobileOrderState.rearPhotoFile = null;

        const o = data.order || {};
        const profileCard = document.getElementById("m-order-profile-card");
        if (profileCard) {
            profileCard.style.display = "flex";
            profileCard.scrollIntoView({ behavior: "smooth", block: "nearest" });
        }

        const plateEl = document.getElementById("m-order-plate");
        const numLabel = document.getElementById("m-order-num-label");
        const vinLabel = document.getElementById("m-order-vin-label");
        const whBadge = document.getElementById("m-order-warehouse-badge");
        const stageBadge = document.getElementById("m-order-stage-badge");

        if (plateEl) plateEl.innerText = o.registration_number || "NO PLATE";
        if (numLabel) numLabel.innerText = `Order ${o.order_number || query}`;
        if (vinLabel) vinLabel.innerText = `VIN ${o.vin || "---"}`;
        if (whBadge) whBadge.innerText = o.warehouse_name || "—";

        if (stageBadge) {
            const rawStage = data.stage || o.status || "STAGE_1";
            stageBadge.style.display = "inline-block";
            stageBadge.className = (rawStage.includes("CONFIRM") || rawStage.includes("INSTALLED") || rawStage.includes("SUBMIT"))
                ? "badge badge-green"
                : "badge badge-primary";
            stageBadge.innerText = mobileStageWords(rawStage);
        }

        // Sync dropdown picker if options exist
        const picker = document.getElementById("m-order-picker-select");
        if (picker) {
            for (let opt of picker.options) {
                if (opt.value && (opt.value === o.order_number || opt.value === o.registration_number)) {
                    picker.value = opt.value;
                    break;
                }
            }
        }

        // Prepopulate hardware inputs
        const fInput = document.getElementById("m-order-front-serial");
        const rInput = document.getElementById("m-order-rear-serial");
        const gInput = document.getElementById("m-order-gps-id");
        const fbInput = document.getElementById("m-order-fb-id");
        const rbInput = document.getElementById("m-order-rb-id");
        const oldPlateLabel = document.getElementById("m-order-old-plate-label");

        const fVal = o.front_plate_serial || (data.step1_form?.front_plate?.selected_text ? data.step1_form.front_plate.selected_text.split(" ")[0] : "") || data.step1_form?.front_plate?.selected_id || "";
        const rVal = o.rear_plate_serial || (data.step1_form?.rear_plate?.selected_text ? data.step1_form.rear_plate.selected_text.split(" ")[0] : "") || data.step1_form?.rear_plate?.selected_id || "";
        const gVal = o.gps_tracker_id || data.step1_form?.tracker?.selected_text || data.step1_form?.tracker?.selected_id || "";
        const fbVal = o.front_beacon_id || (o.hardware && o.hardware.front_beacon_id) || "";
        const rbVal = o.rear_beacon_id || (o.hardware && o.hardware.rear_beacon_id) || "";

        if (fInput) fInput.value = fVal;
        if (rInput) rInput.value = rVal;
        if (gInput) gInput.value = gVal;
        if (fbInput) fbInput.value = fbVal;
        if (rbInput) rbInput.value = rbVal;

        if (oldPlateLabel) {
            const oldPlateVal = o.old_registration_number || (o.details_json && o.details_json["Old plate number"]);
            if (oldPlateVal && oldPlateVal !== "---") {
                oldPlateLabel.innerText = `Old plate ${oldPlateVal}`;
                oldPlateLabel.style.display = "block";
            } else {
                oldPlateLabel.style.display = "none";
            }
        }

        if (data.step1_form) {
            populateMobileHardwareDatalist("m-order-front-options", data.step1_form.front_plate?.options);
            populateMobileHardwareDatalist("m-order-rear-options", data.step1_form.rear_plate?.options);
            populateMobileHardwareDatalist("m-order-gps-options", data.step1_form.tracker?.options);
        }

        // Reset photo dropzones
        resetMobileOrderPhotoDropzone("front");
        resetMobileOrderPhotoDropzone("rear");

        if (data.existing_pair) {
            if (data.existing_pair.front_image_url) {
                setMobilePhotoPreview("front", data.existing_pair.front_image_url);
                const frontStat = document.getElementById("m-front-status");
                if (frontStat) {
                    frontStat.className = "badge badge-info";
                    frontStat.innerText = "In ITMS";
                }
            }
            if (data.existing_pair.rear_image_url) {
                setMobilePhotoPreview("rear", data.existing_pair.rear_image_url);
                const rearStat = document.getElementById("m-rear-status");
                if (rearStat) {
                    rearStat.className = "badge badge-info";
                    rearStat.innerText = "In ITMS";
                }
            }
        }

        showToastNotification(`Order ${o.order_number} opened`, "success");
    } catch (err) {
        console.error("[MobileOrder] Lookup error:", err);
        showToastNotification("No connection. The order could not be looked up.", "error");
    } finally {
        if (btn) {
            btn.disabled = false;
            btn.innerHTML = origText;
        }
    }
}

async function saveMobileStep1() {
    const o = window.MobileOrderState.currentOrder;
    if (!o || !o.order_number) {
        showToastNotification("No active order loaded.", "error");
        return;
    }

    const fSerial = (document.getElementById("m-order-front-serial")?.value || "").trim();
    const rSerial = (document.getElementById("m-order-rear-serial")?.value || "").trim();
    const gId = (document.getElementById("m-order-gps-id")?.value || "").trim();

    const fd = new FormData();
    fd.append("action", "save_step1");
    fd.append("front_plate_id", fSerial);
    fd.append("rear_plate_id", rSerial);
    fd.append("tracker_id", gId);
    fd.append("dry_run", "true");

    const btn = document.getElementById("btn-m-save-step1");
    const origText = btn ? btn.innerHTML : "";
    if (btn) {
        btn.disabled = true;
        btn.innerHTML = `<span class="spinner-border"></span> Saving`;
    }

    try {
        const resp = await fetch(`/api/itms/orders/${encodeURIComponent(o.order_number)}/install/`, {
            method: "POST",
            headers: { "X-CSRFToken": getCsrfToken() },
            body: fd,
        });
        const res = await resp.json();
        if (res.success) {
            showToastNotification("Step 1 saved in ITMS. Now take the photos.", "success");
            const stageBadge = document.getElementById("m-order-stage-badge");
            if (stageBadge) {
                stageBadge.className = "badge badge-primary";
                stageBadge.innerText = "Step 2";
            }
        } else {
            showToastNotification(res.error || "Failed to save Step 1.", "error");
        }
    } catch (e) {
        console.error("[MobileOrder] saveStep1 error:", e);
        showToastNotification("No connection. Step 1 was not saved.", "error");
    } finally {
        if (btn) {
            btn.disabled = false;
            btn.innerHTML = origText;
        }
    }
}

function triggerMobileOrderPhoto(angle) {
    const input = document.getElementById(`m-${angle}-file-input`);
    if (input) {
        input.value = "";
        input.click();
    }
}

async function onMobileOrderPhotoPicked(angle, input) {
    if (!input || !input.files || input.files.length === 0) return;
    const rawFile = input.files[0];

    try {
        const file = (typeof compressImageForUpload === "function") 
            ? await compressImageForUpload(rawFile, 1920, 0.85) 
            : rawFile;

        // Zero-In-Memory-Blobs: Immediately persist to IndexedDB outbox_queue
        const o = window.MobileOrderState?.currentOrder;
        const orderNum = o?.order_number || "quick";
        const photoId = `order_${orderNum}_${angle}_${Date.now()}`;
        const outboxItem = {
            id: photoId,
            mode: "install",
            orientation: angle.toUpperCase(),
            blob: file,
            filename: `order_${orderNum}_${angle}.jpg`,
            captured_at: new Date().toISOString(),
            status: "local_draft"
        };
        await savePhotoToOutbox(outboxItem);

        // Track only lightweight ID in memory
        if (angle === "front") {
            if (window.MobileOrderState.frontPhotoId) {
                deleteOutboxItem(window.MobileOrderState.frontPhotoId).catch(() => {});
            }
            window.MobileOrderState.frontPhotoId = photoId;
        } else {
            if (window.MobileOrderState.rearPhotoId) {
                deleteOutboxItem(window.MobileOrderState.rearPhotoId).catch(() => {});
            }
            window.MobileOrderState.rearPhotoId = photoId;
        }

        // Preview with temporary ObjectURL and revoke it immediately once loaded
        const tempUrl = URL.createObjectURL(file);
        setMobilePhotoPreview(angle, tempUrl);
    } catch (err) {
        console.error("Photo pick error:", err);
        showToastNotification("Failed to process photo.", "error");
    }
}

function setMobilePhotoPreview(angle, url) {
    const placeholder = document.getElementById(`m-${angle}-placeholder`);
    const img = document.getElementById(`m-${angle}-img`);
    const status = document.getElementById(`m-${angle}-status`);

    if (placeholder) placeholder.style.display = "none";
    if (img) {
        img.src = url;
        img.style.display = "block";
        if (url && url.startsWith("blob:")) {
            img.onload = () => URL.revokeObjectURL(url);
        }
    }
    if (status) {
        status.className = "badge badge-green";
        status.innerText = "Taken";
    }
}

function resetMobileOrderPhotoDropzone(angle) {
    const placeholder = document.getElementById(`m-${angle}-placeholder`);
    const img = document.getElementById(`m-${angle}-img`);
    const status = document.getElementById(`m-${angle}-status`);
    const input = document.getElementById(`m-${angle}-file-input`);

    if (placeholder) placeholder.style.display = "block";
    if (img) {
        img.src = "";
        img.style.display = "none";
    }
    if (status) {
        status.className = "badge badge-secondary";
        status.innerText = "Not taken";
    }
    if (input) input.value = "";
}

async function submitMobileOrderInstall() {
    const o = window.MobileOrderState.currentOrder;
    if (!o || !o.order_number) {
        showToastNotification("Find an order first.", "error");
        return;
    }

    const sess = window.MobileOrderState;
    if (sess.isSubmitting) return;

    const btn = document.getElementById("btn-m-order-submit");
    const isDryRun = document.getElementById("m-order-dry-run-chk")?.checked ?? true;
    const fSerial = (document.getElementById("m-order-front-serial")?.value || "").trim();
    const rSerial = (document.getElementById("m-order-rear-serial")?.value || "").trim();
    const gId = (document.getElementById("m-order-gps-id")?.value || "").trim();

    const fd = new FormData();
    fd.append("action", "submit");
    fd.append("dry_run", isDryRun ? "true" : "false");
    fd.append("front_plate_id", fSerial);
    fd.append("rear_plate_id", rSerial);
    fd.append("tracker_id", gId);

    // Retrieve front & rear photo Blobs on-demand from IndexedDB (or dropzone inputs)
    if (sess.frontPhotoId) {
        const item = await getOutboxItem(sess.frontPhotoId);
        if (item && item.blob) {
            fd.append("front_photo", item.blob, item.filename || "front.jpg");
        }
    } else {
        const fInput = document.getElementById("m-front-file-input");
        if (fInput && fInput.files && fInput.files[0]) {
            fd.append("front_photo", fInput.files[0]);
        }
    }

    if (sess.rearPhotoId) {
        const item = await getOutboxItem(sess.rearPhotoId);
        if (item && item.blob) {
            fd.append("rear_photo", item.blob, item.filename || "rear.jpg");
        }
    } else {
        const rInput = document.getElementById("m-rear-file-input");
        if (rInput && rInput.files && rInput.files[0]) {
            fd.append("rear_photo", rInput.files[0]);
        }
    }

    sess.isSubmitting = true;
    if (btn) {
        btn.disabled = true;
        btn.innerHTML = `<span class="spinner-border"></span> Sending to ITMS`;
    }

    try {
        // Submit via POST /api/orders/${orderNumber}/install/
        let resp = await fetch(`/api/orders/${encodeURIComponent(o.order_number)}/install/`, {
            method: "POST",
            headers: { "X-CSRFToken": getCsrfToken() },
            body: fd,
        });

        // Fallback to /api/itms/orders/${orderNumber}/install/ if needed
        if (resp.status === 404) {
            resp = await fetch(`/api/itms/orders/${encodeURIComponent(o.order_number)}/install/`, {
                method: "POST",
                headers: { "X-CSRFToken": getCsrfToken() },
                body: fd,
            });
        }

        const res = await resp.json();

        if (!res.success) {
            showToastNotification(res.error || "Submission failed.", "error");
            return;
        }

        const simMsg = res.dry_run ? " (practice run, nothing sent)" : "";
        showToastNotification(`Order ${res.order_number || o.order_number} installed and submitted${simMsg}`, "success");
        if (navigator.vibrate) navigator.vibrate([60, 40, 60]);

        const stageBadge = document.getElementById("m-order-stage-badge");
        if (stageBadge) {
            stageBadge.className = "badge badge-green";
            stageBadge.innerText = "Installed";
        }

        // Clean up draft photos from IndexedDB
        if (sess.frontPhotoId) {
            await deleteOutboxItem(sess.frontPhotoId);
            sess.frontPhotoId = null;
        }
        if (sess.rearPhotoId) {
            await deleteOutboxItem(sess.rearPhotoId);
            sess.rearPhotoId = null;
        }

        // Reset form for next order after 2.2s confirmation window
        setTimeout(() => {
            clearSelectedMobileOrder();
            showToastNotification("Ready for the next order.", "info");
        }, 2200);

    } catch (err) {
        console.error("[MobileOrder] Submission error:", err);
        showToastNotification("No connection. The install was not submitted.", "error");
    } finally {
        sess.isSubmitting = false;
        if (btn) {
            btn.disabled = false;
            btn.innerHTML = `<span>Finish and submit to ITMS</span>`;
        }
    }
}

window.handleMobileOrderSearchInput = handleMobileOrderSearchInput;
window.selectMobileOrderAutocomplete = selectMobileOrderAutocomplete;
window.loadMobilePendingOrdersList = loadMobilePendingOrdersList;
window.clearSelectedMobileOrder = clearSelectedMobileOrder;
window.lookupMobileOrder = lookupMobileOrder;
window.saveMobileStep1 = saveMobileStep1;
window.triggerMobileOrderPhoto = triggerMobileOrderPhoto;
window.onMobileOrderPhotoPicked = onMobileOrderPhotoPicked;
window.submitMobileOrderInstall = submitMobileOrderInstall;


if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initMobileCompanion);
} else {
    initMobileCompanion();
}

