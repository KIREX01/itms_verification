/**
 * CLOSE Copilot - tab 8: History
 * Every event of the working day: filter, search, pages, and the event dialog.
 */

var currentHistoryFilter = "ALL";
var currentHistoryDateScope = "TODAY";
var historySearchQuery = "";
var historyCurrentPage = 1;
var historyPageSize = 25;
var allHistoryEvents = [];
var filteredHistoryEvents = [];
var historyItemsMap = (typeof historyItemsMap !== "undefined") ? historyItemsMap : {};
var activeHistoryLog = (typeof activeHistoryLog !== "undefined") ? activeHistoryLog : null;

// Pickup any filter or date scope set before this script was loaded
if (typeof window !== "undefined") {
    if (window._pendingHistoryFilter) {
        currentHistoryFilter = window._pendingHistoryFilter;
        delete window._pendingHistoryFilter;
    }
    if (window._pendingHistoryDateScope) {
        currentHistoryDateScope = window._pendingHistoryDateScope;
        delete window._pendingHistoryDateScope;
    }
}

function setHistoryFilter(filter) {
    let normalized = (filter || "ALL").toUpperCase();
    if (normalized === "SUBMITTED") normalized = "SUBMISSIONS";
    if (normalized === "APPROVED") normalized = "APPROVALS";
    if (normalized === "OVERRIDE") normalized = "OVERRIDES";
    if (normalized === "FAILED") normalized = "ISSUES";
    currentHistoryFilter = normalized;

    document.querySelectorAll(".history-chip").forEach(c => {
        const chipFilter = (c.getAttribute("data-hfilter") || "").toUpperCase();
        const matches = (chipFilter === normalized) ||
            (normalized === "SUBMISSIONS" && chipFilter === "SUBMITTED") ||
            (normalized === "APPROVALS" && chipFilter === "APPROVED") ||
            (normalized === "OVERRIDES" && chipFilter === "OVERRIDE") ||
            (normalized === "ISSUES" && chipFilter === "FAILED");
        c.classList.toggle("active", matches);
        c.setAttribute("aria-selected", matches ? "true" : "false");
    });
    // In-memory filter or backend fetch if backend filtering is preferred
    historyCurrentPage = 1;
    applyHistoryFiltering();
    renderHistoryData();
}

function setHistoryDateScope(dateScope) {
    currentHistoryDateScope = dateScope;
    const btnToday = document.getElementById("btn-hscope-today");
    const btnAll = document.getElementById("btn-hscope-all");
    const btnTodayM = document.getElementById("btn-hscope-today-m");
    const btnAllM = document.getElementById("btn-hscope-all-m");

    if (btnToday) btnToday.classList.toggle("active", dateScope === "TODAY");
    if (btnAll) btnAll.classList.toggle("active", dateScope === "ALL");
    if (btnTodayM) btnTodayM.classList.toggle("active", dateScope === "TODAY");
    if (btnAllM) btnAllM.classList.toggle("active", dateScope === "ALL");

    historyCurrentPage = 1;
    void fetchHistoryEvents();
}

function cycleHistoryDateScope() {
    const nextScope = (currentHistoryDateScope === "TODAY") ? "ALL" : "TODAY";
    setHistoryDateScope(nextScope);
    if (typeof showToast === "function") {
        showToast(`History: ${nextScope === "TODAY" ? "this day" : "all days"}`, "info");
    }
}

function onHistorySearchInput(query) {
    historySearchQuery = (query || "").trim().toLowerCase();
    const clearBtn = document.getElementById("btn-clear-history-search");
    if (clearBtn) {
        clearBtn.style.display = historySearchQuery ? "inline-flex" : "none";
    }
    historyCurrentPage = 1;
    applyHistoryFiltering();
    renderHistoryData();
}

function clearHistorySearch() {
    const input = document.getElementById("history-search-input");
    if (input) input.value = "";
    onHistorySearchInput("");
}

function setHistoryPageSize(val) {
    historyPageSize = (val === "ALL") ? 999999 : (parseInt(val, 10) || 25);
    historyCurrentPage = 1;
    renderHistoryData();
}

function changeHistoryPage(delta) {
    const totalPages = Math.ceil(filteredHistoryEvents.length / historyPageSize) || 1;
    const targetPage = historyCurrentPage + delta;
    if (targetPage >= 1 && targetPage <= totalPages) {
        historyCurrentPage = targetPage;
        renderHistoryData();
        // Back to the top of the list
        const pane = document.getElementById("pane-history");
        if (pane) pane.scrollTop = 0;
    }
}

function applyHistoryFiltering() {
    filteredHistoryEvents = allHistoryEvents.filter(item => {
        const act = (item.action || "").toUpperCase();
        const res = (item.result || "").toUpperCase();
        const stat = (item.pair_status || "").toUpperCase();
        const plt = (item.plate || "").toUpperCase();
        const ord = (item.order_number || "").toUpperCase();

        // 1. Filter Chip Matching
        if (currentHistoryFilter === "SUBMISSIONS" || currentHistoryFilter === "SUBMITTED") {
            const isSub = act === "SUBMIT" || act === "SUBMIT_PAIR" || act === "ITMS_SUBMISSION" || stat === "SUBMITTED";
            if (!isSub) return false;
        } else if (currentHistoryFilter === "APPROVALS" || currentHistoryFilter === "APPROVED") {
            const isApp = act === "PAIR_APPROVAL" || act === "OPERATOR_APPROVE" || act === "APPROVE" || stat === "APPROVED";
            if (!isApp) return false;
        } else if (currentHistoryFilter === "OVERRIDES" || currentHistoryFilter === "OVERRIDE") {
            const isOvr = act === "MANUAL_OVERRIDE" || act === "OPERATOR_OVERRIDE" || act === "OPERATOR_SWAP" || 
                          act === "MANUAL_PLATE_ASSIGN" || act === "ORDER_PRIOR_CORRECT" || act === "IMAGE_REPLACED";
            if (!isOvr) return false;
        } else if (currentHistoryFilter === "ISSUES" || currentHistoryFilter === "FAILED") {
            const isIssue = res === "FAILURE" || res === "FAILED" || res === "ISSUES" ||
                            stat === "CONFLICT" || stat === "FAILED" || stat === "INCOMPLETE" || stat === "UNREGISTERED";
            if (!isIssue) return false;
        } else if (currentHistoryFilter === "STOCK" || currentHistoryFilter === "EMAIL") {
            const isStock = act.includes("STOCK") || act.includes("DELIVERY") || act.includes("LEDGER") || 
                            act.includes("EMAIL") || ord === "EMAIL_DISPATCH" || ord === "LEDGER_OVERRIDE" || plt.startsWith("SHIFT_");
            if (!isStock) return false;
        }

        // 2. Search Query Matching
        if (historySearchQuery) {
            const searchStr = `${item.plate || ""} ${item.order_number || ""} ${item.order_plate || ""} ${item.action || ""} ${item.operator || ""} ${item.operator_name || ""} ${item.message || ""} ${item.timestamp || ""}`.toLowerCase();
            if (!searchStr.includes(historySearchQuery)) return false;
        }

        return true;
    });
}

/** The plain-English kind of an event and whether it is a problem. */
function historyEventKind(item) {
    const act = (item.action || "").toUpperCase();
    const res = (item.result || "").toUpperCase();
    const stat = (item.pair_status || "").toUpperCase();
    const plt = (item.plate || "").toUpperCase();
    const ord = (item.order_number || "").toUpperCase();
    const isProblem = res === "FAILURE" || res === "FAILED" || res === "ISSUES" ||
        stat === "CONFLICT" || stat === "FAILED" || stat === "INCOMPLETE" || stat === "UNREGISTERED";
    let kind;
    if (act.includes("STOCK") || act.includes("DELIVERY") || act.includes("LEDGER") || act.includes("EMAIL") ||
        ord === "EMAIL_DISPATCH" || ord === "LEDGER_OVERRIDE" || plt.startsWith("SHIFT_")) kind = "Stock";
    else if (act === "SUBMIT" || act === "SUBMIT_PAIR" || act === "ITMS_SUBMISSION" || stat === "SUBMITTED") kind = "Submission";
    else if (act === "MANUAL_OVERRIDE" || act === "OPERATOR_OVERRIDE" || act === "OPERATOR_SWAP" ||
        act === "MANUAL_PLATE_ASSIGN" || act === "ORDER_PRIOR_CORRECT" || act === "IMAGE_REPLACED") kind = "Override";
    else if (act === "PAIR_APPROVAL" || act === "OPERATOR_APPROVE" || act === "APPROVE" || stat === "APPROVED") kind = "Approval";
    else if (act.includes("FLAG")) kind = "Flag";
    else if (act === "VERIFY_PAIR") kind = "Review";
    else if (isProblem) kind = "Problem";
    else {
        const words = act.replace(/_/g, " ").toLowerCase().trim();
        kind = words ? words.charAt(0).toUpperCase() + words.slice(1) : "Event";
    }
    return { kind, isProblem };
}

/** "2026-11-22 21:23:09" -> "21:23" (the list is one working day). */
function historyTime(ts) {
    const m = /(\d{1,2}:\d{2})(?::\d{2})?/.exec(ts || "");
    return m ? m[1] : (ts || "");
}

/** Turn the stored audit message into calmer text. */
function historyMessageText(msg) {
    return String(msg || "")
        .replace(/\s*\|\s*/g, ". ")
        .replace(/\b([A-Z]{2,}(?:_[A-Z]+)+)\b/g, s => s.replace(/_/g, " ").toLowerCase())
        .replace(/\b(?!(?:ITMS|PSV|PMO|GPS|BLE|MVR|VIN|OCR|CSV)\b)[A-Z]{3,}\b/g, s => s.toLowerCase())
        .replace(/[\u{1F300}-\u{1FAFF}\u{2600}-\u{27BF}]️?/gu, "")
        .trim();
}

function historyPlateHtml(plate) {
    const p = String(plate || "").trim();
    if (!p || p === "N/A" || /^SHIFT_/i.test(p) || !/\d/.test(p)) return "";
    return `<span class="plate">${escapeHtml(p)}</span>`;
}

function renderHistoryData() {
    const totalItems = filteredHistoryEvents.length;
    const totalPages = Math.max(1, Math.ceil(totalItems / historyPageSize));
    if (historyCurrentPage > totalPages) historyCurrentPage = totalPages;

    const startIdx = (historyCurrentPage - 1) * historyPageSize;
    const endIdx = (historyPageSize >= 999999) ? totalItems : Math.min(startIdx + historyPageSize, totalItems);
    const pageItems = filteredHistoryEvents.slice(startIdx, endIdx);

    const elSummary = document.getElementById("history-pagination-summary");
    if (elSummary) {
        elSummary.textContent = totalItems === 0 ? "No events" : `${startIdx + 1} to ${endIdx} of ${totalItems}`;
    }
    const elTotal = document.getElementById("history-total-count-badge");
    if (elTotal) {
        const all = allHistoryEvents.length;
        elTotal.textContent = totalItems === all
            ? `${all} event${all === 1 ? "" : "s"} on this day.`
            : `${totalItems} of ${all} events on this day match.`;
    }
    const elPage = document.getElementById("history-page-indicator");
    if (elPage) elPage.textContent = `Page ${historyCurrentPage} of ${totalPages}`;

    const btnPrev = document.getElementById("btn-hist-prev");
    const btnNext = document.getElementById("btn-hist-next");
    if (btnPrev) btnPrev.disabled = (historyCurrentPage <= 1);
    if (btnNext) btnNext.disabled = (historyCurrentPage >= totalPages || totalItems === 0);

    const list = document.getElementById("history-event-list");
    if (!list) return;
    if (pageItems.length === 0) {
        const hint = historySearchQuery
            ? `Nothing on this day matches "${escapeHtml(historySearchQuery)}".`
            : (currentHistoryFilter === "ALL" ? "Nothing has happened on this day yet." : "Nothing of this kind on this day.");
        list.innerHTML = `<li class="hi-empty muted">${hint}</li>`;
        return;
    }
    list.innerHTML = pageItems.map(l => {
        const { kind, isProblem } = historyEventKind(l);
        const id = escapeHtml(String(l.id));
        const order = l.order_number && !["N/A", "Unlinked", ""].includes(l.order_number) && !/^(EMAIL_DISPATCH|LEDGER_OVERRIDE)$/.test(l.order_number)
            ? `<span class="muted">Order ${escapeHtml(l.order_number)}</span>` : "";
        const who = l.operator_name || (l.operator ? String(l.operator).split(" (")[0] : "") || "System";
        return `
            <li class="hi-row${isProblem ? " is-bad" : ""}">
                <span class="hi-time tnum" title="${escapeHtml(l.timestamp || "")}">${escapeHtml(historyTime(l.timestamp))}</span>
                <span class="hi-kind">${escapeHtml(kind)}</span>
                <span class="hi-text">${historyPlateHtml(l.plate)}${order}<span class="hi-msg">${escapeHtml(historyMessageText(l.message))}</span></span>
                <span class="hi-who">${escapeHtml(who)}</span>
                <button type="button" class="c-btn ghost sm hi-open" onclick="openHistoryModal('${id}')" aria-label="Open event ${id}">Open</button>
            </li>`;
    }).join("");
}

async function fetchHistoryEvents() {
    const list = document.getElementById("history-event-list");
    if (list && !allHistoryEvents.length) {
        list.innerHTML = `<li class="hi-empty muted">Loading…</li>`;
    }

    try {
        const activeDateScope = "TODAY";  // the working day (v1.3.2)
        const res = await fetch(`/api/history/?filter=ALL&date_scope=${encodeURIComponent(activeDateScope)}`);
        const data = await res.json();
        if (data.success && data.items) {
            historyItemsMap = {};
            allHistoryEvents = data.items;
            allHistoryEvents.forEach(item => {
                historyItemsMap[item.id] = item;
            });

            applyHistoryFiltering();
            renderHistoryData();
        } else {
            console.warn("Failed to load history items:", data);
        }
    } catch (err) {
        console.warn("History fetch error:", err);
        if (list) {
            list.innerHTML = `<li class="hi-empty bad">Could not load the history. Check the connection, then refresh.</li>`;
        }
    }
}

function openHistoryModal(logId) {
    const log = historyItemsMap[logId];
    if (!log) return;
    activeHistoryLog = log;

    setText("hist-modal-title", `Event ${log.id}`);
    setText("hist-modal-time", log.timestamp || "--");
    setText("hist-modal-operator", log.operator_name || (log.operator ? log.operator.split(" (")[0] : "Operator"));
    setText("hist-modal-email", log.operator_email || "");

    const resultBadge = document.getElementById("hist-modal-result");
    if (resultBadge) {
        resultBadge.className = log.result === "SUCCESS" ? "badge badge-green" : ((log.result === "REVIEW" || log.result === "ISSUES") ? "badge badge-yellow" : "badge badge-red");
        resultBadge.innerText = log.result;
    }

    setText("hist-modal-action", log.action || "--");
    setText("hist-modal-plate", log.plate || "--");
    setText("hist-modal-order", log.order_number && log.order_number !== "N/A" ? `#${log.order_number} (${log.order_plate || ""})` : "Unlinked");
    setText("hist-modal-pair", log.pair_id ? `Pair #${log.pair_id} (${log.pair_status || ""})` : "None");
    setText("hist-modal-token", log.simulated_token || "None");
    setText("hist-modal-message", log.message || "--");

    // Evidence photos preview
    const photosContainer = document.getElementById("hist-modal-photos-container");
    const imgF = document.getElementById("hist-img-front");
    const imgR = document.getElementById("hist-img-rear");
    const boxF = document.getElementById("hist-box-front") || (imgF ? imgF.parentElement : null);
    const boxR = document.getElementById("hist-box-rear") || (imgR ? imgR.parentElement : null);

    const fUrl = log.front_url || "";
    const fThumb = log.front_thumb_url || fUrl;
    const rUrl = log.rear_url || "";
    const rThumb = log.rear_thumb_url || rUrl;

    const hasFront = Boolean(fThumb || fUrl);
    const hasRear = Boolean(rThumb || rUrl);

    if (photosContainer && (hasFront || hasRear)) {
        photosContainer.style.display = "flex";
        if (imgF && boxF) {
            if (hasFront) {
                boxF.style.display = "block";
                imgF.src = fThumb;
                imgF.dataset.fullUrl = fUrl || fThumb;
            } else {
                boxF.style.display = "none";
            }
        }
        if (imgR && boxR) {
            if (hasRear) {
                boxR.style.display = "block";
                imgR.src = rThumb;
                imgR.dataset.fullUrl = rUrl || rThumb;
            } else {
                boxR.style.display = "none";
            }
        }
    } else if (photosContainer) {
        photosContainer.style.display = "none";
    }

    // Jump to review queue button
    const jumpBtn = document.getElementById("btn-hist-jump-queue");
    if (jumpBtn) {
        jumpBtn.style.display = log.pair_id ? "inline-flex" : "none";
    }

    openModal("modal-history-detail");
}

function jumpFromHistoryToQueue() {
    if (!activeHistoryLog || !activeHistoryLog.pair_id) return;
    const pairId = activeHistoryLog.pair_id;
    closeModal("modal-history-detail");
    if (typeof jumpToPairInQueue === "function") {
        jumpToPairInQueue(pairId);
    }
}

function updateHistoryActiveShiftDisplay(activeShift) {
    if (!activeShift) return;
    const badge = document.getElementById("history-active-shift-badge");
    if (badge) {
        badge.textContent = activeShift.formatted_date ? `${activeShift.formatted_date} (${activeShift.suffix})` : (activeShift.display || activeShift.suffix || "Live Shift");
    }
    const csvBtn = document.getElementById("btn-hist-csv");
    if (csvBtn) {
        const sfx = activeShift.suffix || "";
        csvBtn.href = sfx ? `/api/export/report/?date=${encodeURIComponent(sfx)}` : "/api/export/report/";
    }
}

// React to global shift date synchronization events
window.addEventListener("shiftDateChanged", (e) => {
    const detail = e.detail;
    if (detail) {
        updateHistoryActiveShiftDisplay(detail);
        if (currentHistoryDateScope === "TODAY") {
            void fetchHistoryEvents();
        }
    }
});

// Auto-initialize when document loads or when pane is revealed
document.addEventListener("DOMContentLoaded", () => {
    if (window.activeShiftDateInfo) {
        updateHistoryActiveShiftDisplay(window.activeShiftDateInfo);
    }
    // Attach reliable delegated event listeners to history filter chips
    const chipContainer = document.querySelector(".history-filter-chips");
    if (chipContainer) {
        chipContainer.addEventListener("click", (e) => {
            const btn = e.target.closest(".history-chip");
            if (btn) {
                const targetFilter = btn.getAttribute("data-hfilter");
                if (targetFilter) {
                    setHistoryFilter(targetFilter);
                }
            }
        });
    }
    void fetchHistoryEvents();
});

// Explicit global window bindings for inline HTML event handlers
window.setHistoryFilter = setHistoryFilter;
window.setHistoryDateScope = setHistoryDateScope;
window.cycleHistoryDateScope = cycleHistoryDateScope;
window.onHistorySearchInput = onHistorySearchInput;
window.clearHistorySearch = clearHistorySearch;
window.setHistoryPageSize = setHistoryPageSize;
window.changeHistoryPage = changeHistoryPage;
window.applyHistoryFiltering = applyHistoryFiltering;
window.renderHistoryData = renderHistoryData;
window.fetchHistoryEvents = fetchHistoryEvents;
window.openHistoryModal = openHistoryModal;
window.jumpFromHistoryToQueue = jumpFromHistoryToQueue;
window.updateHistoryActiveShiftDisplay = updateHistoryActiveShiftDisplay;