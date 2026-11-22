/**
 * ITMS CLOSING SYSTEM - UI UTILITIES & MODAL CONTROLLERS
 * Shared modal, lightbox, toast notification, and DOM text helpers.
 */

function openModal(id) {
    if (id === "modal-link-order") id = "modal-edit-plate";
    const m = document.getElementById(id);
    if (!m) return;
    if (id === "modal-raise-flag") syncFlagReasonChoices();
    m.classList.add("active");
}

/* The flag dialog shows its reasons as radio buttons (approved design). governance.js still fills
   the hidden <select id="flag-reason"> and reads its value; the radios mirror and drive it. */
function syncFlagReasonChoices() {
    const sel = document.getElementById("flag-reason");
    const list = document.getElementById("flag-reason-list");
    if (!sel || !list) return;
    list.querySelectorAll(".flag-reason").forEach(el => el.remove());
    Array.from(sel.options).forEach((opt, i) => {
        const lab = document.createElement("label");
        lab.className = "flag-reason";
        const inp = document.createElement("input");
        inp.type = "radio";
        inp.name = "flag-reason-choice";
        inp.value = opt.value;
        inp.checked = sel.selectedIndex === i;
        inp.addEventListener("change", () => { sel.value = opt.value; sel.dispatchEvent(new Event("change")); });
        const txt = document.createElement("span");
        txt.textContent = opt.textContent;
        lab.appendChild(inp);
        lab.appendChild(txt);
        list.appendChild(lab);
    });
    const chip = document.getElementById("flag-plate-chip");
    if (chip) {
        let t = null;
        try { t = (typeof currentFlagTarget !== "undefined") ? currentFlagTarget : null; } catch (e) { t = null; }
        const plate = t && t.type === "PAIR" ? String(t.label || "").trim() : "";
        chip.textContent = plate;
        chip.style.display = plate ? "" : "none";
    }
}

function closeModal(id) {
    if (id === "modal-link-order") id = "modal-edit-plate";
    const m = document.getElementById(id);
    if (m) m.classList.remove("active");
}

function showTopSubmissionIndicator(text) {
    const pill = document.getElementById("header-submission-indicator");
    const span = document.getElementById("header-submission-text");
    if (span) span.innerText = text;
    if (pill) pill.style.display = "inline-flex";
}

function hideTopSubmissionIndicator() {
    const pill = document.getElementById("header-submission-indicator");
    if (pill) pill.style.display = "none";
}

function reopenSubmissionModal() {
    openModal("modal-submission-progress");
}

function minimizeSubmissionModal() {
    closeModal("modal-submission-progress");
}

function closeSubmissionModal() {
    closeModal("modal-submission-progress");
    hideTopSubmissionIndicator();
}

function openPhotoModal(side) {
    if (!selectedPairDetail) return;
    const img = (side === "front") 
        ? (selectedPairDetail.front || selectedPairDetail.front_image) 
        : (selectedPairDetail.rear || selectedPairDetail.rear_image);
    if (img && img.url) {
        openLightbox(img.url);
    }
}

function openLightbox(url) {
    const img = document.getElementById("lightbox-img");
    if (img) img.src = url;
    openModal("modal-photo-lightbox");
}

function showToast(message, type = "info") {
    const container = document.getElementById("toast-container");
    if (!container) return;
    const toast = document.createElement("div");
    toast.className = `toast toast-${type}`;
    const iconName = { success: "yes", error: "alert", warning: "alert", info: "info" }[type] || "info";
    // No emoji in toasts: strip any that callers still put in their messages.
    const clean = String(message == null ? "" : message)
        .replace(/[✓✔✕✖✗●⏹⏳➜]|\p{Extended_Pictographic}️?/gu, "")
        .replace(/\s{2,}/g, " ").trim();
    toast.innerHTML = icon(iconName);
    const txt = document.createElement("span");
    txt.textContent = clean;
    toast.appendChild(txt);
    container.appendChild(toast);
    setTimeout(() => {
        toast.style.opacity = "0";
        setTimeout(() => toast.remove(), 250);
    }, 3500);
}

function setText(id, text) {
    const el = document.getElementById(id);
    if (el) el.innerText = text;
}

/** A line icon that takes the text colour: icon("review") -> <span class="ico ico-review"></span>. */
function icon(name, extraClass = "") {
    if (!/^[a-z0-9-]+$/.test(name || "")) return "";
    return `<span class="ico ico-${name}${extraClass ? " " + extraClass : ""}" aria-hidden="true"></span>`;
}
window.icon = icon;

function escapeHtml(str) {
    return String(str)
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;")
        .replace(/'/g, "&#039;");
}

/* ==========================================================================
   Mobile Camera Connect & QR Code Modal Controllers
   ========================================================================== */

let currentMobileQr = null;

async function openMobileConnectModal() {
    // If user is already on a mobile device, just redirect them to the mobile companion
    if (/Mobi|Android/i.test(navigator.userAgent)) {
        window.location.href = '/mobile/';
        return;
    }
    openModal("modal-mobile-connect");
    await loadMobileNetworkInfo();
}

async function loadMobileNetworkInfo() {
    try {
        const resp = await fetch("/api/network/info/");
        if (!resp.ok) return;
        const data = await resp.json();

        const input = document.getElementById("mobile-url-input");
        const select = document.getElementById("mobile-ip-select");
        const badge = document.getElementById("mobile-modal-hotspot-badge");

        if (input) input.value = data.primary_url;

        if (badge) {
            if (data.connection_mode === "CLOUD_VPS") {
                badge.className = "badge badge-green";
                badge.textContent = "Cloud server";
            } else if (data.hotspot_detected) {
                badge.className = "badge badge-green";
                badge.textContent = "Laptop hotspot (192.168.137.1)";
            } else {
                badge.className = "badge badge-yellow";
                badge.textContent = "Same Wi-Fi needed";
            }
        }

        const tipElem = document.getElementById("mobile-modal-network-tip");
        const headingElem = document.getElementById("mobile-modal-conn-heading");
        if (tipElem && data.connection_mode === "CLOUD_VPS") {
            if (headingElem) headingElem.textContent = "Works over mobile data";
            tipElem.innerHTML = `
                <ol class="c-steps">
                    <li>The phone and this computer both use <strong>${escapeHtml(data.primary_ip || window.location.host)}</strong> over a secure link.</li>
                    <li>No shared Wi-Fi needed: mobile data or any Wi-Fi works.</li>
                    <li>Scan the code with the phone camera and start taking photos.</li>
                </ol>`;
        }

        if (select && data.candidate_urls) {
            select.innerHTML = data.candidate_urls.map(item => `
                <option value="${escapeHtml(item.url)}" ${item.is_primary ? "selected" : ""}>
                    ${escapeHtml(item.ip)} · ${escapeHtml(item.type)}
                </option>
            `).join("");
        }

        renderMobileQrCode(data.primary_url);
        fetchMobileStats();
    } catch (err) {
        console.error("Failed to load network info:", err);
    }
}

function onMobileIpChanged(selectedUrl) {
    const input = document.getElementById("mobile-url-input");
    if (input) input.value = selectedUrl;
    renderMobileQrCode(selectedUrl);
}

function renderMobileQrCode(url) {
    const container = document.getElementById("mobile-qr-container");
    if (!container) return;

    container.innerHTML = "";
    if (window.QRCode) {
        currentMobileQr = new QRCode(container, {
            text: url,
            width: 156,
            height: 156,
            colorDark: "#000000",
            colorLight: "#ffffff",
            correctLevel: QRCode.CorrectLevel.M
        });
    } else {
        container.innerHTML = `<a href="${escapeHtml(url)}" target="_blank" rel="noopener" class="c-qr-fallback">${escapeHtml(url)}</a>`;
    }
}

function copyMobileUrl() {
    const input = document.getElementById("mobile-url-input");
    const status = document.getElementById("mobile-copy-status");
    if (!input) return;

    if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(input.value).then(() => {
            if (status) {
                status.style.display = "inline";
                setTimeout(() => { status.style.display = "none"; }, 2500);
            }
        }).catch(() => {
            input.select();
            document.execCommand("copy");
        });
    } else {
        input.select();
        document.execCommand("copy");
        if (status) {
            status.style.display = "inline";
            setTimeout(() => { status.style.display = "none"; }, 2500);
        }
    }
}

let mobileStatusPollInterval = null;
let lastKnownPhotosCount = null;

async function pollMobileCompanionStatus() {
    try {
        const resp = await fetch("/api/mobile/status/", { cache: "no-store" });
        if (!resp.ok) return;
        const data = await resp.json();
        if (!data.success) return;

        const devCount = data.active_devices_count || 0;
        const maxDev = data.max_devices_allowed || 2;
        const devices = data.active_devices || [];
        const devNames = devices.map(d => d.device_name || "Phone").join(", ");

        const batchLimit = data.batch_max_photos || 200;
        const batchPhotos = data.total_photos || 0;
        const batchLabel = data.batch_label || "Active Batch";

        // 1. Live Header Mobile Badge Update
        const headerBadge = document.getElementById("header-mobile-badge");
        if (headerBadge) {
            headerBadge.style.background = "";
            headerBadge.style.color = "";
            headerBadge.style.border = "";
            if (devCount > 0) {
                headerBadge.className = "badge badge-green";
                headerBadge.innerHTML = `${icon("phone")} Open on phone (${devCount} of ${maxDev} connected)`;
                headerBadge.title = `Connected: ${devNames}. Click for the phone link.`;
            } else {
                headerBadge.className = "badge";
                headerBadge.innerHTML = `${icon("phone")} Open on phone`;
                headerBadge.title = "No phone connected. Click for the code to scan.";
            }
        }

        // 2. Live Dashboard Panel Elements (Tab 1)
        const dashCounter = document.getElementById("dash-mobile-photos-counter");
        const dashDevPill = document.getElementById("dash-mobile-devices-pill");
        const dashDevNames = document.getElementById("dash-mobile-device-names");

        if (dashDevPill) {
            if (devCount > 0) {
                dashDevPill.className = "badge badge-green";
                dashDevPill.textContent = `${devCount} of ${maxDev} phones connected`;
            } else {
                dashDevPill.className = "badge badge-yellow";
                dashDevPill.textContent = "No phone connected";
            }
        }
        if (dashDevNames) {
            dashDevNames.textContent = devCount > 0 ? `(${devNames})` : `(ready to connect)`;
        }
        if (dashCounter) {
            const pairsCount = Math.floor(batchPhotos / 2);
            dashCounter.textContent = `${batchLabel}: ${batchPhotos} of ${batchLimit} photos (${pairsCount} pairs)`;
        }

        // 4. Live update metrics and notify supervisor on laptop when new phone photos arrive
        if (lastKnownPhotosCount !== null && batchPhotos > lastKnownPhotosCount) {
            const delta = batchPhotos - lastKnownPhotosCount;
            if (typeof fetchStats === "function") {
                void fetchStats();
            }
            if (typeof showToast === "function") {
                showToast(`${delta} new photo${delta > 1 ? "s" : ""} from the phone.`, "success");
            }
        }
        lastKnownPhotosCount = batchPhotos;

        // 3. Live Connect Modal Elements (if open)
        const modalDevBadge = document.getElementById("modal-connected-devices-badge");
        const modalCapBadge = document.getElementById("modal-batch-capacity-badge");
        const modalDevDetail = document.getElementById("modal-connected-devices-detail");

        if (modalDevBadge) {
            modalDevBadge.style.color = "";
            modalDevBadge.textContent = devCount > 0
                ? `${devCount} of ${maxDev} phones connected`
                : "No phone connected";
        }
        if (modalCapBadge) {
            modalCapBadge.textContent = `${batchLabel}: ${batchPhotos} of ${batchLimit} photos`;
        }
        if (modalDevDetail) {
            if (devCount > 0) {
                modalDevDetail.innerHTML = devices.map(d =>
                    `<strong>${escapeHtml(d.device_name)}</strong> · ${escapeHtml(d.client_ip || "Local")} · ${escapeHtml(d.mode)} · online ${d.online_seconds || 0}s`
                ).join("<br>");
            } else {
                modalDevDetail.textContent = "Waiting for a phone to scan the code.";
            }
        }
    } catch (err) {
        // silent
    }
}

async function fetchMobileStats() {
    await pollMobileCompanionStatus();
}

// Start real-time mobile status polling on DOMContentLoaded
document.addEventListener("DOMContentLoaded", () => {
    pollMobileCompanionStatus();
    if (!mobileStatusPollInterval) {
        mobileStatusPollInterval = setInterval(pollMobileCompanionStatus, 2500);
    }
});

/*
 * Image fallbacks used by inline onerror="" attributes. Kept as named functions: inline handlers built
 * inside template literals can't safely nest quotes (a `\'` there becomes a bare quote and breaks the code).
 */
const PHOTO_MISSING_SRC = "data:image/svg+xml;utf8," + encodeURIComponent(
    '<svg xmlns="http://www.w3.org/2000/svg" width="100" height="100" viewBox="0 0 100 100">' +
    '<rect fill="#E6E8E3" width="100" height="100"/>' +
    '<text fill="#5B6067" x="50" y="55" text-anchor="middle" font-size="11" font-family="sans-serif">No photo</text></svg>');

function photoMissingFallback(img) {
    if (!img) return;
    img.onerror = null;
    img.src = PHOTO_MISSING_SRC;
}

function previewUnavailableFallback(img) {
    if (!img) return;
    img.onerror = null;
    const box = img.parentElement;
    if (!box) return;
    box.innerHTML = '<div class="c-preview-missing">' + icon("image") + '<span>No preview</span>' +
        '<span class="sub">Use the link below</span></div>';
}

window.photoMissingFallback = photoMissingFallback;
window.previewUnavailableFallback = previewUnavailableFallback;

