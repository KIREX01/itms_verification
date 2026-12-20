
function updateGlobalBgUploadPill(label, pct, desc) {
    const pill = document.getElementById("global-bg-upload-pill");
    if (!pill) return;
    if (label) {
        const lbl = document.getElementById("global-bg-upload-label");
        if (lbl) lbl.innerText = label;
    }
    if (pct !== undefined && pct !== null) {
        const pEl = document.getElementById("global-bg-upload-pct");
        const fill = document.getElementById("global-bg-upload-fill");
        if (pEl) pEl.innerText = `${pct}%`;
        if (fill) fill.style.width = `${pct}%`;
    }
    if (desc) {
        const dEl = document.getElementById("global-bg-upload-desc");
        if (dEl) dEl.innerText = desc;
    }
    pill.style.display = "block";
}

function hideGlobalBgUploadPill() {
    const pill = document.getElementById("global-bg-upload-pill");
    if (pill) pill.style.display = "none";
}
/**
 * ITMS CLOSING SYSTEM - TAB 3: BATCHES & EVIDENCE PHOTO STREAM
 * Manages full-scale evidence photo viewing, collapsible batch accordion cards,
 * dual-dropzone drag & drop uploads, and batch ingestion pipelines.
 */

function initDropzones() {
    ["front", "rear"].forEach(side => {
        const box = document.getElementById(`dropzone-tab-${side}`);
        if (!box) return;
        box.addEventListener("dragover", (e) => {
            e.preventDefault();
            box.classList.add("dragover");
        });
        box.addEventListener("dragleave", () => {
            box.classList.remove("dragover");
        });
        box.addEventListener("drop", (e) => {
            e.preventDefault();
            box.classList.remove("dragover");
            if (e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files.length > 0) {
                if (side === "front") {
                    tabSelectedFrontFiles = Array.from(e.dataTransfer.files);
                    setText("count-tab-front", `${tabSelectedFrontFiles.length} files selected`);
                } else {
                    tabSelectedRearFiles = Array.from(e.dataTransfer.files);
                    setText("count-tab-rear", `${tabSelectedRearFiles.length} files selected`);
                }
                validateTabUploadSymmetry();
            }
        });
    });
}
window.initDropzones = initDropzones;




/* ---- Small display helpers (batches screen) ---- */
const BATCH_SOURCE_LABELS = {
    WEB: "Uploaded from a computer",
    MOBILE: "Phone",
    CLI: "Folder import",
    API: "Sent by another system",
};

function _batchPlural(n, one, many) {
    const num = Number(n) || 0;
    return `${num} ${num === 1 ? one : (many || one + "s")}`;
}

/** "UFK482K" -> "UFK 482K" (display only). */
function _batchPlateText(plate) {
    const p = String(plate || "").trim().toUpperCase();
    const m = /^([A-Z]{3})(\d{3}[A-Z])$/.exec(p);
    return m ? `${m[1]} ${m[2]}` : p;
}

function _batchPlateChip(plate) {
    return plate ? `<span class="plate">${escapeHtml(_batchPlateText(plate))}</span>` : "";
}

/** "2026-11-23 01:15:00" -> "01:15", or "22 Nov, 23:23" when the date matters. */
function _batchTime(stamp, showDate) {
    const s = String(stamp || "");
    const m = /^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})/.exec(s);
    if (!m) return s;
    if (!showDate) return `${m[4]}:${m[5]}`;
    const months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
    return `${Number(m[3])} ${months[Number(m[2]) - 1] || m[2]}, ${m[4]}:${m[5]}`;
}

function _syncBatchViewButtons() {
    const isGrid = currentBatchViewMode === "grid";
    const bLarge = document.getElementById("btn-density-large");
    const bGrid = document.getElementById("btn-density-grid");
    if (bLarge) {
        bLarge.classList.toggle("active", !isGrid);
        bLarge.setAttribute("aria-pressed", isGrid ? "false" : "true");
    }
    if (bGrid) {
        bGrid.classList.toggle("active", isGrid);
        bGrid.setAttribute("aria-pressed", isGrid ? "true" : "false");
    }
}

function _batchToggleLabel(isExp, count) {
    return isExp
        ? `${icon("chevron-up")}<span>Hide photos</span>`
        : `${icon("chevron-down")}<span>Show photos <span class="tnum">(${Number(count) || 0})</span></span>`;
}

async function fetchBatchesList(shiftDate = null) {
    const container = document.getElementById("batches-stream-container");
    const countBadge = document.getElementById("batches-count-badge");
    try {
        const isAll = false;  // always one working day (v1.3.2)
        const currentShiftDate = shiftDate || (window.activeShiftDateInfo && (window.activeShiftDateInfo.date || window.activeShiftDateInfo.suffix)) || "";
        let url = isAll ? "/api/batches/?scope=ALL" : "/api/batches/?scope=SHIFT";
        if (!isAll && currentShiftDate && currentShiftDate !== "ALL") {
            url += `&date=${encodeURIComponent(currentShiftDate)}`;
        }
        const res = await fetch(url);
        const data = await res.json();
        if (data.success && data.batches) {
            batchesData = data.batches;
            const photoTotal = batchesData.reduce((sum, b) => sum + (Number(b.ingested_count) || 0), 0);
            lastBatchesCountSummary = batchesData.length
                ? `${_batchPlural(batchesData.length, "batch", "batches")}, ${_batchPlural(photoTotal, "photo")} on this day`
                : "No photos on this day yet";
            if (countBadge && currentBatchesMode === "batches") {
                countBadge.innerText = lastBatchesCountSummary;
            }

            if (batchesData.length === 0) {
                if (container) {
                    container.innerHTML = `
                        <div class="bt-empty">
                            <span class="bt-empty-icon">${icon("camera", "ico-lg")}</span>
                            <h2>No photos on this day yet</h2>
                            <p class="muted">Each upload or phone session becomes a batch here. Front and rear photos are paired and their plates are read for you.</p>
                            <div class="c-actions">
                                <button type="button" class="c-btn" onclick="openMobileConnectModal()">${icon("phone")} Take photos with a phone</button>
                                <button type="button" class="c-btn" onclick="openBatchUploadModal()">${icon("upload")} Upload photos</button>
                            </div>
                        </div>
                    `;
                }
                return;
            }

            // Auto-expand first batch if set is empty
            if (expandedBatches.size === 0 && batchesData.length > 0) {
                expandedBatches.add(batchesData[0].batch_id);
            }

            renderBatchesStream();

            // Load details for any currently expanded batches
            expandedBatches.forEach(bId => {
                loadBatchDetailsAndRender(bId);
            });
        }
    } catch (err) {
        console.warn("Batches list fetch error:", err);
        if (container && !batchesData.length) {
            container.innerHTML = `
                <div class="bt-empty">
                    <h2>Could not load the batches</h2>
                    <p class="muted">Check the connection, then try again.</p>
                    <button type="button" class="c-btn" onclick="fetchBatchesList()">${icon("refresh")} Try again</button>
                </div>`;
        }
    }
}

function filterBatchesStream() {
    const input = document.getElementById("batch-search-input");
    batchSearchQuery = (input ? input.value : "").trim().toLowerCase();
    renderBatchesStream();
}

let currentBatchViewMode = (function() {
    try {
        return localStorage.getItem("itms_batch_view_mode") || "large";
    } catch (_) {
        return "large";
    }
})();

function setBatchViewMode(mode) {
    currentBatchViewMode = mode;
    try {
        localStorage.setItem("itms_batch_view_mode", mode);
    } catch (_) {}

    _syncBatchViewButtons();

    document.querySelectorAll(".batch-full-photos-grid").forEach(el => {
        el.classList.toggle("view-grid", mode === "grid");
    });
}

function toggleInCardZoom(imageId, event) {
    if (event) {
        event.stopPropagation();
    }
    const wrap = document.getElementById(`photo-wrap-${imageId}`);
    if (!wrap) return;
    const isMagnified = wrap.classList.toggle("is-magnified");
    // The grid shows the small preview; zooming in loads the original for the detail.
    const photo = wrap.querySelector("img.bt-img");
    if (isMagnified && photo && photo.dataset.fullUrl && !photo.dataset.triedFull) {
        photo.dataset.triedFull = "1";
        photo.src = photo.dataset.fullUrl;
    }
    const btn = document.getElementById(`photo-zoom-btn-${imageId}`);
    if (btn) {
        btn.innerHTML = `${icon("zoom")}<span>${isMagnified ? "Zoom out" : "Zoom in"}</span>`;
        btn.setAttribute("aria-pressed", isMagnified ? "true" : "false");
    }
}

function renderBatchesStream() {
    const container = document.getElementById("batches-stream-container");
    if (!container) return;
    _syncBatchViewButtons();

    const filtered = batchesData.filter(b => {
        if (!batchSearchQuery) return true;
        const bId = (b.batch_id || "").toLowerCase();
        const label = (b.source_label || "").toLowerCase();
        const src = (b.source_type || "").toLowerCase();
        return bId.includes(batchSearchQuery) || label.includes(batchSearchQuery) || src.includes(batchSearchQuery);
    });

    if (filtered.length === 0) {
        container.innerHTML = `
            <div class="bt-empty">
                <span class="bt-empty-icon">${icon("search", "ico-lg")}</span>
                <h2>No batch matches "${escapeHtml(batchSearchQuery)}"</h2>
                <p class="muted">Try part of the batch ID, or a word from its name.</p>
            </div>
        `;
        return;
    }

    container.innerHTML = filtered.map(b => {
        const isExp = expandedBatches.has(b.batch_id);
        const id = escapeHtml(b.batch_id);
        const source = BATCH_SOURCE_LABELS[String(b.source_type || "").toUpperCase()] || (b.source_type || "Upload");
        const when = _batchTime(b.created_at, !b.is_today);
        const dayTag = b.is_latest
            ? `<span class="bt-tag" title="The newest batch">Latest</span>`
            : (b.is_today ? "" : `<span class="bt-tag" title="Made on an earlier day">From ${escapeHtml(_batchTime(b.created_at, true).split(",")[0])}</span>`);
        const dup = Number(b.duplicate_count) || 0;
        const failed = Number(b.failed_count) || 0;
        const counts = [`${_batchPlural(b.total_files, "photo")} sent`, `${Number(b.ingested_count) || 0} added`];
        if (dup > 0) counts.push(`${dup} already uploaded, skipped`);
        const failedHtml = failed > 0 ? `<span class="bad">, ${failed} failed</span>` : "";
        const rawLabel = String(b.source_label || "").trim();
        const labelRepeatsSource = rawLabel.toLowerCase().startsWith(String(source).toLowerCase());
        // "Phone" + "Phone, line 2" would repeat itself: show the label alone then.
        const howText = rawLabel ? (labelRepeatsSource ? rawLabel : `${source}, ${rawLabel}`) : source;

        return `
            <div class="bt-batch ${isExp ? "is-expanded" : ""}" id="batch-stream-${id}">
                <div class="bt-batch-head" onclick="toggleBatchAccordion('${id}')">
                    <span class="bt-chevron" id="batch-chevron-${id}" aria-hidden="true">${icon(isExp ? "chevron-down" : "chevron-right")}</span>
                    <div class="bt-batch-title">
                        <span class="bt-batch-id">${id}</span>
                        ${dayTag}
                        <span class="bt-batch-how muted">${escapeHtml(howText)}, ${escapeHtml(when)}</span>
                    </div>
                    <span class="bt-batch-counts tnum">${counts.join(", ")}${failedHtml}</span>
                    <button type="button" class="c-btn sm bt-toggle" id="batch-toggle-btn-${id}" aria-expanded="${isExp ? "true" : "false"}" aria-controls="batch-body-${id}" onclick="event.stopPropagation(); toggleBatchAccordion('${id}')">
                        ${_batchToggleLabel(isExp, b.ingested_count)}
                    </button>
                </div>
                <div class="bt-batch-body" id="batch-body-${id}" style="display:${isExp ? "block" : "none"};">
                    <div id="batch-photos-${id}">
                        <div class="bt-note muted">Loading photos...</div>
                    </div>
                </div>
            </div>
        `;
    }).join("");
}

async function toggleBatchAccordion(batchId) {
    const isExp = expandedBatches.has(batchId);
    if (isExp) {
        expandedBatches.delete(batchId);
    } else {
        expandedBatches.add(batchId);
    }

    const card = document.getElementById(`batch-stream-${batchId}`);
    const body = document.getElementById(`batch-body-${batchId}`);
    const chevron = document.getElementById(`batch-chevron-${batchId}`);
    const toggleBtn = document.getElementById(`batch-toggle-btn-${batchId}`);

    if (card) card.classList.toggle("is-expanded", !isExp);
    if (chevron) chevron.innerHTML = icon(!isExp ? "chevron-down" : "chevron-right");
    if (toggleBtn) toggleBtn.setAttribute("aria-expanded", !isExp ? "true" : "false");

    if (isExp) {
        if (body) body.style.display = "none";
        const bInfo = batchesData.find(b => b.batch_id === batchId);
        if (toggleBtn) toggleBtn.innerHTML = _batchToggleLabel(false, bInfo ? bInfo.ingested_count : 0);
    } else {
        if (body) body.style.display = "block";
        if (toggleBtn) toggleBtn.innerHTML = _batchToggleLabel(true);
        await loadBatchDetailsAndRender(batchId);
    }
}

function expandAllBatches() {
    batchesData.forEach(b => expandedBatches.add(b.batch_id));
    renderBatchesStream();
    batchesData.forEach(b => loadBatchDetailsAndRender(b.batch_id));
}

function collapseAllBatches() {
    expandedBatches.clear();
    renderBatchesStream();
}

async function loadBatchDetailsAndRender(batchId) {
    const container = document.getElementById(`batch-photos-${batchId}`);
    if (!container) return;

    if (batchDetailsCache[batchId]) {
        renderFullScaleBatchPhotos(batchId, batchDetailsCache[batchId]);
        return;
    }

    try {
        const res = await fetch(`/api/batches/${encodeURIComponent(batchId)}/`);
        const data = await res.json();
        if (data.success && data.images) {
            batchDetailsCache[batchId] = data.images;
            renderFullScaleBatchPhotos(batchId, data.images);
        } else {
            container.innerHTML = `<div class="bt-note muted">No photos found in this batch.</div>`;
        }
    } catch (err) {
        console.warn(`Failed loading batch ${batchId}:`, err);
        container.innerHTML = `<div class="bt-note bad">Could not load the photos. Refresh to try again.</div>`;
    }
}

function _batchSideLabel(orientation) {
    const o = String(orientation || "").toUpperCase();
    return o === "FRONT" ? "Front" : (o === "REAR" ? "Rear" : "Side not known");
}

function renderFullScaleBatchPhotos(batchId, images) {
    const container = document.getElementById(`batch-photos-${batchId}`);
    if (!container) return;

    if (!images || images.length === 0) {
        container.innerHTML = `<div class="bt-note muted">This batch has no photos.</div>`;
        return;
    }

    const gridClass = currentBatchViewMode === "grid" ? "batch-full-photos-grid bt-grid view-grid" : "batch-full-photos-grid bt-grid";
    const paired = images.filter(img => img.pair).length;
    const unread = images.filter(img => !img.detected_plate).length;
    const bId = escapeHtml(batchId);
    const readText = unread ? `, <span class="bad">${unread} without a plate read</span>` : ", all plates read";

    container.innerHTML = `
        <div class="bt-photos-head">
            <span class="tnum"><strong>${_batchPlural(images.length, "photo")}</strong>, ${paired} in pairs${readText}</span>
            <span class="muted bt-hint">Zoom in on a photo to check the plate.</span>
        </div>
        <div class="${gridClass}" id="batch-grid-${bId}">
            ${images.map(img => {
                const imgId = escapeHtml(img.id);
                const side = _batchSideLabel(img.orientation);
                const conf = (img.ocr_confidence !== null && img.ocr_confidence !== undefined)
                    ? `<span class="muted tnum" title="How sure the plate reader is">${img.ocr_confidence}% sure</span>` : "";
                const plateRow = img.detected_plate
                    ? `<div class="bt-plate-row">${_batchPlateChip(img.detected_plate)}${conf}</div>`
                    : `<div class="bt-plate-row"><span class="bad">No plate read</span></div>`;

                let pairHtml;
                if (img.pair) {
                    const p = img.pair;
                    const otherPlate = (p.detected_plate && p.detected_plate !== img.detected_plate)
                        ? `, pair plate ${escapeHtml(_batchPlateText(p.detected_plate))}` : "";
                    pairHtml = `
                    <div class="bt-pair">
                        <div class="bt-pair-text">
                            <span>Pair ${p.pair_id}, ${escapeHtml(_batchSideLabel(p.role).toLowerCase())} photo</span>
                            <span class="muted">${p.order_number ? `Order ${escapeHtml(p.order_number)}` : "No order linked yet"}${otherPlate}</span>
                        </div>
                        <div class="bt-pair-actions">
                            <button type="button" class="c-btn sm" onclick="event.stopPropagation(); quickLinkFromBatch(${p.pair_id}, '${escapeHtml(p.detected_plate || '')}')" title="Link this pair to an ITMS order">
                                ${icon("link")}<span>${p.order_number ? "Change order" : "Link order"}</span>
                            </button>
                            <button type="button" class="c-btn sm" onclick="jumpToPairInQueue(${p.pair_id})" title="Open this pair on the Review screen">
                                ${icon("review")}<span>Open in review</span>
                            </button>
                        </div>
                    </div>`;
                } else {
                    pairHtml = `
                    <div class="bt-pair is-single">
                        <div class="bt-pair-text">
                            <span>Not in a pair yet</span>
                            <span class="muted">Make a pair from this photo and link it to an order.</span>
                        </div>
                        <div class="bt-pair-actions">
                            <button type="button" class="c-btn sm" onclick="event.stopPropagation(); quickPairAndLinkUnassignedPhoto('${imgId}', '${escapeHtml(img.orientation || 'FRONT')}', '${escapeHtml(img.detected_plate || '')}')">
                                ${icon("link")}<span>Pair and link order</span>
                            </button>
                        </div>
                    </div>`;
                }

                const taken = img.captured_at ? `taken ${escapeHtml(_batchTime(img.captured_at, false))}` : "no time on photo";

                return `
                    <figure class="bt-photo" id="photo-card-${imgId}">
                        <div class="bt-frame" id="photo-wrap-${imgId}">
                            <div class="bt-scroll"><img class="bt-img" src="${escapeHtml(img.preview_url || img.url)}" data-full-url="${escapeHtml(img.url || "")}" alt="${escapeHtml(side)} photo ${escapeHtml(img.file_name)}" loading="lazy" decoding="async" onerror="photoPreviewFallback(this)"></div>
                            <span class="bt-side">${escapeHtml(side)}</span>
                            <div class="bt-tools">
                                <button type="button" class="bt-tool" id="photo-zoom-btn-${imgId}" onclick="toggleInCardZoom('${imgId}', event)" aria-pressed="false" title="Zoom in on this photo">
                                    ${icon("zoom")}<span>Zoom in</span>
                                </button>
                                <button type="button" class="bt-tool" onclick="openLightbox('${escapeHtml(img.url)}'); event.stopPropagation();" title="Open the photo full screen">
                                    ${icon("view")}<span>Full screen</span>
                                </button>
                            </div>
                        </div>
                        <figcaption class="bt-cap">
                            ${plateRow}
                            ${pairHtml}
                            <div class="bt-meta muted tnum">
                                <span class="bt-file" title="${escapeHtml(img.file_name)}">${escapeHtml(img.file_name)}</span>
                                <span>${img.file_size_kb} KB, ${taken}</span>
                                <span title="Photo ID">ID ${escapeHtml(img.id ? String(img.id).slice(0, 8) : '')}</span>
                            </div>
                            <div class="bt-photo-actions">
                                <button type="button" class="c-btn sm ghost" onclick="openReplaceBatchImageModal('${imgId}', '${bId}', '${escapeHtml(img.orientation || 'FRONT')}', '${escapeHtml(img.file_name)}')" title="Swap this photo for a new upload or another photo">
                                    ${icon("swap")}<span>Replace photo</span>
                                </button>
                            </div>
                        </figcaption>
                    </figure>
                `;
            }).join("")}
        </div>
    `;
}

let lastIngestedBatchId = null;
let activeIngestXHR = null;
let activeIngestPollInterval = null;
let isBatchIngesting = false;

function openBatchUploadModal() {
    if (isBatchIngesting) {
        // One batch at a time: show the batch that is still uploading or being read.
        openModal("modal-batch-upload");
        showToast("The last batch is still being processed. You can upload again when it is done.", "info");
        return;
    }
    tabSelectedFrontFiles = [];
    tabSelectedRearFiles = [];
    setText("count-tab-front", "0 files selected");
    setText("count-tab-rear", "0 files selected");
    const labelInput = document.getElementById("batch-upload-label");
    if (labelInput) labelInput.value = "";
    const warn = document.getElementById("tab-symmetry-warning");
    if (warn) warn.style.display = "none";

    // Reset views
    const formView = document.getElementById("batch-upload-form-view");
    const progressView = document.getElementById("batch-upload-progress-view");
    const formActions = document.getElementById("batch-footer-form-actions");
    const progressActions = document.getElementById("batch-footer-progress-actions");
    if (formView) formView.style.display = "flex";
    if (progressView) progressView.style.display = "none";
    if (formActions) formActions.style.display = "flex";
    if (progressActions) progressActions.style.display = "none";

    // Reset stepper
    setStepStatus(1, "active", "Waiting", "clock");
    setText("ingest-step-1-desc", "Sending the photos to CLOSE.");
    setStepStatus(2, "", "Waiting", "clock");
    setText("ingest-step-2-desc", "Saving the photos and skipping any already uploaded.");
    setStepStatus(3, "", "Waiting", "clock");
    setText("ingest-step-3-desc", "Reading the plate on each photo.");
    setStepStatus(4, "", "Waiting", "clock");
    setText("ingest-step-4-desc", "Putting front and rear photos together and finding their orders.");

    // Reset progress bar
    setIngestProgress(0, "Ready to upload.");
    const sumCard = document.getElementById("ingest-summary-card");
    if (sumCard) sumCard.style.display = "none";

    const titleBadge = document.getElementById("batch-upload-status-badge");
    if (titleBadge) {
        titleBadge.innerText = "Front and rear";
        titleBadge.className = "badge badge-yellow";
    }

    const btnUp = document.getElementById("btn-submit-tab-upload");
    if (btnUp) btnUp.disabled = false;
    openModal("modal-batch-upload");
}

function closeBatchUploadModal() {
    if (isBatchIngesting) {
        const leave = confirm("Photos are still uploading.\nKeep the upload going in the background?");
        if (leave) {
            minimizeBatchUploadModal();
        }
        return;
    }
    if (activeIngestPollInterval) {
        clearInterval(activeIngestPollInterval);
        activeIngestPollInterval = null;
    }
    closeModal("modal-batch-upload");
}

function minimizeBatchUploadModal() {
    closeModal("modal-batch-upload");
    if (isBatchIngesting) {
        updateGlobalBgUploadPill("Uploading photos", 35, "Sending and pairing photos");
    }
    showToast("The upload carries on in the background.", "info");
    startPipelinePolling();
}

function jumpToPairInQueue(pairId) {
    switchNavTab(4);
    setTimeout(() => {
        selectPair(pairId);
    }, 150);
}

async function quickLinkFromBatch(pairId, detectedPlate) {
    if (typeof window.openUnifiedLinkModal === "function") {
        await window.openUnifiedLinkModal(pairId, detectedPlate);
    } else if (typeof openUnifiedLinkModal === "function") {
        await openUnifiedLinkModal(pairId, detectedPlate);
    } else {
        if (typeof switchNavTab === "function") switchNavTab(4);
        if (typeof selectPair === "function") selectPair(pairId);
    }
}
window.quickLinkFromBatch = quickLinkFromBatch;

async function quickPairAndLinkUnassignedPhoto(imageId, orientation, detectedPlate) {
    if (!imageId) return;
    try {
        if (typeof showToast === "function") showToast("Making a pair from this photo...", "info");
        const body = new URLSearchParams();
        body.append("image_id", imageId);

        const res = await fetch("/api/pairs/create/", {
            method: "POST",
            headers: { "Content-Type": "application/x-www-form-urlencoded" },
            body: body.toString()
        });
        const data = await res.json();
        if (data.success && data.pair_id) {
            if (typeof showToast === "function") {
                showToast(`Pair ${data.pair_id} made. Choose its order.`, "success");
            }
            if (typeof fetchStats === "function") fetchStats();
            await quickLinkFromBatch(data.pair_id, data.detected_plate || detectedPlate);
        } else {
            if (typeof showToast === "function") showToast(data.error || "Could not make a pair from this photo", "error");
        }
    } catch (err) {
        if (typeof showToast === "function") showToast("Error: " + err, "error");
    }
}
window.quickPairAndLinkUnassignedPhoto = quickPairAndLinkUnassignedPhoto;

function jumpToNewBatchInQueue() {
    closeModal("modal-batch-upload");
    switchNavTab(4);
    setTimeout(() => {
        const select = document.getElementById("queue-batch-select");
        if (select) {
            select.value = "LATEST";
            setQueueBatchFilter("LATEST");
        }
        fetchPairs();
    }, 150);
}

function jumpToBatchPhotos() {
    closeModal("modal-batch-upload");
    switchNavTab(3);
    if (lastIngestedBatchId) {
        expandedBatches.add(lastIngestedBatchId);
        renderBatchesStream();
        loadBatchDetailsAndRender(lastIngestedBatchId);
    }
}

function handleTabFileSelect(side) {
    const input = document.getElementById(`input-tab-${side}`);
    if (side === "front") {
        tabSelectedFrontFiles = Array.from(input.files);
        setText("count-tab-front", `${tabSelectedFrontFiles.length} files selected`);
    } else {
        tabSelectedRearFiles = Array.from(input.files);
        setText("count-tab-rear", `${tabSelectedRearFiles.length} files selected`);
    }
    validateTabUploadSymmetry();
}

function validateTabUploadSymmetry() {
    const fCount = tabSelectedFrontFiles.length;
    const rCount = tabSelectedRearFiles.length;
    const banner = document.getElementById("tab-symmetry-warning");
    if (!banner) return;

    if (fCount > 0 && rCount > 0) {
        banner.style.display = "flex";
        if (fCount === rCount) {
            banner.style.backgroundColor = "var(--c-line-soft, #ECEEE9)";
            banner.style.color = "var(--c-ink, #16181B)";
            banner.innerText = `${fCount} front and ${rCount} rear photos. Every front has a rear.`;
        } else {
            banner.style.backgroundColor = "var(--c-line-soft, #ECEEE9)";
            banner.style.color = "var(--c-bad, #B42318)";
            const diff = Math.abs(fCount - rCount);
            const missing = fCount > rCount ? "Rear" : "Front";
            banner.innerText = `${fCount} front and ${rCount} rear photos: ${diff} ${missing.toLowerCase()} photo${diff === 1 ? "" : "s"} missing.`;
        }
    } else {
        banner.style.display = "none";
    }
}

function setIngestProgress(pct, statusText) {
    const bar = document.getElementById("ingest-progress-bar-fill");
    if (bar) bar.style.width = `${Math.min(100, Math.max(0, pct))}%`;
    setText("ingest-progress-percent", `${pct}%`);
    if (statusText) setText("ingest-status-text", statusText);
    // Keep the background pill on the same percentage (it shows while the dialog is closed).
    const p = Math.min(100, Math.max(0, Number(pct) || 0));
    const pEl = document.getElementById("global-bg-upload-pct");
    const fill = document.getElementById("global-bg-upload-fill");
    const lbl = document.getElementById("global-bg-upload-label");
    const dEl = document.getElementById("global-bg-upload-desc");
    if (pEl) pEl.innerText = `${p}%`;
    if (fill) fill.style.width = `${p}%`;
    if (lbl) lbl.innerText = p >= 100 ? "Upload done" : (p < 45 ? "Uploading photos" : "Reading and matching plates");
    if (dEl && statusText) dEl.innerText = statusText;
}

function setStepStatus(stepNum, status, badgeText, iconName) {
    const card = document.getElementById(`ingest-step-${stepNum}`);
    const badge = document.getElementById(`ingest-step-${stepNum}-badge`);
    const iconElem = document.getElementById(`ingest-step-${stepNum}-icon`);
    if (card) {
        card.className = `ingest-step-card ${status}`;
    }
    if (badge) {
        badge.innerText = badgeText;
        if (status === "completed") {
            badge.className = "badge badge-green";
        } else if (status === "active") {
            badge.className = "badge badge-yellow";
        } else if (status === "failed") {
            badge.className = "badge badge-red";
        } else {
            badge.className = "badge badge-secondary";
        }
    }
    if (iconElem && iconName) {
        iconElem.innerHTML = (typeof window.icon === "function") ? window.icon(iconName) : "";
    }
}

/**
 * Compresses large high-resolution photos before multipart XHR upload.
 * Reduces 10MB-20MB phone camera photos to ~350KB-500KB Full HD (~1920px).
 */
async function compressImageForUpload(file, maxDimension = 1920, quality = 0.85) {
    if (!file || !file.type || !file.type.startsWith("image/")) {
        return file;
    }
    if (file.size < 450 * 1024) {
        return file;
    }
    if (typeof createImageBitmap === "function") {
        try {
            const bmp = await createImageBitmap(file);
            let w = bmp.width, h = bmp.height;
            if (w > maxDimension || h > maxDimension) {
                if (w > h) { h = Math.round((h * maxDimension) / w); w = maxDimension; }
                else { w = Math.round((w * maxDimension) / h); h = maxDimension; }
            }
            const canvas = document.createElement("canvas");
            canvas.width = w; canvas.height = h;
            canvas.getContext("2d").drawImage(bmp, 0, 0, w, h);
            if (typeof bmp.close === "function") bmp.close();
            const blob = await new Promise(r => canvas.toBlob(r, "image/jpeg", quality));
            canvas.width = canvas.height = 0;
            if (blob && blob.size < file.size) {
                return new File([blob], file.name.replace(/\.[^.]+$/, ".jpg"), { type: "image/jpeg", lastModified: file.lastModified || Date.now() });
            }
            return file;
        } catch (err) { /* fall back to the older path below */ }
    }
    return new Promise((resolve) => {
        const img = new Image();
        const reader = new FileReader();
        reader.onload = (e) => {
            img.onload = () => {
                let w = img.width;
                let h = img.height;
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
                ctx.drawImage(img, 0, 0, w, h);
                canvas.toBlob(
                    (blob) => {
                        if (blob && blob.size < file.size) {
                            const compressed = new File([blob], file.name.replace(/\.[^.]+$/, ".jpg"), {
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
            };
            img.onerror = () => resolve(file);
            img.src = e.target.result;
        };
        reader.onerror = () => resolve(file);
        reader.readAsDataURL(file);
    });
}

async function submitTabBatchUpload() {
    if (isBatchIngesting) return;  // a second tap must never start a second batch
    const total = tabSelectedFrontFiles.length + tabSelectedRearFiles.length;
    if (total === 0) {
        showToast("Choose the photos to upload first", "error");
        return;
    }
    isBatchIngesting = true;
    const btnUp = document.getElementById("btn-submit-tab-upload");
    if (btnUp) btnUp.disabled = true;

    const formData = new FormData();
    const labelInput = document.getElementById("batch-upload-label");
    const labelText = (labelInput ? labelInput.value.trim() : "") || "Web Console Upload";
    formData.append("batch_label", labelText);

    // Transition view to progress view
    const formView = document.getElementById("batch-upload-form-view");
    const progressView = document.getElementById("batch-upload-progress-view");
    const formActions = document.getElementById("batch-footer-form-actions");
    const progressActions = document.getElementById("batch-footer-progress-actions");

    if (formView) formView.style.display = "none";
    if (progressView) progressView.style.display = "flex";
    if (formActions) formActions.style.display = "none";
    if (progressActions) progressActions.style.display = "flex";

    const btnBg = document.getElementById("btn-ingest-background");
    if (btnBg) btnBg.style.display = "inline-flex";
    const btnQueue = document.getElementById("btn-ingest-open-queue");
    if (btnQueue) btnQueue.style.display = "none";
    const btnPhotos = document.getElementById("btn-ingest-view-photos");
    if (btnPhotos) btnPhotos.style.display = "none";
    const btnDone = document.getElementById("btn-ingest-done");
    if (btnDone) btnDone.style.display = "none";

    setText("ingest-batch-id", "Creating batch...");
    setText("ingest-total-photos", `${total} photos chosen`);
    setIngestProgress(2, "Starting the upload...");
    setStepStatus(1, "active", "Preparing", "refresh");

    // Shrink photos one at a time (all at once froze phones), showing a count as it goes.
    const prepared = [...tabSelectedFrontFiles.map(f => ["front_photos", f]), ...tabSelectedRearFiles.map(f => ["rear_photos", f])];
    for (let k = 0; k < prepared.length; k++) {
        const [field, file] = prepared[k];
        const pct = Math.round(((k + 1) / prepared.length) * 10);
        setIngestProgress(pct, `Preparing photos: ${k + 1} of ${prepared.length}`);
        setText("ingest-step-1-desc", `Preparing ${k + 1} of ${prepared.length} photos for sending.`);
        formData.append(field, await compressImageForUpload(file));
        await new Promise(r => setTimeout(r, 0));  // let the screen update between photos
    }
    // Reading and matching run in the pipeline started below, so the server answers right after saving.
    formData.append("defer_processing", "1");
    setStepStatus(1, "active", "Uploading", "refresh");

    const xhr = new XMLHttpRequest();
    activeIngestXHR = xhr;

    xhr.upload.onprogress = (e) => {
        if (e.lengthComputable && e.total > 0) {
            const rawPct = Math.round((e.loaded / e.total) * 100);
            const scaledPct = 10 + Math.round(rawPct * 0.28); // 10% to 38%: preparing takes 0% to 10%
            const loadedMB = (e.loaded / (1024 * 1024)).toFixed(1);
            const totalMB = (e.total / (1024 * 1024)).toFixed(1);
            setIngestProgress(scaledPct, `Uploading photos: ${loadedMB} of ${totalMB} MB (${rawPct}%)`);
            setText("ingest-step-1-desc", `Sent ${loadedMB} of ${totalMB} MB (${rawPct}%).`);
            updateGlobalBgUploadPill(`Uploading photos (${rawPct}%)`, scaledPct, `${loadedMB} of ${totalMB} MB sent`);
        }
    };

    function _handleUploadSuccess(data) {
        lastIngestedBatchId = data.batch_id;
        setText("ingest-batch-id", data.batch_id);
        setText("ingest-total-photos", `${data.ingested_count || total} photos added`);

        // Step 1: Upload Complete
        setStepStatus(1, "completed", "Uploaded", "yes");
        setText("ingest-step-1-desc", `Sent ${total} photos.`);

        // Step 2: Vault Cryptographic Storage & Deduplication
        setStepStatus(2, "completed", "Saved", "yes");
        const dupes = Number(data.duplicate_count || 0);
        setText("ingest-step-2-desc", `Saved ${data.ingested_count} photos${dupes ? `, skipped ${dupes} already uploaded` : ""}.`);

        // Immediately refresh Review Queue so operator sees pairs & photos instantly!
        if (typeof fetchPairs === "function") void fetchPairs();
        if (typeof fetchBatchesList === "function") void fetchBatchesList();
        if (typeof fetchStats === "function") void fetchStats();
        updateGlobalBgUploadPill("Photos saved", 45, "Reading plates");
        setIngestProgress(40, "Photos saved. Reading plates...");

        // Clear file selections in memory
        tabSelectedFrontFiles = [];
        tabSelectedRearFiles = [];
        setText("count-tab-front", "0 files selected");
        setText("count-tab-rear", "0 files selected");
        batchDetailsCache = {};
        expandedBatches.add(data.batch_id);

        // Step 3 & 4: Start background pipeline with batch ID
        void startIngestionPipelineTracking(data.batch_id, data);
    }

    xhr.onload = () => {
        if (xhr.status < 200 || xhr.status >= 300) {
            handleIngestError(`Server HTTP error ${xhr.status}: ${xhr.statusText}`);
            return;
        }
        try {
            const data = JSON.parse(xhr.responseText);
            if (!data.success) {
                handleIngestError(data.error || "The upload did not go through.");
                return;
            }
            _handleUploadSuccess(data);
        } catch (err) {
            handleIngestError("Invalid server response: " + err);
        }
    };

    xhr.onerror = () => {
        handleIngestError("The connection dropped during the upload.");
    };

    xhr.open("POST", "/api/upload/");
    xhr.setRequestHeader("X-Requested-With", "XMLHttpRequest");
    const csrfToken = document.querySelector('meta[name="csrf-token"]')?.content
        || (document.cookie.split('; ').find(row => row.startsWith('csrftoken='))?.split('=')[1] || '');
    if (csrfToken) {
        xhr.setRequestHeader("X-CSRFToken", csrfToken);
        formData.append("csrfmiddlewaretoken", csrfToken);
    }
    xhr.send(formData);
}

function handleIngestError(errorMsg) {
    isBatchIngesting = false;
    const btnUp = document.getElementById("btn-submit-tab-upload");
    if (btnUp) btnUp.disabled = false;
    setStepStatus(1, "failed", "Failed", "no");
    setIngestProgress(0, `Error: ${errorMsg}`);
    showToast(errorMsg, "error");
    appendConsoleLog(`Upload error: ${errorMsg}`, "error");

    const btnBg = document.getElementById("btn-ingest-background");
    if (btnBg) btnBg.style.display = "none";
    const btnDone = document.getElementById("btn-ingest-done");
    if (btnDone) {
        btnDone.style.display = "inline-flex";
        btnDone.innerText = "Close";
    }
}

async function _finalizePipelineTracking(batchId, batchData) {
    if (activeIngestPollInterval) {
        clearInterval(activeIngestPollInterval);
        activeIngestPollInterval = null;
    }
    isBatchIngesting = false;

    setStepStatus(3, "completed", "Done", "yes");
    setStepStatus(4, "completed", "Paired", "yes");
    setText("ingest-step-3-desc", "Plates read.");
    setText("ingest-step-4-desc", "Front and rear photos put together and matched to orders.");
    setIngestProgress(100, "Done. The pairs are ready to review.");

    const titleBadge = document.getElementById("batch-upload-status-badge");
    if (titleBadge) {
        titleBadge.innerText = "Done";
        titleBadge.className = "badge badge-green";
    }

    const sumCard = document.getElementById("ingest-summary-card");
    if (sumCard) {
        sumCard.style.display = "flex";
        setText("ingest-sum-ingested", batchData.ingested_count || batchData.total_files || 0);
        setText("ingest-sum-duplicates", batchData.duplicate_count || 0);
        setText("ingest-sum-pairs", "Loading...");
    }

    try {
        const bRes = await fetch(`/api/batches/${encodeURIComponent(batchId)}/`);
        const bData = await bRes.json();
        if (bData.images) {
            const pairedImages = bData.images.filter(img => img.pair);
            const numPairs = Math.round(pairedImages.length / 2);
            setText("ingest-sum-pairs", numPairs > 0 ? numPairs : "0");
        }
    } catch (e) {
        setText("ingest-sum-pairs", "Ready");
    }

    const btnBg = document.getElementById("btn-ingest-background");
    if (btnBg) btnBg.style.display = "none";
    const btnQueue = document.getElementById("btn-ingest-open-queue");
    if (btnQueue) btnQueue.style.display = "inline-flex";
    const btnPhotos = document.getElementById("btn-ingest-view-photos");
    if (btnPhotos) btnPhotos.style.display = "inline-flex";
    const btnDone = document.getElementById("btn-ingest-done");
    if (btnDone) btnDone.style.display = "inline-flex";

    void fetchStats();
    void fetchBatchesList();
    void fetchPairs();

    showToast(`Batch ${batchId} is ready to review.`, "success");
    appendConsoleLog(`Batch ${batchId}: upload and plate reading done.`, "success");
    updateGlobalBgUploadPill("Upload done", 100, "Pairs ready to review");
    setTimeout(hideGlobalBgUploadPill, 4000);
}

async function startIngestionPipelineTracking(batchId, batchData) {
    setStepStatus(3, "active", "Reading plates", "refresh");
    setText("ingest-step-3-desc", "Reading the plate on each photo...");
    setIngestProgress(45, "Reading plates");

    // Start reading this batch. If the reader is busy (409), wait for it and try again, so a batch
    // uploaded during another run is still read (the upload no longer reads plates itself).
    const csrf = document.querySelector('meta[name="csrf-token"]')?.content
        || (document.cookie.split('; ').find(row => row.startsWith('csrftoken='))?.split('=')[1] || '');
    for (let attempt = 0; attempt < 400; attempt++) {
        let started = false, busy = false;
        try {
            const res = await fetch("/api/pipeline/run/", {
                method: "POST",
                headers: { "Content-Type": "application/x-www-form-urlencoded", "X-CSRFToken": csrf },
                body: `task_type=full_pipeline&batch_id=${encodeURIComponent(batchId)}`,
            });
            started = res.ok;
            busy = res.status === 409;
        } catch (err) {
            console.warn("Pipeline trigger notice:", err);
        }
        if (started) break;
        if (!busy && attempt >= 2) break;  // not a busy reader: fall through and track whatever runs
        setIngestProgress(45, "Waiting: the plate reader is finishing another batch");
        setText("ingest-step-3-desc", "Waiting for the plate reader to finish another batch...");
        await new Promise(r => setTimeout(r, 3000));
    }

    let pollCount = 0;
    if (activeIngestPollInterval) clearInterval(activeIngestPollInterval);

    activeIngestPollInterval = setInterval(() => {
        pollCount++;
        fetch(`/api/pipeline/status/?batch_id=${encodeURIComponent(batchId)}`)
            .then(res => res.json())
            .then(st => {
                if (st.running && st.batch_waiting && st.batch_id !== batchId) {
                    // Our batch is queued behind another one: it will be read next, nothing to do.
                    setIngestProgress(45, "Waiting: the plate reader is finishing another batch");
                    setText("ingest-step-3-desc", "Waiting for the plate reader to finish another batch...");
                } else if (st.running && st.batch_waiting !== false) {
                    // Stage names come from core/services/pipeline_runner.py.
                    const READING = ["INITIALIZING", "PRE_PAIRING", "JOINT_VISION", "SINGLE_VISION"];
                    const pct = Number(st.progress_pct) || 0;
                    if (READING.includes(st.stage)) {
                        setStepStatus(3, "active", "Reading plates", "refresh");
                        setText("ingest-step-3-desc", "Reading the plate on each photo...");
                        const prog = Math.min(68, 45 + Math.round(pct * 0.33));
                        setIngestProgress(prog, "Reading plates");
                    } else if (st.stage === "ORDER_MATCHING") {
                        setStepStatus(3, "completed", "Done", "yes");
                        setStepStatus(4, "active", "Matching", "refresh");
                        setText("ingest-step-4-desc", "Putting front and rear photos together, finding orders...");
                        const prog = Math.min(95, 70 + Math.round(Math.max(0, pct - 70) * 0.8));
                        setIngestProgress(prog, "Plates read. Matching pairs and orders");
                    }
                } else {
                    void _finalizePipelineTracking(batchId, batchData);
                }
            })
            .catch(pollErr => {
                console.warn("Ingestion status poll error:", pollErr);
                if (pollCount > 60) {
                    clearInterval(activeIngestPollInterval);
                    activeIngestPollInterval = null;
                    isBatchIngesting = false;
                }
            });
    }, 1000);
}

// Global exports for pipeline.js and cross-module synchronization
window.fetchBatchesList = fetchBatchesList;
window.loadBatchesList = fetchBatchesList;

window.addEventListener("shiftDateChanged", (e) => {
    const sfx = (e && e.detail && (e.detail.date || e.detail.suffix)) || "";
    if (currentBatchesDateScope !== "ALL") {
        void fetchBatchesList(sfx);
    }
});

/* ============================================================================
   ALL SERVER PHOTOS GALLERY (GET /api/images/ + #modal-server-photo-lightbox)
   ============================================================================ */
let currentBatchesMode = "batches";
let lastBatchesCountSummary = "Loading batches...";
let serverPhotosSearchTimer = null;
const serverPhotosState = {
    page: 1,
    pageSize: 60,
    total: 0,
    totalPages: 1,
    images: [],
    accounts: [],
    facilities: [],
    loadedOnce: false,
    lightboxIndex: -1,
};

function switchBatchesMode(mode) {
    const nextMode = mode === "server" ? "server" : "batches";
    currentBatchesMode = nextMode;
    const isServer = nextMode === "server";

    const btnBatches = document.getElementById("btn-batches-mode-batches");
    const btnServer = document.getElementById("btn-batches-mode-server");
    const viewBatches = document.getElementById("batches-mode-batches-view");
    const viewServer = document.getElementById("batches-mode-server-view");
    const countBadge = document.getElementById("batches-count-badge");

    if (btnBatches) {
        btnBatches.classList.toggle("active", !isServer);
        btnBatches.setAttribute("aria-selected", !isServer ? "true" : "false");
    }
    if (btnServer) {
        btnServer.classList.toggle("active", isServer);
        btnServer.setAttribute("aria-selected", isServer ? "true" : "false");
    }
    if (viewBatches) viewBatches.style.display = isServer ? "none" : "flex";
    if (viewServer) viewServer.style.display = isServer ? "flex" : "none";

    if (isServer) {
        if (countBadge) {
            countBadge.innerText = serverPhotosState.loadedOnce
                ? `${_batchPlural(serverPhotosState.total, "server photo")}`
                : "Loading server photos...";
        }
        void fetchServerPhotos(serverPhotosState.loadedOnce ? serverPhotosState.page : 1);
    } else if (countBadge) {
        countBadge.innerText = lastBatchesCountSummary;
    }
}

function onServerPhotosFilterInput() {
    clearTimeout(serverPhotosSearchTimer);
    serverPhotosSearchTimer = setTimeout(() => {
        void fetchServerPhotos(1);
    }, 280);
}

function _populateServerPhotoSelect(selectEl, values, allLabel) {
    if (!selectEl || !Array.isArray(values)) return;
    const prev = selectEl.value || "ALL";
    const opts = [`<option value="ALL">${escapeHtml(allLabel)}</option>`];
    values.forEach(v => {
        const val = String(v || "").trim();
        if (!val) return;
        opts.push(`<option value="${escapeHtml(val)}">${escapeHtml(val)}</option>`);
    });
    if (prev !== "ALL" && !values.includes(prev)) {
        opts.push(`<option value="${escapeHtml(prev)}">${escapeHtml(prev)}</option>`);
    }
    selectEl.innerHTML = opts.join("");
    selectEl.value = prev;
}

function _spStatusTone(status) {
    const s = String(status || "").toUpperCase();
    if (s === "SUBMITTED" || s === "MATCHED" || s === "READY" || s === "PLATE_DETECTED") return "is-good";
    if (s === "FAILED" || s === "INCOMPLETE" || s === "PRUNED" || s === "NEEDS_REVIEW") return "is-bad";
    return "";
}

function _updateServerPhotosPagination(total, page, pageSize, totalPages, countOnPage) {
    const start = total === 0 ? 0 : ((page - 1) * pageSize) + 1;
    const end = total === 0 ? 0 : Math.min(total, start + countOnPage - 1);
    const summary = total === 0
        ? "0 server photos match these filters"
        : `Showing ${start}–${end} of ${total} server photo${total === 1 ? "" : "s"}`;
    const pageLabel = `Page ${page} of ${totalPages}`;

    setText("sp-summary-text", summary);
    setText("sp-summary-text-bottom", summary);
    setText("sp-page-info", pageLabel);
    setText("sp-page-info-bottom", pageLabel);

    const hasPrev = page > 1;
    const hasNext = page < totalPages;
    ["sp-btn-prev", "sp-btn-prev-bottom"].forEach(id => {
        const b = document.getElementById(id);
        if (b) b.disabled = !hasPrev;
    });
    ["sp-btn-next", "sp-btn-next-bottom"].forEach(id => {
        const b = document.getElementById(id);
        if (b) b.disabled = !hasNext;
    });

    const foot = document.getElementById("sp-pager-bottom");
    if (foot) foot.style.display = total > 0 ? "flex" : "none";

    const countBadge = document.getElementById("batches-count-badge");
    if (countBadge && currentBatchesMode === "server") {
        countBadge.innerText = `${_batchPlural(total, "server photo")}`;
    }
}

async function fetchServerPhotos(requestedPage = null) {
    const grid = document.getElementById("server-photos-grid");
    if (!grid) return;

    const targetPage = requestedPage !== null ? Math.max(1, Number(requestedPage) || 1) : serverPhotosState.page;
    const q = (document.getElementById("sp-filter-q")?.value || "").trim();
    const accountEmail = document.getElementById("sp-filter-account")?.value || "ALL";
    const facility = document.getElementById("sp-filter-facility")?.value || "ALL";
    const status = document.getElementById("sp-filter-status")?.value || "ALL";
    const orientation = document.getElementById("sp-filter-orientation")?.value || "ALL";
    const dateVal = (document.getElementById("sp-filter-date")?.value || "").trim();
    const includePruned = document.getElementById("sp-filter-include-pruned")?.checked !== false;

    const params = new URLSearchParams();
    params.set("page", String(targetPage));
    params.set("page_size", String(serverPhotosState.pageSize));
    if (q) params.set("q", q);
    if (accountEmail && accountEmail !== "ALL") params.set("account_email", accountEmail);
    if (facility && facility !== "ALL") params.set("facility", facility);
    if (status && status !== "ALL") params.set("status", status);
    if (orientation && orientation !== "ALL") params.set("orientation", orientation);
    if (dateVal) params.set("date", dateVal);
    params.set("include_pruned", includePruned ? "1" : "0");

    grid.innerHTML = `<div class="bt-empty"><span class="muted">Loading server photos...</span></div>`;

    try {
        const res = await fetch(`/api/images/?${params.toString()}`);
        const json = await res.json();
        if (!res.ok || !json.success) {
            throw new Error(json.error || `HTTP ${res.status}`);
        }
        const payload = json.data || json;
        const images = Array.isArray(payload.images) ? payload.images : [];

        serverPhotosState.loadedOnce = true;
        serverPhotosState.page = Number(payload.page) || targetPage;
        serverPhotosState.pageSize = Number(payload.page_size) || serverPhotosState.pageSize;
        serverPhotosState.total = Number(payload.total) || 0;
        serverPhotosState.totalPages = Math.max(1, Number(payload.total_pages) || 1);
        serverPhotosState.images = images;
        serverPhotosState.accounts = Array.isArray(payload.accounts) ? payload.accounts : [];
        serverPhotosState.facilities = Array.isArray(payload.facilities) ? payload.facilities : [];

        _populateServerPhotoSelect(document.getElementById("sp-filter-account"), serverPhotosState.accounts, "All accounts");
        _populateServerPhotoSelect(document.getElementById("sp-filter-facility"), serverPhotosState.facilities, "All facilities");
        _updateServerPhotosPagination(
            serverPhotosState.total,
            serverPhotosState.page,
            serverPhotosState.pageSize,
            serverPhotosState.totalPages,
            images.length
        );

        if (images.length === 0) {
            grid.innerHTML = `
                <div class="bt-empty">
                    <span class="bt-empty-icon">${icon("image", "ico-lg")}</span>
                    <h2>No server photos found</h2>
                    <p class="muted">Try clearing one or more filters, or include pruned photos.</p>
                    <button type="button" class="c-btn sm" onclick="resetServerPhotosFilters()">Reset filters</button>
                </div>
            `;
            return;
        }

        grid.innerHTML = images.map((img, idx) => {
            const thumbSrc = img.thumb_url || img.preview_url || img.url || "";
            const side = _batchSideLabel(img.orientation);
            const plate = img.detected_plate || img.order_guided_plate || "";
            const plateHtml = plate ? _batchPlateChip(plate) : `<span class="muted">No plate</span>`;
            const statusText = img.status || "NEW";
            const statusTone = _spStatusTone(statusText);
            const confText = (img.ocr_confidence !== null && img.ocr_confidence !== undefined) ? ` · ${img.ocr_confidence}%` : "";
            const facilityBatch = [img.facility_code, img.batch_id].filter(Boolean).join(" · ");
            const whenText = img.ingested_at || "";

            return `
                <div class="bt-sp-card" role="button" tabindex="0" onclick="openServerPhotoLightbox(${idx})" onkeydown="if(event.key==='Enter'||event.key===' '){event.preventDefault();openServerPhotoLightbox(${idx});}" aria-label="Inspect photo ${escapeHtml(img.file_name || img.id)}">
                    <div class="bt-sp-thumb">
                        <img src="${escapeHtml(thumbSrc)}" alt="${escapeHtml(side)} photo ${escapeHtml(img.file_name || '')}" loading="lazy" onerror="photoMissingFallback(this)">
                        <div class="bt-sp-badges">
                            <span class="bt-sp-side">${escapeHtml(side)}</span>
                            ${img.is_file_pruned ? `<span class="bt-sp-pruned">Pruned</span>` : ""}
                        </div>
                    </div>
                    <div class="bt-sp-cap">
                        <div class="bt-sp-top">
                            ${plateHtml}
                            <span class="bt-sp-status ${statusTone}">${escapeHtml(statusText)}</span>
                        </div>
                        <div class="bt-sp-meta tnum">
                            <span title="${escapeHtml(img.file_name || '')}"><strong>${escapeHtml(img.file_name || "Unnamed")}</strong></span>
                            ${facilityBatch ? `<span title="${escapeHtml(facilityBatch)}">${escapeHtml(facilityBatch)}${escapeHtml(confText)}</span>` : ""}
                            ${whenText ? `<span>${escapeHtml(whenText)}</span>` : ""}
                        </div>
                    </div>
                </div>
            `;
        }).join("");
    } catch (err) {
        console.warn("Server photos fetch error:", err);
        grid.innerHTML = `
            <div class="bt-empty">
                <h2>Could not load server photos</h2>
                <p class="muted">${escapeHtml(String(err.message || err))}</p>
                <button type="button" class="c-btn sm" onclick="fetchServerPhotos()">${icon("refresh")} Try again</button>
            </div>
        `;
    }
}

function changeServerPhotosPage(delta) {
    const next = Math.min(serverPhotosState.totalPages, Math.max(1, serverPhotosState.page + delta));
    if (next !== serverPhotosState.page) {
        void fetchServerPhotos(next);
    }
}

function resetServerPhotosFilters() {
    const qEl = document.getElementById("sp-filter-q");
    const accEl = document.getElementById("sp-filter-account");
    const facEl = document.getElementById("sp-filter-facility");
    const stEl = document.getElementById("sp-filter-status");
    const oriEl = document.getElementById("sp-filter-orientation");
    const dtEl = document.getElementById("sp-filter-date");
    const prEl = document.getElementById("sp-filter-include-pruned");

    if (qEl) qEl.value = "";
    if (accEl) accEl.value = "ALL";
    if (facEl) facEl.value = "ALL";
    if (stEl) stEl.value = "ALL";
    if (oriEl) oriEl.value = "ALL";
    if (dtEl) dtEl.value = "";
    if (prEl) prEl.checked = true;
    void fetchServerPhotos(1);
}

function _renderServerPhotoLightbox(index) {
    const imgs = serverPhotosState.images;
    if (!Array.isArray(imgs) || imgs.length === 0) return;
    const clamped = Math.max(0, Math.min(imgs.length - 1, index));
    serverPhotosState.lightboxIndex = clamped;
    const img = imgs[clamped];

    const imgEl = document.getElementById("sp-lb-img");
    const fullSrc = img.url || img.preview_url || img.thumb_url || "";
    const displaySrc = img.preview_url || img.url || img.thumb_url || "";
    if (imgEl) {
        imgEl.src = displaySrc || PHOTO_MISSING_SRC;
        imgEl.alt = `${_batchSideLabel(img.orientation)} photo ${img.file_name || ""}`;
    }

    const prunedNote = document.getElementById("sp-lb-pruned-note");
    if (prunedNote) {
        prunedNote.style.display = img.is_file_pruned ? "block" : "none";
    }

    setText("sp-lb-title", img.detected_plate ? _batchPlateText(img.detected_plate) : (img.file_name || "Server photo"));
    setText("sp-lb-pos", `${clamped + 1} / ${imgs.length}`);

    setText("sp-lb-plate", img.detected_plate ? _batchPlateText(img.detected_plate) : "—");
    setText("sp-lb-order-plate", img.order_guided_plate ? _batchPlateText(img.order_guided_plate) : "—");
    const confStr = (img.ocr_confidence !== null && img.ocr_confidence !== undefined) ? ` (${img.ocr_confidence}% confidence)` : "";
    setText("sp-lb-side", `${_batchSideLabel(img.orientation)}${confStr}`);
    setText("sp-lb-status", `${img.status || "—"}${img.is_file_pruned ? " (Pruned)" : ""}`);
    setText("sp-lb-batch", img.batch_id || "—");
    setText("sp-lb-source", img.source_label || "—");
    setText("sp-lb-facility", img.facility_code || "—");
    setText("sp-lb-account", img.account_email || "—");
    setText("sp-lb-filename", img.file_name || "—");
    setText("sp-lb-ingested", img.ingested_at || "—");
    setText("sp-lb-submitted", img.submitted_at || "—");
    setText("sp-lb-id", img.id || "—");

    const openOrig = document.getElementById("sp-lb-open-original");
    if (openOrig) {
        if (fullSrc && !img.is_file_pruned) {
            openOrig.href = fullSrc;
            openOrig.style.display = "inline-flex";
        } else {
            openOrig.href = "#";
            openOrig.style.display = "none";
        }
    }

    const atStart = clamped <= 0;
    const atEnd = clamped >= imgs.length - 1;
    ["sp-lb-prev-btn", "sp-lb-prev-btn-foot"].forEach(id => {
        const b = document.getElementById(id);
        if (b) b.disabled = atStart;
    });
    ["sp-lb-next-btn", "sp-lb-next-btn-foot"].forEach(id => {
        const b = document.getElementById(id);
        if (b) b.disabled = atEnd;
    });
}

function openServerPhotoLightbox(index) {
    if (!serverPhotosState.images || serverPhotosState.images.length === 0) return;
    _renderServerPhotoLightbox(index);
    openModal("modal-server-photo-lightbox");
}

function stepServerPhotoLightbox(delta) {
    const next = serverPhotosState.lightboxIndex + delta;
    if (next < 0 || next >= serverPhotosState.images.length) return;
    _renderServerPhotoLightbox(next);
}

document.addEventListener("keydown", (e) => {
    const lb = document.getElementById("modal-server-photo-lightbox");
    if (!lb || !lb.classList.contains("active")) return;
    if (e.key === "ArrowLeft") {
        e.preventDefault();
        stepServerPhotoLightbox(-1);
    } else if (e.key === "ArrowRight") {
        e.preventDefault();
        stepServerPhotoLightbox(1);
    }
});

window.switchBatchesMode = switchBatchesMode;
window.onServerPhotosFilterInput = onServerPhotosFilterInput;
window.fetchServerPhotos = fetchServerPhotos;
window.changeServerPhotosPage = changeServerPhotosPage;
window.resetServerPhotosFilters = resetServerPhotosFilters;
window.openServerPhotoLightbox = openServerPhotoLightbox;
window.stepServerPhotoLightbox = stepServerPhotoLightbox;

