/**
 * ITMS CLOSING SYSTEM - TAB 4: REVIEW QUEUE & OPERATOR DECISION STUDIO
 * Controls motorcycle pair verification cards, front & rear comparison viewports,
 * manual plate overrides, and live order linking/unlinking.
 */

let currentQueueBatchFilter = "ACTIVE";
let _queuePairsLoaded = false;
let _queueSearchDebounceTimer = null;
const _QUEUE_RENDER_CHUNK = 80;
let _queueRenderLimit = _QUEUE_RENDER_CHUNK;
let _queueScrollListenerBound = false;
const _pairDetailCache = new Map();
const _PAIR_DETAIL_CACHE_TTL_MS = 30000;

function invalidatePairDetailCache(pairId = null) {
    if (pairId === null || pairId === undefined) {
        _pairDetailCache.clear();
    } else {
        _pairDetailCache.delete(Number(pairId));
        _pairDetailCache.delete(pairId);
    }
}

function _cachePairDetail(pairObj) {
    if (!pairObj || !pairObj.id) return;
    if (_pairDetailCache.size >= 16) {
        const oldestKey = _pairDetailCache.keys().next().value;
        if (oldestKey !== undefined) _pairDetailCache.delete(oldestKey);
    }
    _pairDetailCache.set(Number(pairObj.id), { pair: pairObj, ts: Date.now() });
}

function _preloadImageUrl(url) {
    if (!url) return;
    const pre = new Image();
    pre.decoding = "async";
    pre.src = url;
}

function _prefetchAdjacentPair(currentPairId) {
    const list = getFilteredQueuePairs();
    const idx = list.findIndex(p => p.id === currentPairId);
    if (idx === -1) return;
    const neighbors = [list[idx + 1], list[idx - 1]].filter(Boolean);
    neighbors.forEach(adj => {
        const cached = _pairDetailCache.get(Number(adj.id));
        if (cached && (Date.now() - cached.ts) < _PAIR_DETAIL_CACHE_TTL_MS) {
            const fp = cached.pair.front || cached.pair.front_image;
            const rp = cached.pair.rear || cached.pair.rear_image;
            if (fp) _preloadImageUrl(fp.preview_url || fp.thumb_url || fp.url);
            if (rp) _preloadImageUrl(rp.preview_url || rp.thumb_url || rp.url);
            return;
        }
        fetch(`/api/pairs/${adj.id}/`)
            .then(r => (r.ok ? r.json() : null))
            .then(d => {
                if (d && d.success && d.pair) {
                    _cachePairDetail(d.pair);
                    const fp = d.pair.front || d.pair.front_image;
                    const rp = d.pair.rear || d.pair.rear_image;
                    if (fp) _preloadImageUrl(fp.preview_url || fp.thumb_url || fp.url);
                    if (rp) _preloadImageUrl(rp.preview_url || rp.thumb_url || rp.url);
                }
            })
            .catch(() => {});
    });
}

function _syncQueueCardSelection(pairId) {
    const container = document.getElementById("queue-cards-container");
    if (!container) return false;
    const prev = container.querySelector(".queue-item-card.selected");
    if (prev && Number(prev.dataset.pairId) !== Number(pairId)) {
        prev.classList.remove("selected");
    }
    const target = container.querySelector(`.queue-item-card[data-pair-id="${pairId}"]`);
    if (!target) return false;
    target.classList.add("selected");
    return true;
}

function _updateQueueBadgeCountsFromLocal() {
    if (!Array.isArray(pairsData)) return;
    let review = 0, approved = 0, issues = 0, done = 0;
    for (const p of pairsData) {
        const st = p.verification_status;
        const hasOrder = !!(p.order || p.order_number);
        if (st === "PENDING_REVIEW" && hasOrder) review++;
        if (st === "APPROVED") { approved++; done++; }
        else if (st === "SUBMITTED") done++;
        if (["INCOMPLETE", "CONFLICT", "FAILED", "UNREGISTERED", "OFFLINE_OUTBOX"].includes(st) || !hasOrder) issues++;
    }
    const setParen = (id, val) => { const el = document.getElementById(id); if (el) el.textContent = `(${val})`; };
    setParen("qcount-all", pairsData.length);
    setParen("qcount-review", review);
    setParen("qcount-approved", approved);
    setParen("qcount-issues", issues);
    setParen("qcount-done", done);
}

function showMoreQueueCards() {
    _queueRenderLimit += _QUEUE_RENDER_CHUNK;
    renderQueueCards();
}
window.showMoreQueueCards = showMoreQueueCards;

function _bindQueueScrollLoader(container) {
    if (_queueScrollListenerBound || !container) return;
    _queueScrollListenerBound = true;
    container.addEventListener("scroll", () => {
        const remaining = container.scrollHeight - container.scrollTop - container.clientHeight;
        if (remaining < 180) {
            const totalFiltered = getFilteredQueuePairs().length;
            if (_queueRenderLimit < totalFiltered) {
                showMoreQueueCards();
            }
        }
    }, { passive: true });
}

function setQueueDateScope(scope) {
    currentQueueDateScope = scope;
    fetchPairs();
}

function onQueueScopeSelectChanged(val) {
    if (!val) return;
    if (val.startsWith("SCOPE:")) {
        val = val.replace("SCOPE:", "");
    }
    currentQueueBatchFilter = val || "ACTIVE";
    fetchPairs();
}

function onQueueSearchInput(val) {
    const clearBtn = document.getElementById("queue-search-clear");
    if (clearBtn) {
        clearBtn.style.display = (val && val.trim().length > 0) ? "inline-flex" : "none";
    }
    if (_queueSearchDebounceTimer) clearTimeout(_queueSearchDebounceTimer);
    if (!val || !val.trim()) {
        _queueRenderLimit = _QUEUE_RENDER_CHUNK;
        filterWorkQueue();
        return;
    }
    _queueSearchDebounceTimer = setTimeout(() => {
        _queueRenderLimit = _QUEUE_RENDER_CHUNK;
        filterWorkQueue();
    }, 120);
}

function clearQueueSearch() {
    if (_queueSearchDebounceTimer) clearTimeout(_queueSearchDebounceTimer);
    const input = document.getElementById("queue-search-input");
    const clearBtn = document.getElementById("queue-search-clear");
    if (input) {
        input.value = "";
        input.focus();
    }
    if (clearBtn) {
        clearBtn.style.display = "none";
    }
    _queueRenderLimit = _QUEUE_RENDER_CHUNK;
    filterWorkQueue();
}

function cycleQueueDateScope() {
    const scopes = ["TODAY", "ACTIVE_BATCH", "CARRYOVER", "ALL"];
    const idx = scopes.indexOf(currentQueueDateScope);
    const nextScope = scopes[(idx + 1) % scopes.length];
    setQueueDateScope(nextScope);
    if (typeof showToast === "function") {
        showToast(`Work Queue Scope: ${nextScope}`, "info");
    }
}

function setQueueBatchFilter(batchVal) {
    currentQueueBatchFilter = batchVal;
    renderQueueCards();
}

async function fetchPairs(shiftDate = null) {
    try {
        const currentShiftDate = shiftDate || (window.activeShiftDateInfo && (window.activeShiftDateInfo.date || window.activeShiftDateInfo.suffix)) || "";
        const batchParam = currentQueueBatchFilter || "ACTIVE";

        // Always load compact full-batch rows so status pills filter instantly in memory with 0 extra network round-trips.
        let url = `/api/pairs/?batch=${encodeURIComponent(batchParam)}&status=ALL&compact=1`;
        if (currentShiftDate && currentShiftDate !== "ALL") {
            url += `&date=${encodeURIComponent(currentShiftDate)}`;
        }
        const res = await fetch(url);
        const data = await res.json();
        if (data.success) {
            pairsData = data.pairs || [];
            _queuePairsLoaded = true;
            _queueRenderLimit = _QUEUE_RENDER_CHUNK;
            invalidatePairDetailCache();
            
            // Populate batch filter options
            const select = document.getElementById("queue-batch-select");
            if (select) {
                const curBatch = currentQueueBatchFilter || "ACTIVE";
                const activeLabel = data.active_batch_id 
                    ? `⚡ Active Batch (${escapeHtml(data.active_batch_label || data.active_batch_id)})`
                    : `⚡ Active Batch (None)`;
                const allLabel = `📁 All Shift Batches (${escapeHtml(data.shift_display || 'Selected Shift')})`;

                let optionsHtml = `
                    <optgroup label="Shift Batches">
                        <option value="ACTIVE" ${curBatch === "ACTIVE" ? "selected" : ""}>${activeLabel}</option>
                        <option value="ALL" ${curBatch === "ALL" ? "selected" : ""}>${allLabel}</option>
                    </optgroup>
                `;
                if (data.batches && data.batches.length > 0) {
                    optionsHtml += `
                        <optgroup label="Individual Batches">
                            ${data.batches.map((b, idx) => {
                                const isSel = (curBatch === b.batch_id);
                                const mark = b.is_active ? '● ' : '○ ';
                                return `<option value="${escapeHtml(b.batch_id)}" ${isSel ? "selected" : ""}>${mark}Batch ${idx + 1}: ${escapeHtml(b.source_label || b.batch_id)} (${escapeHtml(b.created_at)})</option>`;
                            }).join("")}
                        </optgroup>
                    `;
                } else {
                    optionsHtml += `
                        <optgroup label="Individual Batches">
                            <option value="" disabled>No batches created for this date</option>
                        </optgroup>
                    `;
                }
                select.innerHTML = optionsHtml;
                if (select.querySelector(`option[value="${curBatch}"]`)) {
                    select.value = curBatch;
                }
            }

            // Update status filter counters dynamically with data.counts
            if (data.counts) {
                const countAll = document.getElementById("qcount-all");
                const countReview = document.getElementById("qcount-review");
                const countApproved = document.getElementById("qcount-approved");
                const countIssues = document.getElementById("qcount-issues");
                const countDone = document.getElementById("qcount-done");

                if (countAll) countAll.textContent = data.counts.all !== undefined ? `(${data.counts.all})` : "";
                if (countReview) countReview.textContent = data.counts.review !== undefined ? `(${data.counts.review})` : "";
                if (countApproved) countApproved.textContent = data.counts.approved !== undefined ? `(${data.counts.approved})` : "";
                if (countIssues) countIssues.textContent = data.counts.issues !== undefined ? `(${data.counts.issues})` : "";
                if (countDone) countDone.textContent = data.counts.done !== undefined ? `(${data.counts.done})` : (data.counts.submitted !== undefined ? `(${data.counts.submitted})` : "");
            }

            // Update queue approved counter & quick batch submit button
            const shiftApprovedCount = (data.shift_approved_count !== undefined)
                ? data.shift_approved_count
                : (data.counts && data.counts.shift_approved !== undefined ? data.counts.shift_approved : (data.counts ? data.counts.approved : pairsData.filter(p => p.verification_status === "APPROVED").length));
            const approvedBtn = document.getElementById("btn-queue-batch-submit");
            const approvedText = document.getElementById("queue-approved-count-text");
            if (approvedBtn) {
                approvedBtn.innerHTML = `🚀 Submit Approved (${shiftApprovedCount}) <span class="hotkey">B</span>`;
                approvedBtn.disabled = (shiftApprovedCount === 0);
                approvedBtn.style.opacity = shiftApprovedCount === 0 ? "0.6" : "1";
                approvedBtn.style.cursor = shiftApprovedCount === 0 ? "not-allowed" : "pointer";
                approvedBtn.onclick = () => triggerBatchSubmit("ALL", currentShiftDate);
            }
            if (approvedText) {
                approvedText.innerText = `${shiftApprovedCount} approved ready (All Batches)`;
            }
            setText("kpi-approved", shiftApprovedCount);

            renderQueueCards();
            if (pairsData.length > 0 && !selectedPairId) {
                selectPair(pairsData[0].id);
            }
        }
    } catch (err) {
        console.warn("Queue fetch error:", err);
    }
}
window.fetchPairs = fetchPairs;

function setWorkQueueFilter(filter) {
    currentQueueFilter = filter;
    document.querySelectorAll(".queue-filter-pill").forEach(p => {
        p.classList.toggle("active", p.getAttribute("data-filter") === filter);
    });
    _queueRenderLimit = _QUEUE_RENDER_CHUNK;
    if (!_queuePairsLoaded) {
        fetchPairs();
    } else {
        renderQueueCards();
    }
}

function filterWorkQueue() {
    renderQueueCards();
}

function getFilteredQueuePairs() {
    const searchVal = (document.getElementById("queue-search-input") ? document.getElementById("queue-search-input").value : "").trim().toUpperCase();

    return pairsData.filter(p => {
        // Tab status filter
        if (currentQueueFilter === "PENDING" || currentQueueFilter === "REVIEW") {
            if (p.verification_status !== "PENDING_REVIEW" || (!p.order && !p.order_number)) return false;
        } else if (currentQueueFilter === "APPROVED") {
            if (p.verification_status !== "APPROVED") return false;
        } else if (currentQueueFilter === "SUBMITTED") {
            if (p.verification_status !== "SUBMITTED") return false;
        } else if (currentQueueFilter === "DONE") {
            if (p.verification_status !== "APPROVED" && p.verification_status !== "SUBMITTED") return false;
        } else if (currentQueueFilter === "ISSUES" || currentQueueFilter === "CONFLICT") {
            const isIssue = ["INCOMPLETE", "CONFLICT", "FAILED", "UNREGISTERED", "OFFLINE_OUTBOX"].includes(p.verification_status) || (!p.order && !p.order_number);
            if (!isIssue) return false;
        }

        // Search text
        if (searchVal) {
            const plate = (p.registration_number_detected || "").toUpperCase();
            const orderNo = (p.order_number || (p.order ? p.order.order_number : "") || "").toUpperCase();
            const batchId = (p.batch_id || "").toUpperCase();
            return plate.includes(searchVal) || orderNo.includes(searchVal) || batchId.includes(searchVal);
        }
        return true;
    });
}

function renderQueueCards() {
    const container = document.getElementById("queue-cards-container");
    if (!container) return;
    _bindQueueScrollLoader(container);
    const filtered = getFilteredQueuePairs();

    if (filtered.length === 0) {
        if (currentQueueFilter === "PENDING" || currentQueueFilter === "REVIEW") {
            const approvedCount = pairsData.filter(p => p.verification_status === "APPROVED" && (p.order || p.order_number)).length;
            if (approvedCount > 0) {
                container.innerHTML = `
                    <div style="text-align:center; padding:36px 14px; display:flex; flex-direction:column; align-items:center; gap:12px;">
                        <span style="font-size:2.8rem;">🎉</span>
                        <h4 style="color:#fff; font-size:1.05rem; font-weight:800; margin:0;">All Pairs Reviewed &amp; Approved!</h4>
                        <p style="font-size:0.78rem; color:var(--ug-text-muted); max-width:280px; margin:0;">
                            No pairs are waiting for review in this queue. Ready to submit <strong>${approvedCount}</strong> verified motorcycle pair(s) to ITMS.
                        </p>
                        <button class="btn btn-primary" onclick="triggerBatchSubmit('ALL')" style="background:var(--ug-green); border-color:var(--ug-green); padding:8px 18px; font-weight:800; font-size:0.85rem; box-shadow:0 4px 14px rgba(16,185,129,0.35);">
                            🚀 Submit Approved Pairs to ITMS <span class="hotkey">B</span>
                        </button>
                    </div>
                `;
                return;
            }
        }
        if (typeof isBatchIngesting !== "undefined" && isBatchIngesting) {
            container.innerHTML = `
                <div style="text-align:center; padding:36px 14px; display:flex; flex-direction:column; align-items:center; gap:12px;">
                    <span class="live-pulse-dot" style="display:inline-block; width:16px; height:16px; border-radius:50%; background:var(--ug-yellow); animation:pulse 1.5s infinite;"></span>
                    <h4 style="color:#fff; font-size:1.05rem; font-weight:800; margin:0;">Batch Ingesting in Background...</h4>
                    <p style="font-size:0.78rem; color:var(--ug-text-muted); max-width:300px; margin:0;">
                        Transferring photos to secure vault. Front & rear pairs will appear here automatically as soon as upload completes.
                    </p>
                    <button class="btn btn-secondary" onclick="openModal('modal-batch-upload')" style="font-size:0.75rem; padding:5px 12px; border-color:var(--ug-yellow); color:var(--ug-yellow);">
                        👁️ View Upload Stepper
                    </button>
                </div>
            `;
            return;
        }
        container.innerHTML = `
            <div style="text-align:center; padding:36px 14px; display:flex; flex-direction:column; align-items:center; gap:10px;">
                <span style="font-size:2.5rem;">📁</span>
                <h4 style="color:#fff; font-size:1rem; font-weight:800; margin:0;">No Pairs in Selected Batch</h4>
                <p style="font-size:0.78rem; color:var(--ug-text-muted); max-width:280px; margin:0;">
                    No pairs match the selected filter for this shift date. Upload photos or switch batch.
                </p>
            </div>
        `;
        return;
    }

    const selectedIdx = filtered.findIndex(p => p.id === selectedPairId);
    if (selectedIdx >= _queueRenderLimit) {
        _queueRenderLimit = selectedIdx + _QUEUE_RENDER_CHUNK;
    }
    const visible = filtered.slice(0, _queueRenderLimit);
    const remaining = filtered.length - visible.length;

    container.innerHTML = visible.map(p => {
        const isSelected = p.id === selectedPairId;
        const plate = escapeHtml(p.registration_number_detected || "NO PLATE");
        const status = p.verification_status || "PENDING";
        const hasOrder = !!(p.order || p.order_number);
        let badgeCls = "badge-yellow";
        let displayStatus = status;
        if (status === "CONFLICT" || !hasOrder) {
            badgeCls = "badge-danger";
            displayStatus = "⚠️ CONFLICT";
        } else if (status === "APPROVED") {
            badgeCls = "badge-green";
            displayStatus = "★ APPROVED";
        } else if (status === "SUBMITTED") {
            badgeCls = "badge-green";
            displayStatus = "✓ DONE";
        } else if (status === "PENDING_REVIEW") {
            badgeCls = "badge-yellow";
            displayStatus = "REVIEW";
        } else if (["INCOMPLETE", "FAILED", "UNREGISTERED"].includes(status)) {
            badgeCls = "badge-danger";
            displayStatus = status;
        }

        const orderNo = p.order ? `#${p.order.order_number}` : (p.order_number ? `#${p.order_number}` : "No order");
        const batchBadge = p.is_latest_batch
            ? `<span class="badge badge-green" style="font-size:0.58rem; padding:1px 5px;" title="Latest Ingested Batch Today">🔥 TODAY</span>`
            : (p.is_today
                ? `<span class="badge badge-green" style="font-size:0.58rem; padding:1px 5px;" title="Today's Shift">● TODAY</span>`
                : (p.is_carryover 
                    ? `<span class="badge badge-yellow" style="font-size:0.58rem; padding:1px 5px;" title="Carryover from Previous Shift / Batch">⏳ PRIOR</span>`
                    : `<span class="badge badge-muted" style="font-size:0.58rem; padding:1px 5px;">📦 BATCH</span>`));

        return `<div class="queue-item-card ${isSelected ? 'selected' : ''}" data-pair-id="${p.id}" onclick="selectPair(${p.id})">
            <div style="display:flex; align-items:center; justify-content:space-between; margin-bottom:4px;">
                <div style="display:flex; align-items:center; gap:6px;">
                    <span class="item-plate-text">${plate}</span>
                    ${p.open_flags ? `<span class="badge badge-red" style="font-size:0.58rem; padding:1px 5px;" title="Open quality flags block submission">🚩 ${p.open_flags}</span>` : ""}
                </div>
                <span class="badge ${badgeCls}" style="font-size:0.65rem;">${displayStatus}</span>
            </div>
            <div style="display:flex; align-items:center; justify-content:space-between; font-size:0.75rem; color:var(--ug-text-dim);">
                <span>${escapeHtml(orderNo)}</span>
                <span>${p.has_front && p.has_rear ? '✓ 1:1' : '⚠️ Missing'}</span>
            </div>
        </div>`;
    }).join("") + (remaining > 0
        ? `<div style="padding:10px 6px; text-align:center;"><button type="button" class="btn btn-secondary" onclick="showMoreQueueCards()" style="width:100%; font-size:0.78rem;">Show more pairs (${remaining} remaining)</button></div>`
        : "");
}

function navigateQueue(delta) {
    const list = getFilteredQueuePairs();
    if (!list.length) return;
    const currentIndex = list.findIndex(p => p.id === selectedPairId);
    let nextIndex = currentIndex === -1 ? (delta > 0 ? 0 : list.length - 1) : currentIndex + delta;
    if (nextIndex < 0) nextIndex = 0;
    if (nextIndex >= list.length) nextIndex = list.length - 1;
    selectPair(list[nextIndex].id);
}

function _applySelectedPairDetail(p) {
    selectedPairDetail = p;

    document.getElementById("queue-studio-empty").style.display = "none";
    document.getElementById("queue-studio-content").style.display = "flex";

    setText("qdetail-plate", p.registration_number_detected || "---");
    const stEl = document.getElementById("qdetail-status");
    const hasOrder = !!p.order;
    const isConflict = p.verification_status === "CONFLICT" || !hasOrder;
    if (stEl) {
        if (isConflict) {
            stEl.className = "badge badge-danger";
            stEl.innerText = "⚠️ CONFLICT";
        } else if (p.verification_status === "APPROVED") {
            stEl.className = "badge badge-green";
            stEl.innerText = "★ APPROVED";
        } else if (p.verification_status === "SUBMITTED") {
            stEl.className = "badge badge-green";
            stEl.innerText = "✓ DONE";
        } else {
            stEl.className = "badge badge-yellow";
            stEl.innerText = p.verification_status;
        }
    }

    // Conflict warning banner toggle
    const conflictBanner = document.getElementById("qdetail-conflict-banner");
    if (conflictBanner) {
        if (isConflict) {
            conflictBanner.style.display = "flex";
            const titleEl = document.getElementById("qdetail-conflict-title");
            const msgEl = document.getElementById("qdetail-conflict-msg");
            if (titleEl) titleEl.innerText = p.conflict_reason || (p.order ? "Pair Conflict" : "Order Unassigned / Missing");
            let displayNote = p.operator_note || "";
            if (displayNote.includes(" | Order Conflict:")) {
                displayNote = displayNote.split(" | ")[0];
            }
            if (msgEl) msgEl.innerText = displayNote || (!p.order ? "All uploaded pairs start in Conflict until linked to an active unassigned order." : "Conflict detected on this pair.");
        } else {
            conflictBanner.style.display = "none";
        }
    }

    // Update Batch Badge in Header
    const batchBadgeEl = document.getElementById("qdetail-batch-badge");
    if (batchBadgeEl) {
        const batchLabel = p.batch_id || 'Batch';
        if (p.is_latest_batch) {
            batchBadgeEl.className = "badge badge-green";
            batchBadgeEl.innerHTML = `🔥 TODAY (Active: ${escapeHtml(batchLabel)})`;
        } else if (p.is_today) {
            batchBadgeEl.className = "badge badge-green";
            batchBadgeEl.innerHTML = `● TODAY (Shift: ${escapeHtml(batchLabel)})`;
        } else if (p.is_carryover) {
            batchBadgeEl.className = "badge badge-yellow";
            batchBadgeEl.innerHTML = `⏳ PRIOR DAY (${escapeHtml(batchLabel)})`;
        } else {
            batchBadgeEl.className = "badge badge-muted";
            batchBadgeEl.innerHTML = `Batch: ${escapeHtml(batchLabel)}`;
        }
    }

    const deltaSec = p.time_delta_sec ?? p.timestamp_delta_seconds;
    setText("qdetail-delta", `Δt: ${deltaSec !== null && deltaSec !== undefined ? deltaSec.toFixed(1) + 's' : 'N/A'}`);

    // Matched Order in header banner
    const orderEl = document.getElementById("qdetail-order-no");
    const btnQuickUnlink = document.getElementById("btn-quick-unlink-order");
    const btnQuickLink = document.getElementById("btn-quick-link-order");
    if (p.order) {
        if (orderEl) orderEl.innerText = `#${p.order.order_number} (${p.order.registration_number})`;
        if (btnQuickUnlink) btnQuickUnlink.style.display = "inline-flex";
        if (btnQuickLink) btnQuickLink.innerText = "🔗 Change Order";
    } else {
        if (orderEl) orderEl.innerText = "No matched order";
        if (btnQuickUnlink) btnQuickUnlink.style.display = "none";
        if (btnQuickLink) btnQuickLink.innerText = "🔗 Link Order";
    }

    // Telematics & Hardware Details Card
    const hwCard = document.getElementById("queue-hardware-card");
    if (hwCard) {
        const hw = p.hardware || (p.order ? {
            service_type: p.order.service_type,
            vin: p.order.vin,
            old_registration_number: p.order.old_registration_number,
            registration_number: p.order.registration_number,
            front_plate: p.order.front_plate_serial,
            rear_plate: p.order.rear_plate_serial,
            gps_tracker: p.order.gps_tracker_id,
            front_beacon: p.order.front_beacon_id,
            rear_beacon: p.order.rear_beacon_id,
        } : {});

        setText("hw-service-type", hw.service_type || "First Time Registration");
        setText("hw-vin", hw.vin || "—");
        setText("hw-old-plate", hw.old_registration_number || "—");
        setText("hw-reg-num", hw.registration_number || p.registration_number_detected || "—");
        setText("hw-front-plate", hw.front_plate || (p.kit && p.kit.front_plate) || "—");
        setText("hw-rear-plate", hw.rear_plate || (p.kit && p.kit.rear_plate) || "—");
        setText("hw-gps-tracker", hw.gps_tracker || (p.kit && p.kit.gps_tracker) || "—");
        setText("hw-front-beacon", hw.front_beacon || (p.kit && p.kit.front_tracker) || "—");
        setText("hw-rear-beacon", hw.rear_beacon || (p.kit && p.kit.rear_tracker) || "—");

        hwCard.style.display = "block";
    }

    // Evidence photos
    const front = p.front || p.front_image;
    const rear = p.rear || p.rear_image;

    const imgFront = document.getElementById("qimg-front");
    const imgRear = document.getElementById("qimg-rear");
    const phFront = document.getElementById("qfront-placeholder");
    const phRear = document.getElementById("qrear-placeholder");

    if (front && (front.preview_url || front.thumb_url || front.url)) {
        imgFront.style.opacity = "1";
        imgFront.src = front.preview_url || front.thumb_url || front.url;
        imgFront.dataset.fullUrl = front.url || "";
        imgFront.style.display = "block";
        if (phFront) phFront.style.display = "none";
    } else {
        imgFront.src = "";
        imgFront.dataset.fullUrl = "";
        imgFront.style.opacity = "1";
        imgFront.style.display = "none";
        if (phFront) phFront.style.display = "flex";
    }

    if (rear && (rear.preview_url || rear.thumb_url || rear.url)) {
        imgRear.style.opacity = "1";
        imgRear.src = rear.preview_url || rear.thumb_url || rear.url;
        imgRear.dataset.fullUrl = rear.url || "";
        imgRear.style.display = "block";
        if (phRear) phRear.style.display = "none";
    } else {
        imgRear.src = "";
        imgRear.dataset.fullUrl = "";
        imgRear.style.opacity = "1";
        imgRear.style.display = "none";
        if (phRear) phRear.style.display = "flex";
    }

    setText("qfront-timestamp", front && front.captured_at ? front.captured_at : "--:--:--");
    setText("qrear-timestamp", rear && rear.captured_at ? rear.captured_at : "--:--:--");

    setText("qfront-ocr-text", front && front.detected_plate ? front.detected_plate : "---");
    const fConf = front ? (typeof front.ocr_confidence === 'number' ? front.ocr_confidence.toFixed(0) + "%" : "--%") : "--%";
    setText("qfront-ocr-conf", fConf);

    setText("qrear-ocr-text", rear && rear.detected_plate ? rear.detected_plate : "---");
    const rConf = rear ? (typeof rear.ocr_confidence === 'number' ? rear.ocr_confidence.toFixed(0) + "%" : "--%") : "--%";
    setText("qrear-ocr-conf", rConf);

    // Comparison table
    setText("qcomp-detected", p.registration_number_detected || "---");
    setText("qcomp-order-plate", p.order ? p.order.registration_number : "---");
    setText("qcomp-score", p.match_score !== null && p.match_score !== undefined ? `${p.match_score.toFixed(0)}% (${p.match_type || p.matched_via || "Vision"})` : "N/A");
    setText("qcomp-vin", p.order ? (p.order.vin || "—") : "---");
    setText("qcomp-warehouse", p.order ? (p.order.warehouse_name || "Uganda Hub") : "Uganda Hub");
    setText("qcomp-officer", p.order ? (p.order.installation_officer || "Station Officer") : "Station Officer");
    setText("qcomp-complete", p.is_complete ? "1:1 Symmetric" : "Missing Angle");
    setText("qcomp-batch", p.batch_id || (p.batch ? p.batch.batch_id : "---"));
    setText("qcomp-strategy", p.matched_via || "Joint Vision OCR");
}

async function selectPair(pairId, opts = {}) {
    selectedPairId = pairId;
    if (!_syncQueueCardSelection(pairId)) {
        renderQueueCards();
    }

    // Auto-scroll the active card into view in the queue cards container
    const activeCard = document.querySelector(`.queue-item-card[data-pair-id="${pairId}"]`);
    if (activeCard && typeof activeCard.scrollIntoView === "function") {
        activeCard.scrollIntoView({ behavior: "smooth", block: "nearest" });
    }

    // Auto-open mobile inspector when a pair is tapped
    if (typeof openQueueMobileInspector === "function") {
        openQueueMobileInspector();
    }

    const cached = !opts.forceRefresh ? _pairDetailCache.get(Number(pairId)) : null;
    if (cached && (Date.now() - cached.ts) < _PAIR_DETAIL_CACHE_TTL_MS) {
        _applySelectedPairDetail(cached.pair);
        _prefetchAdjacentPair(pairId);
        return;
    }

    try {
        const res = await fetch(`/api/pairs/${pairId}/`);
        const data = await res.json();
        if (selectedPairId !== pairId) return;
        if (data.success && data.pair) {
            _cachePairDetail(data.pair);
            _applySelectedPairDetail(data.pair);
            _prefetchAdjacentPair(pairId);
        }
    } catch (err) {
        console.warn("Error selecting pair:", err);
    }
}

function handlePhotoError(type) {
    const img = document.getElementById(`qimg-${type}`);
    const ph = document.getElementById(`q${type}-placeholder`);
    if (img) {
        img.style.display = "none";
        img.style.opacity = "1";
    }
    if (ph) ph.style.display = "flex";
}

async function executePairAction(action) {
    if (!selectedPairId) return;

    if (action === "submit") {
        if (!selectedPairDetail) return;
        if (!selectedPairDetail.order) {
            showToast("Cannot submit: vehicle pair has no linked ITMS order. Press L to link an order.", "warning");
            return;
        }
        openSingleSubmissionModal(selectedPairDetail);
        return;
    }

    if (action === "approve") {
        if (!selectedPairDetail || !selectedPairDetail.order) {
            showToast("Cannot approve: vehicle pair has no linked ITMS order. Please link an order first.", "warning");
            openLinkOrderModal();
            return;
        }
        const pairIdToApprove = selectedPairId;
        const pairObj = pairsData.find(p => p.id === pairIdToApprove);
        const prevStatus = pairObj ? pairObj.verification_status : "PENDING_REVIEW";
        const plate = (selectedPairDetail ? selectedPairDetail.registration_number_detected : "") || "Pair";

        // Determine next pair to inspect: strictly progressive from up to down (linear flow)
        const currentFiltered = getFilteredQueuePairs();
        const currentIdx = currentFiltered.findIndex(p => p.id === pairIdToApprove);
        let nextPair = null;

        // 1. First look downwards from current position for the next unapproved pair in the list
        for (let i = currentIdx + 1; i < currentFiltered.length; i++) {
            const candidate = currentFiltered[i];
            if (candidate.id !== pairIdToApprove && candidate.verification_status !== "APPROVED" && candidate.verification_status !== "SUBMITTED") {
                nextPair = candidate;
                break;
            }
        }

        // 2. If no unapproved pair found below, advance to the immediate next card below
        if (!nextPair && currentIdx !== -1 && currentIdx + 1 < currentFiltered.length) {
            nextPair = currentFiltered[currentIdx + 1];
        }

        // 3. If reached the end of the list, wrap around from the top looking downwards
        if (!nextPair) {
            for (let i = 0; i < currentIdx; i++) {
                const candidate = currentFiltered[i];
                if (candidate.id !== pairIdToApprove && candidate.verification_status !== "APPROVED" && candidate.verification_status !== "SUBMITTED") {
                    nextPair = candidate;
                    break;
                }
            }
        }

        // 4. Final fallback to top item
        if (!nextPair && currentFiltered.length > 0 && currentFiltered[0].id !== pairIdToApprove) {
            nextPair = currentFiltered[0];
        }

        // --- Phase 5.1: Optimistic UI Auto-Advance (<10ms) ---
        if (pairObj) {
            pairObj.verification_status = "APPROVED";
        }
        if (selectedPairDetail && selectedPairDetail.id === pairIdToApprove) {
            selectedPairDetail.verification_status = "APPROVED";
            setText("qdetail-status", "APPROVED");
        }

        // Update queue approved counter & quick batch submit button optimistically
        const shiftApprovedCount = pairsData.filter(p => p.verification_status === "APPROVED").length;
        const approvedBtn = document.getElementById("btn-queue-batch-submit");
        const approvedText = document.getElementById("queue-approved-count-text");
        const currentShiftDate = (window.activeShiftDateInfo && (window.activeShiftDateInfo.date || window.activeShiftDateInfo.suffix)) || "";
        if (approvedBtn) {
            approvedBtn.innerHTML = `🚀 Submit Approved (${shiftApprovedCount}) <span class="hotkey">B</span>`;
            approvedBtn.disabled = (shiftApprovedCount === 0);
            approvedBtn.style.opacity = shiftApprovedCount === 0 ? "0.6" : "1";
            approvedBtn.style.cursor = shiftApprovedCount === 0 ? "not-allowed" : "pointer";
            approvedBtn.onclick = () => triggerBatchSubmit("ALL", currentShiftDate);
        }
        if (approvedText) {
            approvedText.innerText = `${shiftApprovedCount} approved ready (All Batches)`;
        }
        setText("kpi-approved", shiftApprovedCount);

        // Immediate DOM update and auto-advance
        _updateQueueBadgeCountsFromLocal();
        renderQueueCards();
        if (nextPair && nextPair.id !== pairIdToApprove) {
            selectPair(nextPair.id);
        } else {
            const remaining = getFilteredQueuePairs();
            if (remaining.length > 0) {
                selectPair(remaining[0].id);
            } else {
                const approvedReady = pairsData.filter(p => p.verification_status === "APPROVED" && (p.order || p.order_number)).length;
                if (approvedReady > 0) {
                    showToast(`🎉 All pairs in queue approved! Ready to submit ${approvedReady} pair(s) to ITMS.`, "info");
                }
            }
        }
        showToast(`✓ Approved ${plate}.`, "success");

        // Background fetch to backend
        invalidatePairDetailCache(pairIdToApprove);
        try {
            const res = await fetch(`/api/pairs/${pairIdToApprove}/action/`, {
                method: "POST",
                headers: { "Content-Type": "application/x-www-form-urlencoded" },
                body: "action=approve",
            });
            const data = await res.json();
            if (!data.success) {
                // Rollback on server failure
                if (pairObj) pairObj.verification_status = prevStatus;
                if (selectedPairDetail && selectedPairDetail.id === pairIdToApprove) {
                    selectedPairDetail.verification_status = prevStatus;
                }
                _updateQueueBadgeCountsFromLocal();
                renderQueueCards();
                showToast(data.error || "Failed to approve pair on server.", "error");
                selectPair(pairIdToApprove, { forceRefresh: true });
            } else {
                fetchStats();
            }
        } catch (err) {
            // Rollback on network error
            if (pairObj) pairObj.verification_status = prevStatus;
            if (selectedPairDetail && selectedPairDetail.id === pairIdToApprove) {
                selectedPairDetail.verification_status = prevStatus;
            }
            renderQueueCards();
            showToast("Network error approving pair: " + err, "error");
            selectPair(pairIdToApprove, { forceRefresh: true });
        }
        return;
    }

    if (action === "swap") {
        if (!selectedPairDetail) return;
        const pairIdToSwap = selectedPairId;
        invalidatePairDetailCache(pairIdToSwap);

        // Optimistic DOM and memory swap
        const origFront = selectedPairDetail.front || selectedPairDetail.front_image;
        const origRear = selectedPairDetail.rear || selectedPairDetail.rear_image;

        selectedPairDetail.front = origRear;
        selectedPairDetail.front_image = origRear;
        selectedPairDetail.rear = origFront;
        selectedPairDetail.rear_image = origFront;

        const imgFront = document.getElementById("qimg-front");
        const imgRear = document.getElementById("qimg-rear");
        if (imgFront && imgRear && origFront && origRear) {
            const tmpSrc = imgFront.src;
            imgFront.src = imgRear.src;
            imgRear.src = tmpSrc;
        }
        setText("qfront-ocr-text", origRear ? (origRear.detected_plate || "---") : "---");
        setText("qrear-ocr-text", origFront ? (origFront.detected_plate || "---") : "---");
        setText("qfront-timestamp", origRear && origRear.captured_at ? origRear.captured_at : "--:--:--");
        setText("qrear-timestamp", origFront && origFront.captured_at ? origFront.captured_at : "--:--:--");
        showToast("Swapped front and rear photos.", "info");

        try {
            const res = await fetch(`/api/pairs/${pairIdToSwap}/action/`, {
                method: "POST",
                headers: { "Content-Type": "application/x-www-form-urlencoded" },
                body: "action=swap",
            });
            const data = await res.json();
            if (!data.success) {
                // Rollback swap
                selectedPairDetail.front = origFront;
                selectedPairDetail.front_image = origFront;
                selectedPairDetail.rear = origRear;
                selectedPairDetail.rear_image = origRear;
                selectPair(pairIdToSwap);
                showToast(data.error || "Swap failed on server.", "error");
            } else {
                fetchPairs();
            }
        } catch (err) {
            selectedPairDetail.front = origFront;
            selectedPairDetail.front_image = origFront;
            selectedPairDetail.rear = origRear;
            selectedPairDetail.rear_image = origRear;
            selectPair(pairIdToSwap);
            showToast("Swap network error: " + err, "error");
        }
        return;
    }

    try {
        const res = await fetch(`/api/pairs/${selectedPairId}/action/`, {
            method: "POST",
            headers: { "Content-Type": "application/x-www-form-urlencoded" },
            body: `action=${encodeURIComponent(action)}`,
        });
        let data = {};
        try {
            data = await res.json();
        } catch (jsonErr) {
            data = { success: false, error: "Invalid response from server." };
        }

        if (res.status === 409 || data.code === "SUBMISSION_IN_PROGRESS") {
            const lockMsg = data.error || data.message || "Another submission is currently in progress.";
            showToast(lockMsg, "warning");
            if (typeof fetchStats === "function") fetchStats();
            return;
        }

        if (data.success) {
            showToast(data.message, "success");
            invalidatePairDetailCache(selectedPairId);
            fetchStats();
            await fetchPairs();
            selectPair(selectedPairId, { forceRefresh: true });
        } else {
            showToast(data.error || "Action failed", "error");
        }
    } catch (err) {
        showToast("Error: " + err, "error");
    }
}

let currentFilteredOrders = [];

function updateLinkerBanner() {
    const currentText = document.getElementById("linker-current-order-text");
    const unlinkBtn = document.getElementById("btn-modal-unlink");
    if (!currentText) return;
    if (selectedPairDetail && selectedPairDetail.order) {
        currentText.innerHTML = `<strong style="color:var(--ug-yellow);">#${escapeHtml(selectedPairDetail.order.order_number)}</strong> (${escapeHtml(selectedPairDetail.order.registration_number)}) • VIN: ${escapeHtml(selectedPairDetail.order.vin || '—')} • <span class="badge badge-muted">${escapeHtml(selectedPairDetail.order.status || 'Active')}</span>`;
        if (unlinkBtn) unlinkBtn.style.display = "inline-flex";
    } else {
        currentText.innerText = "No order currently linked";
        if (unlinkBtn) unlinkBtn.style.display = "none";
    }
}

function openEditPlateModal() {
    openUnifiedLinkModal();
}

function openLinkOrderModal() {
    openUnifiedLinkModal();
}

async function openUnifiedLinkModal(pairId = null, defaultPlate = "") {
    if (pairId) {
        selectedPairId = pairId;
        if (!selectedPairDetail || selectedPairDetail.id !== pairId) {
            try {
                const res = await fetch(`/api/pairs/${pairId}/`);
                const data = await res.json();
                if (data.success && data.pair) {
                    selectedPairDetail = data.pair;
                    updateLinkerBanner();
                }
            } catch (e) {
                console.warn("Could not fetch pair detail:", e);
            }
        }
    }

    if (!selectedPairId && !selectedPairDetail) {
        showToast("Please select a pair first", "warning");
        return;
    }

    const input = document.getElementById("input-edit-plate");
    let initialPlate = defaultPlate || (selectedPairDetail && selectedPairDetail.registration_number_detected) || "";
    if (initialPlate.startsWith("PAIR-") || initialPlate.startsWith("MISSING-") || initialPlate === "UNREAD" || initialPlate === "UNKNOWN") {
        initialPlate = "";
    }
    if (input) {
        input.value = initialPlate;
    }

    openModal("modal-edit-plate");
    searchOrdersForLinking(initialPlate);
    setTimeout(() => {
        if (input) {
            input.focus();
            input.select();
        }
    }, 100);
}
window.openUnifiedLinkModal = openUnifiedLinkModal;

let linkSearchTimeout = null;
function onUnifiedPlateInput(val) {
    clearTimeout(linkSearchTimeout);
    linkSearchTimeout = setTimeout(() => {
        searchOrdersForLinking(val.trim());
    }, 180);
}

async function submitUnifiedLinkOrder(confirmSibling = false) {
    if (!selectedPairId) return;
    const input = document.getElementById("input-edit-plate");
    const query = input ? input.value.trim() : "";

    if (!query) {
        showToast("Please enter a plate or order number.", "warning");
        return;
    }

    try {
        const bodyParams = new URLSearchParams();
        bodyParams.append("action", "link_order");
        bodyParams.append("query", query);
        if (confirmSibling) {
            bodyParams.append("confirm_sibling", "1");
        }

        // If query matches any order in the currently filtered list, pass order_id for immediate linking
        const cleanQ = query.replace(/\s+/g, "").toUpperCase();
        const matched = currentFilteredOrders.find(o => {
            const cleanPlate = (o.registration_number || "").replace(/\s+/g, "").toUpperCase();
            const cleanOrder = (o.order_number || "").replace(/\s+/g, "").toUpperCase();
            const cleanVin = (o.vin || "").replace(/\s+/g, "").toUpperCase();
            return cleanPlate === cleanQ || cleanOrder === cleanQ || cleanVin === cleanQ;
        });
        if (matched) {
            bodyParams.append("order_id", matched.id);
        }

        const res = await fetch(`/api/pairs/${selectedPairId}/action/`, {
            method: "POST",
            headers: { "Content-Type": "application/x-www-form-urlencoded" },
            body: bodyParams.toString(),
        });
        const data = await res.json();
        if (data.success) {
            showToast(data.message || "Pair updated successfully!", "success");
            invalidatePairDetailCache(selectedPairId);
            closeModal("modal-edit-plate");
            await selectPair(selectedPairId, { forceRefresh: true });
            fetchStats();
            fetchPairs();
            if (typeof fetchBatchesList === "function") {
                void fetchBatchesList();
            }
        } else if (data.requires_confirmation) {
            const warningMsg = data.error || "A sibling collision was detected. Do you want to proceed and link this order anyway?";
            if (confirm(`⚠️ Warning: ${warningMsg}\n\nProceed with linking?`)) {
                await submitUnifiedLinkOrder(true);
            }
        } else {
            showToast(data.error || "Linking/update failed", "error");
        }
    } catch (err) {
        showToast("Error: " + err, "error");
    }
}
window.submitUnifiedLinkOrder = submitUnifiedLinkOrder;

async function submitEditPlate() {
    return submitUnifiedLinkOrder();
}

async function unlinkOrderFromSelectedPair() {
    if (!selectedPairId) return;
    try {
        const res = await fetch(`/api/pairs/${selectedPairId}/action/`, {
            method: "POST",
            headers: { "Content-Type": "application/x-www-form-urlencoded" },
            body: "action=unlink_order",
        });
        const data = await res.json();
        if (data.success) {
            showToast("Order unlinked successfully.", "info");
            invalidatePairDetailCache(selectedPairId);
            await selectPair(selectedPairId, { forceRefresh: true });
            updateLinkerBanner();
            fetchStats();
            fetchPairs();
            if (typeof fetchBatchesList === "function") {
                void fetchBatchesList();
            }
        } else {
            showToast(data.error || "Failed to unlink order", "error");
        }
    } catch (err) {
        showToast("Unlink error: " + err, "error");
    }
}

async function searchOrdersForLinking(q) {
    const container = document.getElementById("linker-orders-list");
    const countEl = document.getElementById("linker-orders-count");
    if (!container) return;

    try {
        const cleanQ = (q || "").trim();
        const isUnknown = !cleanQ || cleanQ.toUpperCase() === "UNKNOWN" || cleanQ.toUpperCase() === "UNREAD";
        const url = isUnknown ? `/api/orders/?for_linking=1&limit=50` : `/api/orders/?search=${encodeURIComponent(cleanQ)}&limit=50`;

        const res = await fetch(url);
        const data = await res.json();
        
        let orders = (data.success && data.orders) ? data.orders : [];
        let isFallback = false;

        // If specific search yielded 0 results, fall back to fetching all active orders
        if (orders.length === 0 && !isUnknown) {
            const fallbackRes = await fetch(`/api/orders/?for_linking=1&limit=50`);
            const fallbackData = await fallbackRes.json();
            if (fallbackData.success && fallbackData.orders && fallbackData.orders.length > 0) {
                orders = fallbackData.orders;
                isFallback = true;
            }
        }

        currentFilteredOrders = orders;

        if (countEl) {
            countEl.innerText = orders.length === 0 ? "0 orders found" : `${orders.length} order(s) available`;
        }

        if (orders.length === 0) {
            container.innerHTML = `
                <div style="padding:28px 16px; text-align:center;">
                    <div style="font-size:1.8rem; margin-bottom:8px;">⚠️</div>
                    <div style="font-size:0.92rem; font-weight:800; color:#ef4444;">No Available Orders</div>
                    <div style="color:var(--ug-text-muted); font-size:0.78rem; margin-top:4px;">
                        No active ITMS orders are currently available to link.
                    </div>
                </div>`;
            return;
        }

        const noteBanner = (isUnknown || isFallback) ? `
            <div style="padding:8px 12px; background:rgba(56, 189, 248, 0.1); border-bottom:1px solid rgba(56, 189, 248, 0.25); color:#38bdf8; font-size:0.78rem; font-weight:700; display:flex; align-items:center; gap:6px;">
                <span>⚡</span>
                <span>${isFallback ? `No exact match for "${escapeHtml(cleanQ)}". Select an active order below to link &amp; close:` : 'Select an active order below to link &amp; close:'}</span>
            </div>
        ` : '';

        container.innerHTML = `
            ${noteBanner}
            <table class="itms-grid-table">
                <thead>
                    <tr>
                        <th style="width:130px;">Order #</th>
                        <th style="width:120px;">Plate</th>
                        <th style="width:140px;">VIN / Chassis</th>
                        <th style="width:90px;">Status</th>
                        <th>Warehouse</th>
                        <th style="width:85px; text-align:right;">Action</th>
                    </tr>
                </thead>
                <tbody>
                    ${orders.map(o => `
                        <tr style="cursor:pointer;" onclick="linkOrderToPair(${o.id})" title="Click to link Order #${escapeHtml(o.order_number)}">
                            <td data-label="Order #"><strong style="color:var(--ug-yellow); font-family:var(--font-mono);">${escapeHtml(o.order_number)}</strong></td>
                            <td data-label="Plate"><strong style="color:#fff;">${escapeHtml(o.registration_number)}</strong></td>
                            <td data-label="VIN / Chassis" style="font-family:var(--font-mono); font-size:0.75rem; color:var(--ug-text-muted);">${escapeHtml(o.vin || '—')}</td>
                            <td data-label="Status"><span class="badge badge-muted">${escapeHtml(o.status || 'Active')}</span></td>
                            <td data-label="Warehouse" style="font-size:0.78rem; color:var(--ug-text-dim);">${escapeHtml(o.warehouse_name || '—')}</td>
                            <td data-label="Action" style="text-align:right;">
                                <button class="btn btn-primary" style="padding:3px 10px; font-size:0.75rem; font-weight:800;" onclick="event.stopPropagation(); linkOrderToPair(${o.id})">
                                    Link ➜
                                </button>
                            </td>
                        </tr>
                    `).join("")}
                </tbody>
            </table>
        `;
    } catch (err) {
        console.warn("Linker search error:", err);
    }
}
window.searchOrdersForLinking = searchOrdersForLinking;

async function linkOrderToPair(orderId, confirmSibling = false) {
    if (!selectedPairId) return;
    try {
        let body = `action=link_order&order_id=${orderId}`;
        if (confirmSibling) {
            body += "&confirm_sibling=1";
        }
        const res = await fetch(`/api/pairs/${selectedPairId}/action/`, {
            method: "POST",
            headers: { "Content-Type": "application/x-www-form-urlencoded" },
            body: body,
        });
        const data = await res.json();
        if (data.success) {
            showToast(data.message || "Order linked successfully!", "success");
            invalidatePairDetailCache(selectedPairId);
            closeModal("modal-edit-plate");
            await selectPair(selectedPairId, { forceRefresh: true });
            updateLinkerBanner();
            fetchStats();
            fetchPairs();
            if (typeof fetchBatchesList === "function") {
                void fetchBatchesList();
            }
        } else if (data.requires_confirmation) {
            const warningMsg = data.error || "A sibling collision was detected. Do you want to proceed and link this order anyway?";
            if (confirm(`⚠️ Warning: ${warningMsg}\n\nProceed with linking?`)) {
                await linkOrderToPair(orderId, true);
            }
        } else {
            showToast(data.error || "Linking failed", "error");
        }
    } catch (err) {
        showToast("Linking error: " + err, "error");
    }
}
window.linkOrderToPair = linkOrderToPair;

// Mobile Navigation Functions
function openQueueMobileInspector() {
    const pane = document.getElementById("queue-inspection-pane");
    if (pane) pane.classList.add("mobile-show");
}

function closeQueueMobileInspector() {
    const pane = document.getElementById("queue-inspection-pane");
    if (pane) pane.classList.remove("mobile-show");
}

function exportQueueCSV() {
    const scope = currentQueueDateScope || "ALL";
    window.location.href = `/api/pairs/export/csv/?scope=${encodeURIComponent(scope)}`;
}

/**
 * ============================================================================
 * DELETE PAIR CONTROLLER (Queue Interface)
 * Safe soft-delete with immediate vault file purge option.
 * ============================================================================
 */
function openDeletePairModal() {
    if (!selectedPairId) {
        showToast("Please select a pair to delete", "warning");
        return;
    }
    const plate = (selectedPairDetail ? selectedPairDetail.registration_number_detected : "") || "Unassigned Pair";
    setText("delete-pair-plate-label", plate);
    setText("delete-pair-id-label", selectedPairId);
    const purgeChk = document.getElementById("delete-pair-purge-files");
    if (purgeChk) purgeChk.checked = true;
    openModal("modal-delete-pair");
}

async function confirmDeletePair() {
    if (!selectedPairId) return;
    const pairIdToDelete = selectedPairId;
    const purgeFiles = document.getElementById("delete-pair-purge-files")?.checked !== false;
    const btn = document.getElementById("btn-confirm-delete-pair");
    const origText = btn ? btn.innerHTML : "Delete";
    if (btn) {
        btn.disabled = true;
        btn.innerHTML = `<span>⏳ Deleting...</span>`;
    }

    try {
        const res = await fetch(`/api/pairs/${pairIdToDelete}/action/`, {
            method: "POST",
            headers: { "Content-Type": "application/x-www-form-urlencoded" },
            body: `action=delete_pair&purge_files=${purgeFiles ? "true" : "false"}`,
        });
        const data = await res.json();
        if (data.success) {
            closeModal("modal-delete-pair");
            showToast(data.message || "Pair deleted successfully", "success");
            invalidatePairDetailCache(pairIdToDelete);

            // Optimistically remove pair from local pairsData array
            const removedIndex = pairsData.findIndex(p => p.id === pairIdToDelete);
            if (removedIndex !== -1) {
                pairsData.splice(removedIndex, 1);
            }

            _updateQueueBadgeCountsFromLocal();
            renderQueueCards();
            if (typeof fetchStats === "function") fetchStats();

            // Select adjacent pair in queue or clear inspector
            if (pairsData.length > 0) {
                const nextIndex = Math.min(removedIndex, pairsData.length - 1);
                selectPair(pairsData[nextIndex].id);
            } else {
                selectedPairId = null;
                selectedPairDetail = null;
                const emptyMsg = document.getElementById("queue-empty-selection");
                const inspector = document.getElementById("queue-pair-inspector");
                if (emptyMsg) emptyMsg.style.display = "flex";
                if (inspector) inspector.style.display = "none";
            }
        } else {
            showToast(data.error || "Failed to delete pair", "error");
        }
    } catch (err) {
        showToast("Error deleting pair: " + err, "error");
    } finally {
        if (btn) {
            btn.disabled = false;
            btn.innerHTML = origText;
        }
    }
}

/**
 * ============================================================================
 * REPLACE EVIDENCE IMAGE CONTROLLER (Queue & Batch Interfaces)
 * ============================================================================
 */
let activeReplaceContext = {
    mode: "pair", // "pair" or "image"
    pairId: null,
    side: "front", // "front" or "rear"
    imageId: null,
    batchId: null,
    selectedFile: null,
    selectedCandidateId: null,
    activeTab: "upload", // "upload" or "batch"
};

function openReplaceImageModal(side) {
    if (!selectedPairId || !selectedPairDetail) {
        showToast("Please select a pair first", "warning");
        return;
    }
    const sideLower = (side || "front").toLowerCase();
    const batchId = selectedPairDetail.batch_id || (pairsData.find(p => p.id === selectedPairId)?.batch_id) || "";

    activeReplaceContext = {
        mode: "pair",
        pairId: selectedPairId,
        side: sideLower,
        imageId: null,
        batchId: batchId,
        selectedFile: null,
        selectedCandidateId: null,
        activeTab: "upload",
    };

    const targetDesc = `${sideLower.toUpperCase()} Photo • Pair #${selectedPairId} (${selectedPairDetail.registration_number_detected || "No Plate"})`;
    setText("replace-target-desc", targetDesc);
    setText("replace-image-modal-title", `Replace ${sideLower.toUpperCase()} Evidence Photo`);
    const batchBadge = document.getElementById("replace-target-batch-badge");
    if (batchBadge) {
        batchBadge.innerText = batchId ? `Batch: ${batchId}` : "No Batch Scope";
    }

    const batchTabBtn = document.getElementById("tab-btn-replace-batch");
    if (batchTabBtn) {
        batchTabBtn.style.display = batchId ? "block" : "none";
    }

    clearReplaceFileSelection();
    activeReplaceContext.selectedCandidateId = null;

    const orientSelect = document.getElementById("replace-batch-filter-orient");
    if (orientSelect) {
        orientSelect.value = sideLower === "rear" ? "REAR" : "FRONT";
    }

    switchReplaceModalTab("upload");
    openModal("modal-replace-image");
}

function openReplaceBatchImageModal(imageId, batchId, orientation, fileName) {
    activeReplaceContext = {
        mode: "image",
        pairId: null,
        side: (orientation || "front").toLowerCase(),
        imageId: imageId,
        batchId: batchId || "",
        selectedFile: null,
        selectedCandidateId: null,
        activeTab: "upload",
    };

    const targetDesc = `Batch Photo: ${fileName || String(imageId).slice(0, 8)} (${orientation || 'Evidence'})`;
    setText("replace-target-desc", targetDesc);
    setText("replace-image-modal-title", "Replace Batch Evidence Photo");
    const batchBadge = document.getElementById("replace-target-batch-badge");
    if (batchBadge) {
        batchBadge.innerText = batchId ? `Batch: ${batchId}` : "Batch View";
    }

    const batchTabBtn = document.getElementById("tab-btn-replace-batch");
    if (batchTabBtn) {
        batchTabBtn.style.display = "none";
    }

    clearReplaceFileSelection();
    switchReplaceModalTab("upload");
    openModal("modal-replace-image");
}

function switchReplaceModalTab(tabName) {
    activeReplaceContext.activeTab = tabName;
    const isUpload = tabName === "upload";

    const uploadBtn = document.getElementById("tab-btn-replace-upload");
    const batchBtn = document.getElementById("tab-btn-replace-batch");
    const uploadPane = document.getElementById("replace-pane-upload");
    const batchPane = document.getElementById("replace-pane-batch");

    if (uploadBtn) {
        uploadBtn.classList.toggle("active", isUpload);
        uploadBtn.style.borderBottomColor = isUpload ? "var(--ug-yellow)" : "transparent";
        uploadBtn.style.color = isUpload ? "#ffffff" : "rgba(255, 255, 255, 0.7)";
    }
    if (batchBtn) {
        batchBtn.classList.toggle("active", !isUpload);
        batchBtn.style.borderBottomColor = !isUpload ? "var(--ug-yellow)" : "transparent";
        batchBtn.style.color = !isUpload ? "#ffffff" : "rgba(255, 255, 255, 0.7)";
    }
    if (uploadPane) uploadPane.style.display = isUpload ? "flex" : "none";
    if (batchPane) batchPane.style.display = !isUpload ? "flex" : "none";

    if (!isUpload && activeReplaceContext.batchId) {
        loadBatchCandidates();
    }
    updateReplaceSubmitButtonState();
}

function handleReplaceFileSelected(file) {
    if (!file) return;
    activeReplaceContext.selectedFile = file;

    const previewWrap = document.getElementById("replace-file-preview-wrap");
    const promptWrap = document.getElementById("replace-dropzone-prompt");
    const imgPreview = document.getElementById("replace-file-preview");
    const infoLabel = document.getElementById("replace-file-info");

    if (promptWrap) promptWrap.style.display = "none";
    if (previewWrap) previewWrap.style.display = "flex";

    const sizeMB = (file.size / (1024 * 1024)).toFixed(2);
    if (infoLabel) infoLabel.innerText = `${file.name} (${sizeMB} MB)`;

    if (imgPreview) {
        const reader = new FileReader();
        reader.onload = (e) => {
            imgPreview.src = e.target.result;
        };
        reader.readAsDataURL(file);
    }
    updateReplaceSubmitButtonState();
}

function clearReplaceFileSelection() {
    activeReplaceContext.selectedFile = null;
    const input = document.getElementById("replace-file-input");
    if (input) input.value = "";
    const previewWrap = document.getElementById("replace-file-preview-wrap");
    const promptWrap = document.getElementById("replace-dropzone-prompt");
    const imgPreview = document.getElementById("replace-file-preview");

    if (previewWrap) previewWrap.style.display = "none";
    if (promptWrap) promptWrap.style.display = "block";
    if (imgPreview) imgPreview.src = "";
    updateReplaceSubmitButtonState();
}

async function loadBatchCandidates() {
    if (!activeReplaceContext.batchId) return;
    const orient = document.getElementById("replace-batch-filter-orient")?.value || "ALL";
    const unassignedOnly = document.getElementById("replace-batch-filter-unassigned")?.checked ? "true" : "false";

    const grid = document.getElementById("replace-candidates-grid");
    const loading = document.getElementById("replace-candidates-loading");
    const empty = document.getElementById("replace-candidates-empty");

    if (grid) grid.innerHTML = "";
    if (loading) loading.style.display = "block";
    if (empty) empty.style.display = "none";

    try {
        const url = `/api/batches/${encodeURIComponent(activeReplaceContext.batchId)}/candidates/?orientation=${encodeURIComponent(orient)}&unassigned_only=${unassignedOnly}`;
        const res = await fetch(url);
        const data = await res.json();
        if (loading) loading.style.display = "none";

        if (data.success && data.candidates && data.candidates.length > 0) {
            if (empty) empty.style.display = "none";
            grid.innerHTML = data.candidates.map(c => {
                const isSelected = activeReplaceContext.selectedCandidateId === c.id;
                const imgSrc = escapeHtml(c.preview_url || c.url || c.thumb_url || "");
                return `
                    <div class="candidate-tile ${isSelected ? 'selected' : ''}" onclick="selectBatchCandidate('${escapeHtml(c.id)}')" id="cand-tile-${escapeHtml(c.id)}">
                        <div style="height:165px; background:#070a10; display:flex; align-items:center; justify-content:center; overflow:hidden;">
                            <img src="${imgSrc}" alt="Candidate" loading="lazy" style="width:100%; height:100%; object-fit:contain; image-rendering:-webkit-optimize-contrast;">
                        </div>
                        <div style="padding:6px 8px; font-size:0.72rem; display:flex; flex-direction:column; gap:3px;">
                            <div style="display:flex; justify-content:space-between; align-items:center;">
                                <span class="badge ${c.orientation === 'REAR' ? 'badge-yellow' : 'badge-green'}" style="font-size:0.64rem; padding:1px 5px; color:#ffffff !important; font-weight:800;">${escapeHtml(c.orientation || 'PHOTO')}</span>
                                <span style="color:rgba(255,255,255,0.75); font-size:0.65rem;">${escapeHtml(c.captured_at || '')}</span>
                            </div>
                            <div style="font-weight:800; font-family:var(--font-mono); color:#ffffff !important; font-size:0.82rem; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">
                                ${escapeHtml(c.detected_plate || 'Unread Plate')}
                            </div>
                            <div style="font-size:0.68rem; font-weight:700; color:${c.is_assigned ? '#f59e0b' : '#34d399'};">
                                ${c.is_assigned ? `Pair #${c.current_pair_id || 'Assigned'}` : '● Unassigned'}
                            </div>
                        </div>
                    </div>
                `;
            }).join("");
        } else {
            if (empty) {
                empty.innerText = "No eligible candidate photos found in this batch.";
                empty.style.display = "block";
            }
        }
    } catch (err) {
        if (loading) loading.style.display = "none";
        if (empty) {
            empty.innerText = "Error loading candidate photos: " + err;
            empty.style.display = "block";
        }
    }
}

function selectBatchCandidate(candidateId) {
    activeReplaceContext.selectedCandidateId = candidateId;
    document.querySelectorAll(".candidate-tile").forEach(el => {
        el.style.borderColor = "var(--ug-border)";
        el.classList.remove("selected");
    });
    const selectedEl = document.getElementById(`cand-tile-${candidateId}`);
    if (selectedEl) {
        selectedEl.style.borderColor = "var(--ug-yellow)";
        selectedEl.classList.add("selected");
    }
    updateReplaceSubmitButtonState();
}

function updateReplaceSubmitButtonState() {
    const btn = document.getElementById("btn-submit-replace-image");
    const hint = document.getElementById("replace-status-hint");
    if (!btn) return;

    let canSubmit = false;
    let hintText = "Select a file or candidate image";

    if (activeReplaceContext.activeTab === "upload") {
        if (activeReplaceContext.selectedFile) {
            canSubmit = true;
            hintText = `Ready to upload ${activeReplaceContext.selectedFile.name}`;
        } else {
            hintText = "Please select or drop a replacement photo";
        }
    } else {
        if (activeReplaceContext.selectedCandidateId) {
            canSubmit = true;
            hintText = "Candidate photo selected from batch";
        } else {
            hintText = "Click a photo from the grid to select as replacement";
        }
    }

    btn.disabled = !canSubmit;
    if (hint) hint.innerText = hintText;
}

async function submitReplaceImage() {
    const btn = document.getElementById("btn-submit-replace-image");
    const origText = btn ? btn.innerHTML : "Replace Photo";
    const purgeOld = document.getElementById("replace-purge-old-chk")?.checked !== false;

    if (btn) {
        btn.disabled = true;
        btn.innerHTML = "⏳ Replacing...";
    }

    try {
        if (activeReplaceContext.mode === "pair") {
            const formData = new FormData();
            formData.append("action", "replace_image");
            formData.append("side", activeReplaceContext.side);
            formData.append("purge_old", purgeOld ? "true" : "false");

            if (activeReplaceContext.activeTab === "upload") {
                if (!activeReplaceContext.selectedFile) {
                    showToast("Please choose a file to upload", "warning");
                    return;
                }
                formData.append("source", "upload");
                formData.append("photo", activeReplaceContext.selectedFile);
            } else {
                if (!activeReplaceContext.selectedCandidateId) {
                    showToast("Please select a candidate photo from the batch", "warning");
                    return;
                }
                formData.append("source", "batch");
                formData.append("image_id", activeReplaceContext.selectedCandidateId);
            }

            const res = await fetch(`/api/pairs/${activeReplaceContext.pairId}/action/`, {
                method: "POST",
                body: formData,
            });
            const data = await res.json();
            if (data.success) {
                closeModal("modal-replace-image");
                showToast(data.message || "Photo replaced successfully", "success");

                if (typeof selectPair === "function" && selectedPairId === activeReplaceContext.pairId) {
                    await selectPair(activeReplaceContext.pairId);
                }
                if (typeof fetchPairs === "function") {
                    fetchPairs();
                }
                if (typeof fetchStats === "function") {
                    fetchStats();
                }
            } else {
                showToast(data.error || "Failed to replace image", "error");
            }
        } else if (activeReplaceContext.mode === "image") {
            if (!activeReplaceContext.selectedFile) {
                showToast("Please choose a file to upload", "warning");
                return;
            }
            const formData = new FormData();
            formData.append("photo", activeReplaceContext.selectedFile);
            formData.append("purge_old", purgeOld ? "true" : "false");

            const res = await fetch(`/api/images/${encodeURIComponent(activeReplaceContext.imageId)}/replace/`, {
                method: "POST",
                body: formData,
            });
            const data = await res.json();
            if (data.success) {
                closeModal("modal-replace-image");
                showToast(data.message || "Batch photo replaced successfully", "success");

                if (typeof batchDetailsCache !== "undefined" && activeReplaceContext.batchId) {
                    delete batchDetailsCache[activeReplaceContext.batchId];
                }
                if (typeof fetchBatchPhotos === "function" && activeReplaceContext.batchId) {
                    fetchBatchPhotos(activeReplaceContext.batchId);
                }
                if (typeof fetchBatchesList === "function") {
                    fetchBatchesList();
                }
            } else {
                showToast(data.error || "Failed to replace photo", "error");
            }
        }
    } catch (err) {
        showToast("Error replacing image: " + err, "error");
    } finally {
        if (btn) {
            btn.disabled = false;
            btn.innerHTML = origText;
            updateReplaceSubmitButtonState();
        }
    }
}

window.addEventListener("shiftDateChanged", (e) => {
    const info = (e && e.detail) ? e.detail : null;
    currentQueueBatchFilter = "ACTIVE";
    const d = info ? (info.date || info.suffix || null) : null;
    void fetchPairs(d);
});
