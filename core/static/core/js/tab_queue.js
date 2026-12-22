/**
 * CLOSE Copilot - Review (tab 4)
 * Pair list, front and rear photos, plate check, order link/unlink, approve / swap / edit / submit.
 * On phones the list shows first; tapping a pair opens the pair view over it (closeQueueMobileInspector goes back).
 */

let currentQueueBatchFilter = "ACTIVE";
let _queuePairsLoaded = false;
let _queueSearchDebounceTimer = null;
let _queueRenderChunk = 80;
let _queueRenderLimit = _queueRenderChunk;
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
    const prev = container.querySelector(".rv-row.selected");
    if (prev && Number(prev.dataset.pairId) !== Number(pairId)) {
        prev.classList.remove("selected");
        prev.removeAttribute("aria-current");
    }
    const target = container.querySelector(`.rv-row[data-pair-id="${pairId}"]`);
    if (!target) return false;
    target.classList.add("selected");
    target.setAttribute("aria-current", "true");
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
    setText("qcount-all", String(pairsData.length));
    setText("qcount-review", String(review));
    setText("qcount-approved", String(approved));
    setText("qcount-issues", String(issues));
    setText("qcount-done", String(done));
}

function showMoreQueueCards() {
    _queueRenderLimit += _queueRenderChunk;
    renderQueueCards();
}
window.showMoreQueueCards = showMoreQueueCards;

function _bindQueueScrollLoader(container) {
    if (_queueScrollListenerBound || !container) return;
    const scrollHost = container.closest(".rv-list") || container;
    _queueScrollListenerBound = true;
    scrollHost.addEventListener("scroll", () => {
        const remaining = scrollHost.scrollHeight - scrollHost.scrollTop - scrollHost.clientHeight;
        if (remaining < 180) {
            const totalFiltered = getFilteredQueuePairs().length;
            if (_queueRenderLimit < totalFiltered) {
                showMoreQueueCards();
            }
        }
    }, { passive: true });
}

/* ---------- Small display helpers (Review only) ---------- */

/** "UFB774G" -> "UFB 774G" for display. Data and search keep the raw value. */
function rvPlateText(raw) {
    const s = String(raw || "").trim().toUpperCase();
    if (!s) return "";
    const m = /^([A-Z]{3})\s?(\d{3}[A-Z]?)$/.exec(s);
    return m ? `${m[1]} ${m[2]}` : s;
}

/** Yellow (PMO, private) plate when the order says so; white otherwise. */
function rvIsYellowPlate(p) {
    if (!p) return false;
    const parts = [
        p.order && p.order.service_type,
        p.hardware && p.hardware.service_type,
        p.order && p.order.front_plate_type,
        p.plate_category,
    ];
    return /\bPMO\b|YELLOW|PRIVATE/i.test(parts.filter(Boolean).join(" "));
}

function rvPlateChip(p, extraClass = "") {
    const raw = p.registration_number_detected || "";
    const unread = !raw || /^(PAIR-|MISSING-)/.test(raw) || raw === "UNREAD" || raw === "UNKNOWN";
    const text = unread ? "No plate" : rvPlateText(raw);
    const cls = ["plate", rvIsYellowPlate(p) ? "pmo" : "", unread ? "bad" : "", extraClass].filter(Boolean).join(" ");
    return `<span class="${cls}">${escapeHtml(text)}</span>`;
}

/** Plain-words status. bad=true only for problems someone must fix. */
function rvPairStatus(p, openFlags = 0) {
    const st = p.verification_status || "PENDING_REVIEW";
    const hasOrder = !!(p.order || p.order_number);
    const hasFront = p.has_front !== undefined ? p.has_front : !!(p.front || p.front_image);
    const hasRear = p.has_rear !== undefined ? p.has_rear : !!(p.rear || p.rear_image);
    if (st === "SUBMITTED") return { text: "Done, sent to ITMS", bad: false };
    if (openFlags > 0) return { text: openFlags > 1 ? `${openFlags} flags from the inspector` : "Flagged by the inspector", bad: true };
    if (st === "FAILED") return { text: "ITMS did not accept it", bad: true };
    if (st === "UNREGISTERED") return { text: "Vehicle not registered on ITMS", bad: true };
    if (st === "OFFLINE_OUTBOX") return { text: "Waiting to send (offline)", bad: true };
    if (!hasFront && !hasRear) return { text: "Both photos missing", bad: true };
    if (!hasFront) return { text: "Front photo missing", bad: true };
    if (!hasRear) return { text: "Rear photo missing", bad: true };
    if (st === "INCOMPLETE") return { text: "Photo missing", bad: true };
    if (!hasOrder) return { text: "No order found", bad: true };
    if (st === "CONFLICT") return { text: p.conflict_reason || "Plate does not match the order", bad: true };
    if (st === "APPROVED") return { text: "Approved", bad: false };
    return { text: "Ready to approve", bad: false };
}

/** The black "Submit N approved" button and the line under the page title. */
function renderQueueSubmitButton(count, shiftDate) {
    const n = Number(count) || 0;
    const btn = document.getElementById("btn-queue-batch-submit");
    if (btn) {
        btn.innerHTML = `Submit ${n} approved <kbd>B</kbd>`;
        btn.disabled = (n === 0);
        btn.style.opacity = "";
        btn.style.cursor = "";
        btn.onclick = () => triggerBatchSubmit("ALL", shiftDate);
    }
    const text = document.getElementById("queue-approved-count-text");
    if (text) {
        text.innerText = n === 0 ? "Nothing approved yet" : `${n} approved, ready to submit`;
    }
    setText("kpi-approved", n);
}
window.renderQueueSubmitButton = renderQueueSubmitButton;

function rvUpdatePosition() {
    const list = getFilteredQueuePairs();
    const idx = list.findIndex(p => p.id === selectedPairId);
    const label = idx >= 0 ? `Pair ${idx + 1} of ${list.length}` : "";
    setText("qdetail-pos", label);
    setText("qdetail-pos-phone", idx >= 0 ? `${idx + 1} of ${list.length}` : "");
}

/* ---------- Scope, search, filters ---------- */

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
        _queueRenderLimit = _queueRenderChunk;
        filterWorkQueue();
        return;
    }
    _queueSearchDebounceTimer = setTimeout(() => {
        _queueRenderLimit = _queueRenderChunk;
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
    _queueRenderLimit = _queueRenderChunk;
    filterWorkQueue();
}

// Esc in the search box clears it (the global handler then leaves the box).
document.addEventListener("DOMContentLoaded", () => {
    const input = document.getElementById("queue-search-input");
    if (input) {
        input.addEventListener("keydown", (e) => {
            if (e.key === "Escape" && input.value) {
                input.value = "";
                onQueueSearchInput("");
            }
        });
    }
});

function cycleQueueDateScope() {
    const scopes = ["TODAY", "ACTIVE_BATCH", "CARRYOVER", "ALL"];
    const idx = scopes.indexOf(currentQueueDateScope);
    const nextScope = scopes[(idx + 1) % scopes.length];
    setQueueDateScope(nextScope);
    if (typeof showToast === "function") {
        const names = { TODAY: "today", ACTIVE_BATCH: "latest batch", CARRYOVER: "earlier days", ALL: "all days" };
        showToast(`Showing pairs: ${names[nextScope] || nextScope}`, "info");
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
            const serverChunk = Number(data.render_chunk_size);
            if (Number.isFinite(serverChunk) && serverChunk > 0) {
                _queueRenderChunk = Math.max(20, Math.min(500, Math.round(serverChunk)));
            }
            _queueRenderLimit = _queueRenderChunk;
            invalidatePairDetailCache();

            // Batch choices
            const select = document.getElementById("queue-batch-select");
            if (select) {
                const curBatch = currentQueueBatchFilter || "ACTIVE";
                const activeLabel = data.active_batch_id
                    ? `Latest batch (${escapeHtml(data.active_batch_label || data.active_batch_id)})`
                    : "Latest batch (none yet)";
                const allLabel = data.shift_display && data.shift_display !== "All Dates"
                    ? "All batches this day"
                    : "All batches";

                let optionsHtml = `
                    <optgroup label="This working day">
                        <option value="ACTIVE" ${curBatch === "ACTIVE" ? "selected" : ""}>${activeLabel}</option>
                        <option value="ALL" ${curBatch === "ALL" ? "selected" : ""}>${allLabel}</option>
                    </optgroup>
                `;
                if (data.batches && data.batches.length > 0) {
                    optionsHtml += `
                        <optgroup label="One batch">
                            ${data.batches.map((b, idx) => {
                                const isSel = (curBatch === b.batch_id);
                                const time = (b.created_at || "").slice(11, 16);
                                const latest = b.is_active ? ", latest" : "";
                                return `<option value="${escapeHtml(b.batch_id)}" ${isSel ? "selected" : ""}>Batch ${idx + 1}: ${escapeHtml(b.source_label || b.batch_id)}${time ? ` (${escapeHtml(time)}${latest})` : ""}</option>`;
                            }).join("")}
                        </optgroup>
                    `;
                } else {
                    optionsHtml += `
                        <optgroup label="One batch">
                            <option value="" disabled>No batches on this day</option>
                        </optgroup>
                    `;
                }
                select.innerHTML = optionsHtml;
                if (select.querySelector(`option[value="${curBatch}"]`)) {
                    select.value = curBatch;
                }
            }

            // Filter counts
            if (data.counts) {
                const put = (id, v) => setText(id, v !== undefined && v !== null ? String(v) : "");
                put("qcount-all", data.counts.all);
                put("qcount-review", data.counts.review);
                put("qcount-approved", data.counts.approved);
                put("qcount-issues", data.counts.issues);
                put("qcount-done", data.counts.done !== undefined ? data.counts.done : data.counts.submitted);
            }

            // Submit approved (all batches of the working day)
            const shiftApprovedCount = (data.shift_approved_count !== undefined)
                ? data.shift_approved_count
                : (data.counts && data.counts.shift_approved !== undefined ? data.counts.shift_approved : (data.counts ? data.counts.approved : pairsData.filter(p => p.verification_status === "APPROVED").length));
            renderQueueSubmitButton(shiftApprovedCount, currentShiftDate);

            renderQueueCards();
            if (pairsData.length > 0 && !selectedPairId) {
                // Pre-select the first pair for the desktop detail, without opening the phone pair view.
                selectPair(pairsData[0].id, { keepListOnPhone: true });
            } else {
                rvUpdatePosition();
            }
        }
    } catch (err) {
        console.warn("Queue fetch error:", err);
    }
}
window.fetchPairs = fetchPairs;

function setWorkQueueFilter(filter) {
    currentQueueFilter = filter;
    document.querySelectorAll("#pane-queue .queue-filter-pill").forEach(p => {
        const on = p.getAttribute("data-filter") === filter;
        p.classList.toggle("active", on);
        p.setAttribute("aria-selected", on ? "true" : "false");
    });
    _queueRenderLimit = _queueRenderChunk;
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
    const searchCompact = searchVal.replace(/\s+/g, "");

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

        // Search text (plate, order number, batch; spaces ignored)
        if (searchVal) {
            const plate = (p.registration_number_detected || "").toUpperCase();
            const orderNo = (p.order_number || (p.order ? p.order.order_number : "") || "").toUpperCase();
            const batchId = (p.batch_id || "").toUpperCase();
            return plate.includes(searchCompact) || orderNo.includes(searchVal) || batchId.includes(searchVal);
        }
        return true;
    });
}

function rvEmptyState(title, text, actionHtml = "") {
    return `<div class="rv-empty">
        <h3>${title}</h3>
        <p class="muted">${text}</p>
        ${actionHtml}
    </div>`;
}

function renderQueueCards() {
    const container = document.getElementById("queue-cards-container");
    if (!container) return;
    _bindQueueScrollLoader(container);
    const filtered = getFilteredQueuePairs();

    if (filtered.length === 0) {
        const searching = !!(document.getElementById("queue-search-input") || {}).value;
        if (searching) {
            container.innerHTML = rvEmptyState("Nothing found", "No pair matches your search. Check the plate or clear the search.",
                `<button type="button" class="c-btn sm" onclick="clearQueueSearch()">Clear search</button>`);
            return;
        }
        if (currentQueueFilter === "PENDING" || currentQueueFilter === "REVIEW") {
            const approvedCount = pairsData.filter(p => p.verification_status === "APPROVED" && (p.order || p.order_number)).length;
            if (approvedCount > 0) {
                container.innerHTML = rvEmptyState("All pairs reviewed",
                    `Nothing is waiting for review. ${approvedCount} approved pair${approvedCount === 1 ? " is" : "s are"} ready for ITMS.`,
                    `<button type="button" class="c-btn primary sm" onclick="triggerBatchSubmit('ALL')">Submit ${approvedCount} approved <kbd>B</kbd></button>`);
                return;
            }
        }
        if (typeof isBatchIngesting !== "undefined" && isBatchIngesting) {
            container.innerHTML = rvEmptyState("Photos are uploading",
                "Pairs show up here by themselves as soon as the upload finishes.",
                `<button type="button" class="c-btn sm" onclick="openModal('modal-batch-upload')">${icon("view")} See upload progress</button>`);
            return;
        }
        const filterWords = {
            PENDING: "No pairs are waiting for review.",
            REVIEW: "No pairs are waiting for review.",
            APPROVED: "No approved pairs yet.",
            ISSUES: "Nothing needs attention.",
            SUBMITTED: "No pairs sent to ITMS yet.",
        };
        container.innerHTML = rvEmptyState("No pairs here",
            filterWords[currentQueueFilter] || "No pairs for this day and batch yet. Upload photos, or pick another batch or day.");
        return;
    }

    const selectedIdx = filtered.findIndex(p => p.id === selectedPairId);
    if (selectedIdx >= _queueRenderLimit) {
        _queueRenderLimit = selectedIdx + _queueRenderChunk;
    }
    const visible = filtered.slice(0, _queueRenderLimit);
    const remaining = filtered.length - visible.length;

    container.innerHTML = visible.map(p => {
        const isSelected = p.id === selectedPairId;
        const st = rvPairStatus(p, p.open_flags || 0);
        const orderNo = p.order ? p.order.order_number : (p.order_number || "");
        const time = (p.updated_at || "").slice(0, 5);
        const sub = [orderNo || "No order", time, p.is_carryover ? "earlier day" : ""].filter(Boolean).join(" · ");
        return `<button type="button" role="listitem" class="rv-row ${isSelected ? "selected" : ""}" data-pair-id="${p.id}" onclick="selectPair(${p.id})" ${isSelected ? 'aria-current="true"' : ""}>
            ${rvPlateChip(p)}
            <span class="rv-row-text">
                <span class="rv-row-status ${st.bad ? "bad" : ""}">${escapeHtml(st.text)}</span>
                <span class="rv-row-sub muted tnum">${escapeHtml(sub)}</span>
            </span>
            ${p.open_flags ? `<span class="rv-row-flag" title="Open flags hold this pair back from ITMS">${icon("flag")}<span class="sr-only">Flagged</span></span>` : ""}
        </button>`;
    }).join("") + (remaining > 0
        ? `<div class="rv-more-wrap" style="padding:10px 8px; text-align:center;"><button type="button" class="c-btn sm" onclick="showMoreQueueCards()" style="width:100%;">Show ${remaining} more pair${remaining === 1 ? "" : "s"}</button></div>`
        : "");
    rvUpdatePosition();
}

function navigateQueue(delta) {
    // Moves through the pairs shown in the list (filter and search applied), not hidden ones.
    const list = getFilteredQueuePairs();
    if (!list.length) return;
    const currentIndex = list.findIndex(p => p.id === selectedPairId);
    let nextIndex = currentIndex === -1 ? (delta > 0 ? 0 : list.length - 1) : currentIndex + delta;
    if (nextIndex < 0) nextIndex = 0;
    if (nextIndex >= list.length) nextIndex = list.length - 1;
    if (list[nextIndex].id !== selectedPairId) selectPair(list[nextIndex].id, { advance: true });
}

function rvSetDetailStatus(p) {
    const stEl = document.getElementById("qdetail-status");
    if (!stEl) return;
    const listEntry = pairsData.find(x => x.id === p.id);
    const st = rvPairStatus(p, listEntry ? (listEntry.open_flags || 0) : 0);
    stEl.className = `rv-status${st.bad ? " bad" : ""}`;
    stEl.innerText = st.text;
}

function rvShowPhoto(side, img) {
    const el = document.getElementById(`qimg-${side}`);
    const ph = document.getElementById(`q${side}-placeholder`);
    const box = el ? el.closest(".rv-photo-view") : null;
    if (!el) return;
    if (img && (img.preview_url || img.thumb_url || img.url)) {
        const src = img.preview_url || img.thumb_url || img.url;
        el.dataset.fullUrl = img.url || "";
        delete el.dataset.triedFull;
        if (el.getAttribute("src") !== src) {
            // Hide the last pair's photo until this one arrives: on a slow connection the old car
            // must not sit under the new plate.
            el.style.visibility = "hidden";
            el.onload = () => { el.style.visibility = ""; };
            el.src = src;
        }
        el.style.opacity = "1";
        el.style.display = "block";
        if (ph) ph.style.display = "none";
        if (box) { box.classList.remove("is-missing"); box.closest(".rv-photo").classList.remove("is-missing"); }
    } else {
        el.src = "";
        el.style.visibility = "";
        el.dataset.fullUrl = "";
        el.style.opacity = "1";
        el.style.display = "none";
        if (ph) ph.style.display = "flex";
        if (box) { box.classList.add("is-missing"); box.closest(".rv-photo").classList.add("is-missing"); }
    }
    setText(`q${side}-timestamp`, img && img.captured_at ? img.captured_at : "--:--:--");
    setText(`q${side}-ocr-text`, img && img.detected_plate ? rvPlateText(img.detected_plate) : "nothing");
    setText(`q${side}-ocr-conf`, img && typeof img.ocr_confidence === "number" ? img.ocr_confidence.toFixed(0) + "%" : "--%");
}

/**
 * Keeps the selected row in view inside the pair list only (never scrolls the page or the open pair
 * view). Moving down, the row after it stays visible too, so the list always shows what comes next.
 */
function rvKeepRowInView(pairId) {
    const row = document.querySelector(`#queue-cards-container .rv-row[data-pair-id="${pairId}"]`);
    if (!row) return;
    const list = row.closest(".rv-list");
    const scrollsItself = list && list.scrollHeight > list.clientHeight + 1
        && getComputedStyle(list).overflowY !== "visible";
    const rowH = row.offsetHeight || 60;
    if (scrollsItself) {
        const top = row.getBoundingClientRect().top - list.getBoundingClientRect().top + list.scrollTop;
        const wantTop = top - rowH;                                   // one row of context above
        const wantBottom = top + rowH * 2 - list.clientHeight;         // and the next row below
        if (list.scrollTop > wantTop) list.scrollTop = Math.max(0, wantTop);
        else if (list.scrollTop < wantBottom) list.scrollTop = wantBottom;
        return;
    }
    // Phones: the list scrolls with the page, under the pair view. Move it instantly so the list is
    // at the right place when the pair view closes, without animating behind it.
    const r = row.getBoundingClientRect();
    const viewH = window.innerHeight || document.documentElement.clientHeight;
    if (r.top < rowH) window.scrollBy({ top: r.top - rowH, behavior: "instant" });
    else if (r.bottom + rowH > viewH) window.scrollBy({ top: r.bottom + rowH - viewH, behavior: "instant" });
}

function _applySelectedPairDetail(p) {
    selectedPairDetail = p;

    document.getElementById("queue-studio-empty").style.display = "none";
    document.getElementById("queue-studio-content").style.display = "flex";

    // Plate chip (yellow for PMO orders)
    const plateEl = document.getElementById("qdetail-plate");
    if (plateEl) {
        const raw = p.registration_number_detected || "";
        const unread = !raw || /^(PAIR-|MISSING-)/.test(raw) || raw === "UNREAD" || raw === "UNKNOWN";
        plateEl.innerText = unread ? "No plate" : rvPlateText(raw);
        plateEl.className = `plate lg${rvIsYellowPlate(p) ? " pmo" : ""}${unread ? " bad" : ""}`;
    }
    rvSetDetailStatus(p);
    rvUpdatePosition();

    // Conflict alert (only for plate-vs-order mismatches when an order is linked;
    // unlinked pairs already show "No order linked" + "No order found" in .rv-pair-head)
    const hasOrder = !!p.order;
    const isConflict = hasOrder && p.verification_status === "CONFLICT";
    const conflictBanner = document.getElementById("qdetail-conflict-banner");
    if (conflictBanner) {
        if (isConflict) {
            conflictBanner.style.display = "flex";
            let displayNote = p.operator_note || "";
            if (displayNote.includes(" | Order Conflict:")) {
                displayNote = displayNote.split(" | ")[0];
            }
            setText("qdetail-conflict-title", p.conflict_reason || "Plate and order do not agree");
            setText("qdetail-conflict-msg", displayNote || "Check the plate against the order, then fix the plate or link the right order.");
        } else {
            conflictBanner.style.display = "none";
        }
    }

    // Batch line
    const batchEl = document.getElementById("qdetail-batch-badge");
    if (batchEl) {
        const batchLabel = p.batch_id || "";
        batchEl.className = "muted";
        if (p.is_latest_batch) batchEl.innerText = batchLabel ? `Latest batch, ${batchLabel}` : "Latest batch";
        else if (p.is_today) batchEl.innerText = batchLabel ? `Today, ${batchLabel}` : "Today";
        else if (p.is_carryover) batchEl.innerText = batchLabel ? `From an earlier batch, ${batchLabel}` : "From an earlier batch";
        else batchEl.innerText = batchLabel ? `Batch ${batchLabel}` : "";
    }

    const deltaSec = p.time_delta_sec ?? p.timestamp_delta_seconds;
    setText("qdetail-delta", deltaSec !== null && deltaSec !== undefined ? `${deltaSec.toFixed(1)} s` : "Not known");

    // Order line
    const orderEl = document.getElementById("qdetail-order-no");
    const btnQuickUnlink = document.getElementById("btn-quick-unlink-order");
    const btnQuickLink = document.getElementById("btn-quick-link-order");
    if (p.order) {
        const service = p.order.service_type ? `, ${p.order.service_type}` : "";
        if (orderEl) orderEl.innerText = `Order ${p.order.order_number}${service}`;
        if (btnQuickUnlink) btnQuickUnlink.style.display = "inline-flex";
        if (btnQuickLink) btnQuickLink.innerText = "Link";
    } else {
        if (orderEl) orderEl.innerText = "No order linked";
        if (btnQuickUnlink) btnQuickUnlink.style.display = "none";
        if (btnQuickLink) btnQuickLink.innerText = "Link";
    }

    // Order, plates and trackers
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
    setText("hw-reg-num", rvPlateText(hw.registration_number || p.registration_number_detected) || "—");
    setText("hw-front-plate", hw.front_plate || (p.kit && p.kit.front_plate) || "—");
    setText("hw-rear-plate", hw.rear_plate || (p.kit && p.kit.rear_plate) || "—");
    setText("hw-gps-tracker", hw.gps_tracker || (p.kit && p.kit.gps_tracker) || "—");
    setText("hw-front-beacon", hw.front_beacon || (p.kit && p.kit.front_tracker) || "—");
    setText("hw-rear-beacon", hw.rear_beacon || (p.kit && p.kit.rear_tracker) || "—");

    // Photos
    rvShowPhoto("front", p.front || p.front_image);
    rvShowPhoto("rear", p.rear || p.rear_image);

    // Plate check
    const detected = rvPlateText(p.registration_number_detected) || "---";
    const orderPlate = p.order ? rvPlateText(p.order.registration_number) : "";
    setText("qcomp-detected", detected);
    setText("qcomp-order-plate", orderPlate || "No order");
    const plateMismatch = !!(orderPlate && detected !== orderPlate);
    const detEl = document.getElementById("qcomp-detected");
    if (detEl) detEl.classList.toggle("bad", plateMismatch);
    const viaWords = { VISION: "by plate reading", ORDER_PRIOR: "guided by the order", MANUAL: "typed by hand", REPAIR: "re-paired by hand", MOBILE_CONVEYOR: "paired on the phone" };
    const via = viaWords[p.matched_via] || (p.match_type || p.matched_via || "");
    setText("qcomp-score", p.match_score !== null && p.match_score !== undefined ? `${p.match_score.toFixed(0)}%${via ? ", " + via : ""}` : "Not matched");
    setText("hw-vin", p.order ? (p.order.vin || "—") : "—");
    setText("qcomp-warehouse", p.order ? (p.order.warehouse_name || "Uganda Hub") : "—");
    setText("qcomp-officer", p.order ? (p.order.installation_officer || "Station Officer") : "—");
    setText("qcomp-complete", p.is_complete ? "Front and rear" : "One photo missing");
    const compEl = document.getElementById("qcomp-complete");
    if (compEl) compEl.classList.toggle("bad", !p.is_complete);
    setText("qcomp-batch", p.batch_id || (p.batch ? p.batch.batch_id : "—"));
    // The match strategy is shown inside #qcomp-score ("86%, by chassis number").
}

async function selectPair(pairId, opts = {}) {
    selectedPairId = pairId;
    if (!_syncQueueCardSelection(pairId)) {
        renderQueueCards();
    } else {
        rvUpdatePosition();
    }
    rvKeepRowInView(pairId);

    // Moving on to the next pair (approve): show it from the top, photos first.
    if (opts && opts.advance) {
        const pane = document.getElementById("queue-inspection-pane");
        if (pane) {
            pane.scrollTop = 0;
            pane.querySelectorAll(".rv-scroll").forEach(el => { el.scrollTop = 0; });
        }
    }

    // On phones a tap opens the pair view (not the automatic first pick)
    if (!(opts && opts.keepListOnPhone) && typeof openQueueMobileInspector === "function") {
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
    // The preview failed (not made yet, or archived): try the original once before giving up.
    if (img && img.dataset.fullUrl && !img.dataset.triedFull && img.getAttribute("src") !== img.dataset.fullUrl) {
        img.dataset.triedFull = "1";
        img.src = img.dataset.fullUrl;
        return;
    }
    if (img) {
        img.style.display = "none";
        img.style.opacity = "1";
        img.style.visibility = "";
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
        if (selectedPairDetail && selectedPairDetail.id !== selectedPairId) {
            return;   // the next pair is still loading: a fast second press must not approve it unseen
        }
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
            rvSetDetailStatus(selectedPairDetail);
        }

        // Update queue approved counter & quick batch submit button optimistically
        const shiftApprovedCount = pairsData.filter(p => p.verification_status === "APPROVED").length;
        const currentShiftDate = (window.activeShiftDateInfo && (window.activeShiftDateInfo.date || window.activeShiftDateInfo.suffix)) || "";
        renderQueueSubmitButton(shiftApprovedCount, currentShiftDate);

        // Immediate DOM update and auto-advance
        _updateQueueBadgeCountsFromLocal();
        renderQueueCards();
        if (nextPair && nextPair.id !== pairIdToApprove) {
            selectPair(nextPair.id, { advance: true });
        } else {
            const remaining = getFilteredQueuePairs();
            if (remaining.length > 0) {
                selectPair(remaining[0].id, { advance: true });
            } else {
                const approvedReady = pairsData.filter(p => p.verification_status === "APPROVED" && (p.order || p.order_number)).length;
                if (approvedReady > 0) {
                    showToast(`All pairs approved. ${approvedReady} ready to submit to ITMS.`, "info");
                }
            }
        }
        showToast(`Approved ${rvPlateText(plate)}.`, "success");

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
        currentText.innerHTML = `<strong>Order ${escapeHtml(selectedPairDetail.order.order_number)}</strong> ${rvPlateChip({ registration_number_detected: selectedPairDetail.order.registration_number, order: selectedPairDetail.order })} <span class="muted">VIN ${escapeHtml(selectedPairDetail.order.vin || '—')}, ${escapeHtml((selectedPairDetail.order.status || 'Active').toLowerCase())}</span>`;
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

/* Sibling plate warning (FRONTEND REQUEST 23.1): resolves true when the operator chooses "Link anyway". */
let siblingCollisionResolver = null;

function confirmSiblingCollision(data) {
    const modal = document.getElementById("modal-sibling-collision");
    if (!modal) return Promise.resolve(confirm(`${data.error || "A similar plate is in use."}\n\nLink it anyway?`));
    const target = data.target_plate || "this plate";
    setText("sibling-target-plate", target);
    setText("sibling-target-plate-2", target);
    setText("sibling-digits", data.numeric_digits || "");
    const list = document.getElementById("sibling-list");
    if (list) {
        const orders = Array.isArray(data.sibling_orders) && data.sibling_orders.length
            ? data.sibling_orders
            : (data.sibling_plates || []).map(p => ({ registration_number: p }));
        list.innerHTML = orders.map(o => `<li><span class="plate">${escapeHtml(o.registration_number || "")}</span>`
            + (o.order_number ? ` <span class="muted tnum">${escapeHtml(o.order_number)}${o.status ? ", " + escapeHtml(o.status) : ""}</span>` : "")
            + `</li>`).join("") || `<li class="muted">${escapeHtml(data.error || "Another active plate")}</li>`;
    }
    if (siblingCollisionResolver) siblingCollisionResolver(false);
    openModal("modal-sibling-collision");
    setTimeout(() => document.getElementById("btn-sibling-cancel")?.focus(), 50);
    return new Promise(resolve => { siblingCollisionResolver = resolve; });
}

function resolveSiblingCollision(ok) {
    closeModal("modal-sibling-collision");
    const r = siblingCollisionResolver;
    siblingCollisionResolver = null;
    if (r) r(!!ok);
}
window.confirmSiblingCollision = confirmSiblingCollision;
window.resolveSiblingCollision = resolveSiblingCollision;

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
            if (await confirmSiblingCollision(data)) {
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
                <div class="rvl-empty">
                    <strong class="bad">No orders to link</strong>
                    <span>There are no open ITMS orders right now. Sync orders on the ITMS orders screen, then try again.</span>
                </div>`;
            return;
        }

        const noteBanner = (isUnknown || isFallback) ? `
            <p class="rvl-note">${isFallback ? `No order matches "${escapeHtml(cleanQ)}". Pick the right open order below:` : "Pick the right open order below:"}</p>
        ` : '';

        container.innerHTML = `
            ${noteBanner}
            <div class="c-scroll">
            <table class="c-table rvl-table">
                <thead>
                    <tr><th>Order</th><th>Plate</th><th>VIN</th><th>Status</th><th>Station</th><th><span class="sr-only">Action</span></th></tr>
                </thead>
                <tbody>
                    ${orders.map(o => {
                        const statusLabel = o.is_archived ? "Installed (Archived)" : (o.status || "Active");
                        const statusBadgeCls = o.is_archived ? "badge badge-green" : "badge";
                        return `
                        <tr class="rvl-row" onclick="linkOrderToPair(${o.id})" title="Link order ${escapeHtml(o.order_number)}">
                            <td data-label="Order"><strong>${escapeHtml(o.order_number)}</strong></td>
                            <td data-label="Plate">${rvPlateChip({ registration_number_detected: o.registration_number, order: o })}</td>
                            <td data-label="VIN" class="tnum" title="${escapeHtml(o.vin || '')}">${escapeHtml(o.vin || '—')}</td>
                            <td data-label="Status"><span class="${statusBadgeCls}">${escapeHtml(statusLabel)}</span></td>
                            <td data-label="Station" title="${escapeHtml(o.warehouse_name || '')}">${escapeHtml(o.warehouse_name || '—')}</td>
                            <td data-label="Action" class="rvl-act">
                                <button type="button" class="c-btn sm" onclick="event.stopPropagation(); linkOrderToPair(${o.id})">Link</button>
                            </td>
                        </tr>`;
                    }).join("")}
                </tbody>
            </table>
            </div>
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
            if (await confirmSiblingCollision(data)) {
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
    const activeInfo = window.activeShiftDateInfo || {};
    const dateVal = window.currentShiftDate || activeInfo.date || activeInfo.suffix || (scope === "ALL" ? "ALL" : "");
    let url = `/api/pairs/export/csv/?scope=${encodeURIComponent(scope)}`;
    if (dateVal) {
        url += `&date=${encodeURIComponent(dateVal)}`;
    }
    window.location.href = url;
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
    if (purgeChk) purgeChk.checked = false;
    openModal("modal-delete-pair");
}

async function confirmDeletePair() {
    if (!selectedPairId) return;
    const pairIdToDelete = selectedPairId;
    const purgeFiles = Boolean(document.getElementById("delete-pair-purge-files")?.checked);
    const btn = document.getElementById("btn-confirm-delete-pair");
    const origText = btn ? btn.innerHTML : "Delete";
    if (btn) {
        btn.disabled = true;
        btn.innerHTML = `<span>Deleting…</span>`;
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
                const emptyMsg = document.getElementById("queue-studio-empty");
                const inspector = document.getElementById("queue-studio-content");
                closeQueueMobileInspector();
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

    const targetDesc = `${sideLower === "rear" ? "Rear" : "Front"} photo of ${rvPlateText(selectedPairDetail.registration_number_detected) || "pair " + selectedPairId}`;
    setText("replace-target-desc", targetDesc);
    setText("replace-image-modal-title", `Replace the ${sideLower === "rear" ? "rear" : "front"} photo`);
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
    const purgeOldChk = document.getElementById("replace-purge-old-chk");
    if (purgeOldChk) purgeOldChk.checked = false;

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
    const purgeOldChk = document.getElementById("replace-purge-old-chk");
    if (purgeOldChk) purgeOldChk.checked = false;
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
        uploadBtn.style.borderBottomColor = isUpload ? "currentColor" : "transparent";
        uploadBtn.style.fontWeight = isUpload ? "650" : "";
    }
    if (batchBtn) {
        batchBtn.classList.toggle("active", !isUpload);
        batchBtn.style.borderBottomColor = !isUpload ? "currentColor" : "transparent";
        batchBtn.style.fontWeight = !isUpload ? "650" : "";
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
                    <div class="candidate-tile rvc-tile ${isSelected ? 'selected' : ''}" onclick="selectBatchCandidate('${escapeHtml(c.id)}')" id="cand-tile-${escapeHtml(c.id)}">
                        <div class="rvc-img"><img src="${imgSrc}" alt="${escapeHtml((c.orientation || 'photo').toLowerCase())} photo" loading="lazy"></div>
                        <div class="rvc-body">
                            <div class="rvc-line"><strong>${c.orientation === 'REAR' ? 'Rear' : c.orientation === 'FRONT' ? 'Front' : 'Photo'}</strong><span class="rvc-muted">${escapeHtml(c.captured_at || '')}</span></div>
                            <div class="rvc-plate">${escapeHtml(c.detected_plate ? rvPlateText(c.detected_plate) : 'Plate not read')}</div>
                            <div class="rvc-muted">${c.is_assigned ? `In pair ${escapeHtml(String(c.current_pair_id || ''))}` : 'Not in a pair'}</div>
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
        el.style.borderColor = "";
        el.classList.remove("selected");
    });
    const selectedEl = document.getElementById(`cand-tile-${candidateId}`);
    if (selectedEl) {
        selectedEl.style.borderColor = "";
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
    const purgeOld = Boolean(document.getElementById("replace-purge-old-chk")?.checked);

    if (btn) {
        btn.disabled = true;
        btn.innerHTML = "Replacing…";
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
