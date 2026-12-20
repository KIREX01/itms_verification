/**
 * CLOSE Copilot - tab 6: Reports
 * Fetches real-time system-wide statistics, date-driven order & plate lifecycle breakdowns,
 * warehouse inventory allocations, and shift productivity metrics.
 */

let reportCurrentScope = "TODAY";  // always one working day (v1.3.2)
let reportCurrentDate = "";
let isFetchingReportTotals = false;
let cachedUnallocatedItems = [];
let cachedSkippedItems = [];

function escapeHtml(str) {
    if (!str) return "";
    return String(str)
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;")
        .replace(/'/g, "&#039;");
}

async function fetchReportTotals() {
    // Refresh (R) and opening the tab also refresh the month when it is on screen.
    if (typeof reportMonthVisible === "function" && reportMonthVisible()) void loadReportMonth(true);
    if (isFetchingReportTotals) return;
    isFetchingReportTotals = true;

    try {
        const day = (typeof workingDaySuffix === "function" && workingDaySuffix()) || reportCurrentDate;
        let url = `/api/reports/totals/?scope=TODAY`;
        if (day) {
            url += `&date=${encodeURIComponent(day)}`;
        }

        const resp = await fetch(url);
        const data = await resp.json();

        if (!data.success) {
            console.error("Failed to fetch report totals:", data.error);
            return;
        }

        renderReportTotals(data.totals);
    } catch (err) {
        console.error("Error fetching report totals:", err);
    } finally {
        isFetchingReportTotals = false;
    }
}

function onReportDateChanged(val) {
    reportCurrentDate = val;
    if (val && val !== "ALL" && typeof setGlobalShiftDate === "function") {
        void setGlobalShiftDate(val);
    } else {
        void fetchReportTotals();
    }
}

function updateReportActiveShiftDisplay(activeShift) {
    if (!activeShift) return;
    const label = activeShift.formatted_date ? `${activeShift.formatted_date} (${activeShift.suffix})` : (activeShift.display || activeShift.suffix || "");
    const badge = document.getElementById("report-active-shift-badge");
    if (badge) badge.textContent = label;
    const focusBadge = document.getElementById("report-selected-date-badge");
    if (focusBadge) focusBadge.textContent = label;
}

// React immediately to global shift date changes
window.addEventListener('shiftDateChanged', (e) => {
    const detail = e.detail;
    if (detail) {
        updateReportActiveShiftDisplay(detail);
        if (detail.suffix && detail.suffix !== reportCurrentDate) {
            reportCurrentDate = detail.suffix;
            void fetchReportTotals();
        }
    }
});

/** A plate number as a plate chip. */
function reportPlateChip(item) {
    const txt = item.display_plate || item.plate || "";
    return txt ? `<span class="plate">${escapeHtml(txt)}</span>` : `<span class="muted">No plate</span>`;
}

function reportSetText(id, value) {
    const el = document.getElementById(id);
    if (el) el.textContent = value;
}

function reportKvRows(entries, emptyText) {
    if (!entries.length) return `<tr><td class="muted" colspan="2">${escapeHtml(emptyText)}</td></tr>`;
    return entries.map(([name, n]) => `<tr><th scope="row">${escapeHtml(name)}</th><td class="tnum">${escapeHtml(String(n))}</td></tr>`).join("");
}

function renderReportTotals(t) {
    if (!t) return;

    const stampEl = document.getElementById("report-generated-timestamp");
    if (stampEl) {
        const m = /(\d{1,2}:\d{2})/.exec(t.generated_at || "");
        stampEl.textContent = m ? `updated ${m[1]}` : "updated just now";
        stampEl.title = t.generated_at ? `Updated ${t.generated_at}` : "";
    }

    // Where every plate of the day is (PO suffix date check)
    renderDateDrivenSection(t.date_driven || {});
    void fetchUnallocatedByReason();

    const p = t.photos || {};
    const b = t.batches || {};
    const pr = t.pairs || {};
    const o = t.orders || {};
    const k = t.kits || {};

    reportSetText("report-val-photos-total", p.total ?? 0);
    reportSetText("report-val-photos-breakdown", `Front ${p.front ?? 0}, rear ${p.rear ?? 0}, this day ${p.today ?? 0}`);
    reportSetText("report-val-batches-total", b.total ?? 0);
    reportSetText("report-val-batches-today", `This day ${b.today ?? 0}, about ${b.avg_photos_per_batch ?? 0} photos each`);
    reportSetText("report-val-pairs-total", pr.total ?? 0);
    reportSetText("report-val-pairs-approved", `Approved ${pr.approved ?? 0}, submitted ${pr.submitted ?? 0}`);
    reportSetText("report-val-orders-total", o.total ?? 0);
    reportSetText("report-val-orders-active", `Active ${o.active ?? 0}, archive ${o.archive ?? 0}`);
    reportSetText("report-val-kits-total", k.total ?? 0);
    reportSetText("report-val-kits-unallocated", `Unallocated ${k.new_unallocated ?? 0} (${k.unallocated_pct || "0%"})`);

    // Installation kits
    reportSetText("report-kits-new-count", k.new_unallocated ?? 0);
    reportSetText("report-kits-new-pct", `(${k.unallocated_pct || "0%"})`);
    reportSetText("report-kits-alloc-count", k.allocated ?? 0);
    reportSetText("report-kits-inst-count", k.installed ?? 0);

    const tbodyWh = document.getElementById("report-warehouses-tbody");
    if (tbodyWh) {
        const warehouses = k.warehouses || [];
        if (warehouses.length === 0) {
            tbodyWh.innerHTML = `<tr><td colspan="5" class="muted">No installation kits in stock yet.</td></tr>`;
        } else {
            tbodyWh.innerHTML = warehouses.map(w => `
                <tr>
                    <th scope="row">${escapeHtml(w.warehouse || "Not set")}</th>
                    <td class="tnum" data-label="Kits">${w.total || 0}</td>
                    <td class="tnum" data-label="Unallocated">${w.new || 0}</td>
                    <td class="tnum" data-label="On an order">${w.allocated || 0}</td>
                    <td class="tnum" data-label="Installed">${w.installed || 0}</td>
                </tr>`).join("");
        }
    }

    // Review queue
    reportSetText("report-queue-approved", pr.approved ?? 0);
    reportSetText("report-queue-submitted", pr.submitted ?? 0);
    reportSetText("report-queue-pending", pr.pending_review ?? 0);
    reportSetText("report-queue-incomplete", pr.incomplete ?? 0);
    reportSetText("report-queue-conflicts", pr.conflict ?? 0);
    reportSetText("report-queue-failed", pr.failed ?? 0);
    reportSetText("report-queue-manual", pr.manual_overrides ?? 0);
    reportSetText("report-queue-success-rate", `${pr.submission_success_rate || "100%"} sent without error`);
    // Problem rows turn red only when they hold something.
    ["report-queue-incomplete", "report-queue-conflicts", "report-queue-failed"].forEach(id => {
        const el = document.getElementById(id);
        if (el && el.parentElement) el.parentElement.classList.toggle("is-bad", Number(el.textContent) > 0);
    });

    // This day
    reportSetText("report-shift-photos", p.today ?? 0);
    reportSetText("report-shift-pairs", pr.today ?? 0);
    reportSetText("report-shift-approved", pr.today_approved ?? 0);
    reportSetText("report-shift-submitted", pr.today_submitted ?? 0);
    const hw = t.hardware || {};
    reportSetText("report-hw-plates", `${hw.front_plates ?? 0} front, ${hw.rear_plates ?? 0} rear`);
    reportSetText("report-hw-trackers", `${hw.gps_trackers ?? 0} GPS, ${hw.ble_trackers ?? 0} beacons`);
}

function renderDateDrivenSection(dd) {
    if (!dd) return;


    // PO suffix date verification
    const suf = dd.selected_date_suffix || "ALL";
    const fmt = dd.selected_date_formatted || "All dates";
    reportSetText("report-selected-date-badge", `${fmt} (${suf})`);
    reportSetText("report-active-shift-badge", `${fmt} (${suf})`);
    const nOrders = dd.total_orders_for_date ?? 0;
    const ordersWord = `${nOrders} order${nOrders === 1 ? "" : "s"}`;
    const shortDay = reportShortDate(fmt);
    const poCheck = document.getElementById("report-po-check");
    if (poCheck) {
        poCheck.textContent = dd.is_all_dates ? `${ordersWord}, all dates` : `${ordersWord} on ${shortDay}`;
        poCheck.title = dd.is_all_dates
            ? `All work dates: ${ordersWord} in total.`
            : `Order dates checked against the PO suffix ${suf}: ${ordersWord} for ${fmt}.`;
    }
    // The PO suffix check shows only when it finds a mismatch.
    const mismatchEl = document.getElementById("report-po-mismatch");
    if (mismatchEl) {
        const expected = reportSuffixFromDate(fmt);
        const workSuf = (dd.stock_reconciliation || {}).work_date_suffix || "";
        let msg = "";
        if (!dd.is_all_dates && expected && suf !== expected) {
            msg = `The PO suffix ${suf} does not match ${fmt}: check the order dates.`;
        } else if (!dd.is_all_dates && workSuf && workSuf !== suf) {
            msg = `The PO suffix ${suf} does not match the working day (${workSuf}): check the order dates.`;
        }
        mismatchEl.textContent = msg;
        mismatchEl.hidden = !msg;
    }
    reportSetText("rp-day-scope", dd.is_all_dates ? "All dates" : `${shortDay} only`);

    // Installed, on the archive
    const inst = dd.installed_archive || {};
    reportSetText("report-cat1-count", inst.count ?? 0);
    reportSetText("report-cat1-pct", inst.percentage || "0%");
    const officersEl = document.getElementById("report-cat1-officers");
    if (officersEl) {
        const officers = Object.entries(inst.officers || {}).sort((a, b) => b[1] - a[1]);
        officersEl.innerHTML = reportKvRows(officers, "No installations recorded yet.");
    }

    // Not installed yet, by stage
    const pend = dd.pending_orders || {};
    reportSetText("report-cat2-count", pend.count ?? 0);
    reportSetText("report-cat2-pct", pend.percentage || "0%");
    const stageEntries = Object.entries(pend.stages || {});
    reportSetText("report-cat2-stages", stageEntries.map(([k, v]) => `${k} (${v})`).join(", "));
    const stagesEl = document.getElementById("report-cat2-stages-pills");
    if (stagesEl) stagesEl.innerHTML = reportKvRows(stageEntries, "Nothing waiting to be installed.");

    // On the line, not on an order (found by elimination)
    const unalloc = dd.unallocated_plates || {};
    reportSetText("report-cat3-count", unalloc.total_count ?? 0);
    const recon = dd.stock_reconciliation || {};
    const disp = (recon.floor_operations || {}).dispatched_count ?? 0;
    reportSetText("report-cat3-breakdown", disp > 0
        ? `${disp} taken to the line, less ${inst.count ?? 0} installed and ${pend.count ?? 0} not installed yet`
        : "Found by elimination");

    // Plates on an order that never left the safe room
    const spiked = dd.spiked_undispatched || {};
    const spikedCount = spiked.total_count !== undefined ? spiked.total_count : (spiked.items || []).length;
    const cat3Badge = document.getElementById("report-cat3-badge");
    if (cat3Badge) {
        if (spikedCount > 0) {
            cat3Badge.innerHTML = `<button type="button" class="rp-linkbtn" title="Download the scanned and skipped spreadsheet">${spikedCount} on an order but never taken out of the safe room</button>`;
            cat3Badge.querySelector("button").onclick = () => downloadReportCsv("scanned_vs_skipped");
        } else {
            cat3Badge.textContent = "";
        }
    }

    // Scanned and skipped
    const sc = dd.scanned_vs_skipped || {};
    reportSetText("report-skipped-count", sc.total_skipped ?? 0);
    reportSetText("report-scanned-vs-skipped-ratio", `${sc.total_scanned ?? 0} scanned`);
    reportSetText("report-scanned-vs-skipped-desc",
        `${sc.total_scanned ?? 0} scanned: ${sc.camera_scanned ?? 0} by camera, ${sc.dispatch_scanned ?? 0} out of the safe room.`);
    reportSetText("report-skipped-breakdown",
        `Missing from safe room: ${sc.skipped_dispatch_count ?? 0}. Missing photos: ${sc.skipped_camera_count ?? 0}.`);
    const skippedN = sc.total_skipped ?? 0;
    reportSetText("report-skipped-table-count", skippedN > 0 ? `${skippedN} skipped` : "");

    // Problems show in red only when there is something to act on.
    const unallocN = Number(unalloc.total_count ?? 0);
    [["report-cat3-count", unallocN], ["report-skipped-count", Number(skippedN)]].forEach(([id, n]) => {
        const cat = document.getElementById(id)?.closest(".rp-cat");
        if (cat) cat.classList.toggle("is-bad", n > 0);
    });
    document.getElementById("rp-un-h")?.classList.toggle("bad", unallocN > 0);

    cachedUnallocatedItems = unalloc.items || [];
    // The Unallocated table always shows, with a plain row when there is nothing (owner's request).
    reportMarkEmpty("rp-unallocated-panel", false, "report-unallocated-search");
    renderUnallocatedTable(cachedUnallocatedItems);

    cachedSkippedItems = sc.items || [];
    reportMarkEmpty("rp-skipped-panel", cachedSkippedItems.length === 0 && Number(skippedN) === 0, "report-skipped-search");
    renderSkippedTable(cachedSkippedItems);
}

/** "08.12.2026" -> "8 Dec". */
function reportShortDate(fmt) {
    const m = /^(\d{1,2})\.(\d{1,2})\.(\d{4})$/.exec(fmt || "");
    if (!m) return fmt || "";
    const months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
    return `${Number(m[1])} ${months[Number(m[2]) - 1] || m[2]}`;
}

/** "08.12.2026" -> "081226" (the PO suffix the day's orders should carry). */
function reportSuffixFromDate(fmt) {
    const m = /^(\d{2})\.(\d{2})\.\d{2}(\d{2})$/.exec(fmt || "");
    return m ? `${m[1]}${m[2]}${m[3]}` : "";
}

/** An empty problem list collapses to one line: no filter, no table, no actions. */
function reportMarkEmpty(panelId, isEmpty, searchId) {
    const panel = document.getElementById(panelId);
    if (!panel) return;
    panel.classList.toggle("is-empty", isEmpty);
    if (isEmpty) {
        const search = document.getElementById(searchId);
        if (search) search.value = "";
    }
}

/** This day / Totals / Month views (remembered on this device). */
const REPORT_VIEW_KEY = "close_reports_view";
const REPORT_VIEWS = [["day", "rp-tab-day", "rp-view-day"], ["totals", "rp-tab-totals", "rp-view-totals"], ["month", "rp-tab-month", "rp-view-month"]];

function setReportView(view, opts) {
    const v = (view === "totals" || view === "month") ? view : "day";
    try { localStorage.setItem(REPORT_VIEW_KEY, v); } catch (_) { /* private mode */ }
    REPORT_VIEWS.forEach(([name, tabId, paneId]) => {
        const on = name === v;
        const tab = document.getElementById(tabId);
        const pane = document.getElementById(paneId);
        if (tab) { tab.setAttribute("aria-selected", on ? "true" : "false"); tab.classList.toggle("active", on); }
        if (pane) pane.hidden = !on;
    });
    // The month is only asked for when someone looks at it (the page load stays light).
    if (v === "month" && !(opts && opts.silent)) void loadReportMonth(false);
}

function initReportView() {
    let v = "day";
    try { v = localStorage.getItem(REPORT_VIEW_KEY) || "day"; } catch (_) { /* private mode */ }
    setReportView(v, { silent: true });
}

/* ===================== Month view ===================== */

const REPORT_MONTH_NAMES = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];
const REPORT_WEEKDAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
let reportMonth = "";            // "YYYY-MM" shown in the Month view
let reportMonthPinned = false;   // true once the person picks a month; until then it follows the working day
let reportMonthLoaded = "";      // month whose data is on screen
let reportMonthAvailable = [];   // months with records (newest first), from the server
let reportMonthReq = 0;

function reportMonthLabel(key) {
    const m = /^(\d{4})-(\d{2})$/.exec(key || "");
    return m ? `${REPORT_MONTH_NAMES[Number(m[2]) - 1] || m[2]} ${m[1]}` : (key || "");
}

/** The working day's month, or this month when the day is not known yet. */
function reportDefaultMonth() {
    const iso = (typeof workingDayIso === "function") ? workingDayIso() : "";
    if (/^\d{4}-\d{2}/.test(iso)) return iso.slice(0, 7);
    const d = new Date();
    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`;
}

function reportMonthVisible() {
    const pane = document.getElementById("rp-view-month");
    return !!(pane && !pane.hidden && pane.offsetParent !== null);
}

function reportNum(v) {
    const n = Number(v);
    return Number.isFinite(n) ? n.toLocaleString("en-GB") : "0";
}

/** Fill the month picker: months with records plus the one shown. */
function renderReportMonthOptions() {
    const sel = document.getElementById("rp-month-select");
    if (!sel) return;
    const months = new Set(reportMonthAvailable.filter(k => /^\d{4}-\d{2}$/.test(k)));
    if (reportMonth) months.add(reportMonth);
    const list = Array.from(months).sort().reverse();
    sel.innerHTML = list.map(k => `<option value="${escapeHtml(k)}">${escapeHtml(reportMonthLabel(k))}</option>`).join("");
    sel.value = reportMonth;
}

/** Point the export links at the month on screen (they still work without scripts). */
function renderReportMonthExportLinks() {
    const q = `month=${encodeURIComponent(reportMonth)}`;
    document.querySelectorAll("#rp-month-export a").forEach(a => {
        const section = a.getAttribute("data-section") || "all";
        a.setAttribute("href", `/api/reports/monthly/export/?${q}&section=${encodeURIComponent(section)}`);
    });
}

function setReportMonthMessage(text, opts) {
    const box = document.getElementById("rp-month-msg");
    const msg = document.getElementById("rp-month-msg-text");
    const retry = document.getElementById("rp-month-retry");
    const body = document.getElementById("rp-month-body");
    if (box) { box.hidden = !text; box.classList.toggle("is-bad", !!(opts && opts.bad)); }
    if (msg) msg.textContent = text || "";
    if (retry) retry.hidden = !(opts && opts.retry);
    if (body && text) body.hidden = true;
}

function setReportMonthExportReady(ready) {
    const wrap = document.getElementById("rp-month-export");
    if (wrap) wrap.classList.toggle("is-off", !ready);
}

async function loadReportMonth(force) {
    if (!reportMonth) reportMonth = reportDefaultMonth();
    renderReportMonthOptions();
    renderReportMonthExportLinks();
    if (!force && reportMonthLoaded === reportMonth) return;

    const month = reportMonth;
    const req = ++reportMonthReq;
    if (reportMonthLoaded !== month) {
        setReportMonthMessage(`Loading ${reportMonthLabel(month)}…`);
        setReportMonthExportReady(false);
    }
    try {
        const resp = await fetch(`/api/reports/monthly/?month=${encodeURIComponent(month)}`, {
            headers: { Accept: "application/json" }, credentials: "same-origin",
        });
        if (req !== reportMonthReq) return;
        if (resp.status === 401 || resp.status === 403) {
            reportMonthLoaded = "";
            setReportMonthMessage("Monthly reports are not open to your role.", { bad: true });
            return;
        }
        let data = null;
        try { data = await resp.json(); } catch (_) { data = null; }
        if (req !== reportMonthReq) return;
        if (!resp.ok || !data || !data.success) throw new Error("load failed");
        reportMonthLoaded = month;
        renderReportMonth(data);
    } catch (err) {
        if (req !== reportMonthReq) return;
        console.warn("Monthly report failed to load:", err);
        reportMonthLoaded = "";
        setReportMonthMessage(`Could not load ${reportMonthLabel(month)}. Check the connection and try again.`, { bad: true, retry: true });
    }
}

function reportMonthIsEmpty(d) {
    const o = d.orders || {}, p = d.pairs || {}, s = d.stock || {}, i = d.ingestion || {};
    const moved = ["opening", "received", "transfer_in", "transfer_out", "dispatched", "returned", "closing"]
        .some(k => Number((s[k] || {}).total) > 0);
    return !(d.daily_rows || []).length && !Number(o.total) && !Number(p.total) && !Number(i.photos_total) && !moved;
}

/** Draw a monthly summary (the /api/reports/monthly/ payload). */
function renderReportMonth(d) {
    if (!d) return;
    if (Array.isArray(d.available_months)) reportMonthAvailable = d.available_months.slice();
    if (d.month && /^\d{4}-\d{2}$/.test(d.month)) reportMonth = d.month;
    renderReportMonthOptions();
    renderReportMonthExportLinks();

    const label = d.month_label || reportMonthLabel(reportMonth);
    if (reportMonthIsEmpty(d)) {
        setReportMonthMessage(`Nothing was recorded in ${label}.`);
        setReportMonthExportReady(false);
        return;
    }
    setReportMonthMessage("");
    setReportMonthExportReady(true);
    const body = document.getElementById("rp-month-body");
    if (body) body.hidden = false;

    const o = d.orders || {}, p = d.pairs || {}, s = d.stock || {};
    const part = k => s[k] || {};
    const days = Number(d.active_days_count) || (d.daily_rows || []).length;
    const daysText = `${days} working day${days === 1 ? "" : "s"}`;

    reportSetText("rp-m-h", label);
    const bond = d.bond_code && d.bond_code !== "ALL" ? `Bond ${d.bond_code}` : "All bonds";
    reportSetText("rp-month-scope", bond);
    reportSetText("rp-month-days", daysText);

    reportSetText("rp-m-orders", reportNum(o.total));
    reportSetText("rp-m-orders-sub", `Over ${daysText}`);
    reportSetText("rp-m-installed", reportNum(o.installed));
    const rate = Number(o.install_rate_pct);
    reportSetText("rp-m-installed-sub", `${Number.isFinite(rate) ? Math.round(rate * 10) / 10 : 0}% of the orders`);
    reportSetText("rp-m-pending", reportNum(o.pending));
    reportSetText("rp-m-submitted", reportNum(p.submitted));
    const issues = Number(p.issues) || 0;
    reportSetText("rp-m-submitted-sub", `Of ${reportNum(p.total)} pairs${issues ? `, ${reportNum(issues)} with problems` : ""}`);

    const rec = part("received");
    reportSetText("rp-m-received", reportNum(rec.total));
    const deliveries = Number(rec.deliveries_count) || 0;
    reportSetText("rp-m-received-sub", `PSV ${reportNum(rec.psv)}, PMO ${reportNum(rec.pmo)}${deliveries ? `, ${deliveries} deliver${deliveries === 1 ? "y" : "ies"}` : ""}`);
    reportSetText("rp-m-transfers", `${reportNum(part("transfer_in").total)} / ${reportNum(part("transfer_out").total)}`);
    reportSetText("rp-m-dispatched", `${reportNum(part("dispatched").total)} / ${reportNum(part("returned").total)}`);
    const close = part("closing");
    reportSetText("rp-m-stock", `${reportNum(part("opening").total)} → ${reportNum(close.total)}`);
    reportSetText("rp-m-stock-sub", `At close: PSV ${reportNum(close.psv)}, PMO ${reportNum(close.pmo)}`);

    renderReportMonthDays(d.daily_rows || []);
}

function reportDayLabel(iso) {
    const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(iso || "");
    if (!m) return iso || "";
    const dt = new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]), 12);
    return `${REPORT_WEEKDAYS[dt.getDay()]} ${Number(m[3])} ${REPORT_MONTH_NAMES[Number(m[2]) - 1].slice(0, 3)}`;
}

/** Day by day: a table on tablets and computers, one small card per day on phones. */
function renderReportMonthDays(rows) {
    const tbody = document.getElementById("rp-month-tbody");
    const cards = document.getElementById("rp-month-cards");
    const wrap = document.getElementById("rp-month-table-wrap");
    const none = document.getElementById("rp-month-nodays");
    const sorted = rows.slice().sort((a, b) => String(a.date || "").localeCompare(String(b.date || "")));
    if (none) none.hidden = sorted.length > 0;
    if (wrap) wrap.hidden = sorted.length === 0;
    const n = v => `<td class="tnum">${reportNum(v)}</td>`;
    const counted = v => (v === "" || v === null || v === undefined) ? `<td class="muted">-</td>` : n(v);
    const variance = v => {
        const x = Number(v) || 0;
        return `<td class="tnum${x ? " bad" : " muted"}">${x > 0 ? "+" : ""}${reportNum(x)}</td>`;
    };
    if (tbody) {
        tbody.innerHTML = sorted.map(r => `
            <tr>
                <th scope="row" title="${escapeHtml(r.suffix || "")}">${escapeHtml(reportDayLabel(r.date))}</th>
                <td class="tnum rp-mt-sep">${reportNum(r.orders_total)}</td>${n(r.orders_installed)}${n(r.orders_pending)}
                <td class="tnum rp-mt-sep">${reportNum(r.pairs_total)}</td>${n(r.pairs_submitted)}<td class="tnum${Number(r.pairs_issues) ? " bad" : ""}">${reportNum(r.pairs_issues)}</td>
                <td class="tnum rp-mt-sep">${reportNum(r.photos_ingested)}</td>
                <td class="tnum rp-mt-sep">${reportNum(r.stock_opening)}</td>${n(r.stock_received)}${n(r.stock_transfer_in)}${n(r.stock_transfer_out)}
                ${n(r.stock_dispatched)}${n(r.stock_returned)}<td class="tnum rp-mt-strong">${reportNum(r.stock_closing)}</td>${counted(r.stock_physical)}${variance(r.stock_variance)}
            </tr>`).join("");
    }
    if (cards) {
        const cell = (name, value, bad) => `<div class="rp-mday-cell${bad ? " bad" : ""}"><span>${escapeHtml(name)}</span><strong class="tnum">${value}</strong></div>`;
        cards.innerHTML = sorted.map(r => {
            const variance = Number(r.stock_variance) || 0;
            const issues = Number(r.pairs_issues) || 0;
            const flags = [
                issues ? `${reportNum(issues)} pair${issues === 1 ? "" : "s"} with problems` : "",
                variance ? `Stock off by ${variance > 0 ? "+" : ""}${reportNum(variance)}` : "",
            ].filter(Boolean);
            return `
            <article class="rp-mday">
                <div class="rp-mday-head">
                    <strong title="${escapeHtml(r.suffix || "")}">${escapeHtml(reportDayLabel(r.date))}</strong>
                    <span class="muted tnum">${reportNum(r.orders_installed)} of ${reportNum(r.orders_total)} installed</span>
                </div>
                <div class="rp-mday-grid">
                    ${cell("Pending", reportNum(r.orders_pending))}
                    ${cell("Submitted", reportNum(r.pairs_submitted))}
                    ${cell("Photos", reportNum(r.photos_ingested))}
                    ${cell("Opening", reportNum(r.stock_opening))}
                    ${cell("Received", reportNum(r.stock_received))}
                    ${cell("Closing", reportNum(r.stock_closing))}
                    ${cell("In / out", `${reportNum(r.stock_transfer_in)} / ${reportNum(r.stock_transfer_out)}`)}
                    ${cell("Dispatched", reportNum(r.stock_dispatched))}
                    ${cell("Returned", reportNum(r.stock_returned))}
                </div>
                ${flags.length ? `<p class="rp-mday-flag bad">${escapeHtml(flags.join(". "))}.</p>` : ""}
            </article>`;
        }).join("");
    }
}

function onReportMonthChanged(value) {
    if (!/^\d{4}-\d{2}$/.test(value || "")) return;
    reportMonth = value;
    reportMonthPinned = true;
    void loadReportMonth(false);
}

function stepReportMonth(delta) {
    const base = reportMonth || reportDefaultMonth();
    const y = Number(base.slice(0, 4)), m = Number(base.slice(5, 7)) - 1 + delta;
    const d = new Date(y, m, 1);
    onReportMonthChanged(`${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`);
}

function closeMonthCsvMenu() {
    const menu = document.getElementById("rp-month-csv-menu");
    const toggle = document.getElementById("rp-month-csv-toggle");
    if (menu) menu.hidden = true;
    if (toggle) toggle.setAttribute("aria-expanded", "false");
}

function toggleMonthCsvMenu(event) {
    if (event) event.stopPropagation();
    const menu = document.getElementById("rp-month-csv-menu");
    const toggle = document.getElementById("rp-month-csv-toggle");
    if (!menu) return;
    const open = menu.hidden;
    menu.hidden = !open;
    if (toggle) toggle.setAttribute("aria-expanded", open ? "true" : "false");
    if (open) {
        const closeHandler = (e) => {
            if (e.type === "keydown" && e.key !== "Escape") return;
            closeMonthCsvMenu();
            document.removeEventListener("click", closeHandler);
            document.removeEventListener("keydown", closeHandler);
        };
        setTimeout(() => {
            document.addEventListener("click", closeHandler);
            document.addEventListener("keydown", closeHandler);
        }, 10);
    }
}

/** Download one month as CSV; a failure shows a plain message, never the server's text. */
function downloadMonthCsv(section, event) {
    if (event) event.preventDefault();
    closeMonthCsvMenu();
    const month = reportMonth || reportDefaultMonth();
    const sec = ["all", "daily", "orders", "pairs", "stock"].includes(section) ? section : "all";
    const url = `/api/reports/monthly/export/?month=${encodeURIComponent(month)}&section=${sec}`;
    const fail = () => {
        const text = `Could not download ${reportMonthLabel(month)}. Try again.`;
        if (typeof showToast === "function") showToast(text, "error"); else alert(text);
    };
    (async () => {
        try {
            const resp = await fetch(url, { credentials: "same-origin" });
            if (!resp.ok) {
                if (resp.status === 401 || resp.status === 403) {
                    const text = "Exports are not open to your role.";
                    if (typeof showToast === "function") showToast(text, "error"); else alert(text);
                } else {
                    fail();
                }
                return;
            }
            let filename = `CLOSE_Monthly_Report_${month}${sec === "all" ? "" : `_${sec}`}.csv`;
            const disp = resp.headers.get("Content-Disposition") || "";
            const m = /filename="?([^";]+)"?/.exec(disp);
            if (m) filename = m[1].trim();
            const blob = await resp.blob();
            const href = URL.createObjectURL(blob);
            const a = document.createElement("a");
            a.href = href;
            a.download = filename;
            a.style.display = "none";
            document.body.appendChild(a);
            a.click();
            setTimeout(() => { URL.revokeObjectURL(href); a.remove(); }, 1000);
            if (typeof showToast === "function") showToast(`Downloaded ${filename}`, "success");
        } catch (err) {
            console.warn("Monthly export failed:", err);
            fail();
        }
    })();
    return false;
}

// The month follows the working day until someone picks another month.
window.addEventListener("shiftDateChanged", () => {
    if (reportMonthPinned) return;
    const next = reportDefaultMonth();
    if (next === reportMonth) return;
    reportMonth = next;
    if (reportMonthVisible()) void loadReportMonth(false);
});

window.loadReportMonth = loadReportMonth;
window.renderReportMonth = renderReportMonth;
window.onReportMonthChanged = onReportMonthChanged;
window.stepReportMonth = stepReportMonth;
window.toggleMonthCsvMenu = toggleMonthCsvMenu;
window.downloadMonthCsv = downloadMonthCsv;

if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initReportView);
} else {
    initReportView();
}
window.setReportView = setReportView;

const REPORT_UNALLOC_SOURCE = {
    PAIR_LINK_FAILED: "Photo pair not linked to an order",
    DISPATCH_UNALLOCATED: "Taken to the line, no order",
};

/* Unallocated kits by reason (FRONTEND REQUEST 23.2): GET /api/stock/unallocated/ */
function reportDaySuffix() {
    return (typeof workingDaySuffix === "function" && workingDaySuffix()) || "";
}

function renderUnallocReasonList(listId, countId, bucket) {
    const items = (bucket && bucket.items) || [];
    reportSetText(countId, (bucket && bucket.count) || items.length || 0);
    const ul = document.getElementById(listId);
    if (!ul) return;
    if (!items.length) { ul.innerHTML = '<li class="muted">None.</li>'; return; }
    ul.innerHTML = items.slice(0, 50).map(it => {
        const who = [it.dispatched_by, it.dispatched_at].filter(Boolean).join(", ");
        return `<li><span class="plate">${escapeHtml(it.plate || "")}</span>`
            + (who ? ` <span class="muted small">${escapeHtml(who)}</span>` : "")
            + (it.has_camera_evidence ? ' <span class="muted small">photo kept</span>' : "") + "</li>";
    }).join("") + (items.length > 50 ? `<li class="muted">And ${items.length - 50} more: download the CSV.</li>` : "");
}

async function fetchUnallocatedByReason() {
    const note = document.getElementById("rp-reasons-note");
    const suffix = reportDaySuffix();
    try {
        const res = await fetch(`/api/stock/unallocated/?date_suffix=${encodeURIComponent(suffix)}`);
        const data = await res.json().catch(() => ({}));
        if (!res.ok || !data.success) {
            if (note) {
                note.hidden = false;
                note.textContent = data.code === "ITMS_ACCOUNT_NOT_LINKED"
                    ? "Connect your ITMS account (ITMS orders) to see why kits are unallocated."
                    : (data.error || "Could not load the reasons right now.");
            }
            renderUnallocReasonList("rp-nos-list", "rp-nos-count", null);
            renderUnallocReasonList("rp-mvr-list", "rp-mvr-count", null);
            return;
        }
        if (note) note.hidden = true;
        renderUnallocReasonList("rp-nos-list", "rp-nos-count", data.not_on_stock);
        renderUnallocReasonList("rp-mvr-list", "rp-mvr-count", data.skipped_by_mvr);
    } catch (err) {
        if (note) { note.hidden = false; note.textContent = "Could not reach the server for the reasons."; }
    }
}

function downloadUnallocatedByReasonCsv() {
    window.location.href = `/api/stock/unallocated/?date_suffix=${encodeURIComponent(reportDaySuffix())}&format=csv`;
}
window.fetchUnallocatedByReason = fetchUnallocatedByReason;
window.downloadUnallocatedByReasonCsv = downloadUnallocatedByReasonCsv;

function renderUnallocatedTable(items) {
    const tbody = document.getElementById("report-unallocated-tbody");
    if (!tbody) return;
    const more = document.getElementById("report-unallocated-more");

    if (!items || items.length === 0) {
        const msg = cachedUnallocatedItems.length ? "No plates match the filter." : "No unallocated kits. Every plate taken to the line is on an order or on the archive.";
        tbody.innerHTML = `<tr><td colspan="4" class="muted">${msg}</td></tr>`;
        if (more) more.hidden = true;
        return;
    }

    tbody.innerHTML = items.slice(0, 100).map(item => {
        const label = REPORT_UNALLOC_SOURCE[item.source] || "Does not match";
        const sourceId = item.source === "PAIR_LINK_FAILED" ? `Pair ${item.source_id}` : (item.source_id || "");
        const reason = item.reason ? `<span class="rp-note">${escapeHtml(item.reason)}</span>` : "";
        return `
            <tr>
                <td class="rp-c-plate">${reportPlateChip(item)}</td>
                <td data-label="From"><span class="bad">${escapeHtml(label)}</span>${sourceId ? `<span class="rp-note">${escapeHtml(sourceId)}</span>` : ""}${reason}</td>
                <td data-label="Kept at">${escapeHtml(item.warehouse || item.status || "") || '<span class="muted">Not known</span>'}</td>
                <td class="tnum muted rp-c-date" data-label="Date">${escapeHtml(item.date || "")}</td>
            </tr>`;
    }).join("");

    if (more) {
        more.hidden = items.length <= 100;
        more.textContent = `Showing 100 of ${items.length}. Download the CSV for all of them.`;
    }
}

function filterUnallocatedTable(query) {
    const q = (query || "").trim().toLowerCase();
    if (!q) {
        renderUnallocatedTable(cachedUnallocatedItems);
        return;
    }

    const filtered = cachedUnallocatedItems.filter(item => {
        const p = (item.plate || "").toLowerCase();
        const dp = (item.display_plate || "").toLowerCase();
        const src = (item.source_id || "").toLowerCase();
        const wh = (item.warehouse || "").toLowerCase();
        return p.includes(q) || dp.includes(q) || src.includes(q) || wh.includes(q);
    });

    renderUnallocatedTable(filtered);
}

const REPORT_SKIP_LABEL = {
    SKIPPED_SAFE_ROOM_SCAN: "Not scanned out of the safe room",
    SKIPPED_CAMERA_PHOTOS: "No photos taken",
};

function renderSkippedTable(items) {
    const tbody = document.getElementById("report-skipped-tbody");
    if (!tbody) return;

    if (!items || items.length === 0) {
        const msg = cachedSkippedItems.length ? "No plates match the filter." : "Nothing skipped. Every plate was scanned out of the safe room and photographed.";
        tbody.innerHTML = `<tr><td colspan="5" class="muted">${msg}</td></tr>`;
        return;
    }

    tbody.innerHTML = items.slice(0, 100).map(item => {
        const label = REPORT_SKIP_LABEL[item.problem_type]
            || String(item.problem_badge || "Skipped").replace(/[^\p{L}\p{N}\s.,()-]/gu, "").trim();
        const order = item.order_number && item.order_number !== "—" ? item.order_number : "No order";
        const vin = item.vin && item.vin !== "—" ? item.vin : "";
        return `
            <tr>
                <td class="rp-c-plate">${reportPlateChip(item)}</td>
                <td data-label="Order">${escapeHtml(order)}<span class="rp-note">${escapeHtml(item.stage || "")}</span></td>
                <td data-label="Why"><span class="bad">${escapeHtml(label)}</span><span class="rp-note">${escapeHtml(item.reason || "")}</span></td>
                <td data-label="Vehicle">${escapeHtml(vin) || '<span class="muted">Not known</span>'}<span class="rp-note">${escapeHtml(item.warehouse || "")}</span></td>
                <td data-label="To do">${escapeHtml(item.action_required || "")}</td>
            </tr>`;
    }).join("");
}

function filterSkippedTable(query) {
    const q = (query || "").trim().toLowerCase();
    if (!q) {
        renderSkippedTable(cachedSkippedItems);
        return;
    }

    const filtered = cachedSkippedItems.filter(item => {
        const p = (item.plate || "").toLowerCase();
        const dp = (item.display_plate || "").toLowerCase();
        const ord = (item.order_number || "").toLowerCase();
        const rsn = (item.reason || "").toLowerCase();
        const st = (item.stage || "").toLowerCase();
        return p.includes(q) || dp.includes(q) || ord.includes(q) || rsn.includes(q) || st.includes(q);
    });

    renderSkippedTable(filtered);
}

async function copySkippedRawPlates() {
    if (!cachedSkippedItems || cachedSkippedItems.length === 0) {
        if (typeof showToast === "function") {
            showToast("No skipped plates found to copy.", "warning");
        }
        return;
    }

    const plates = cachedSkippedItems.map(item => item.plate || item.display_plate).filter(Boolean);
    if (plates.length === 0) {
        if (typeof showToast === "function") {
            showToast("No valid plate numbers found in skipped list.", "warning");
        }
        return;
    }

    const textToCopy = plates.join("\n");
    const ok = await copyTextToClipboard(textToCopy);
    if (ok) {
        if (typeof showToast === "function") {
            showToast(`Copied ${plates.length} skipped plate${plates.length === 1 ? "" : "s"}.`, "success");
        }
    } else {
        if (typeof showToast === "function") {
            showToast("Failed to copy skipped plates to clipboard.", "error");
        }
    }
}

function copyTextToClipboard(text) {
    if (!text) return Promise.resolve(false);
    if (navigator.clipboard && window.isSecureContext) {
        return navigator.clipboard.writeText(text)
            .then(() => true)
            .catch(() => fallbackCopyText(text));
    }
    return Promise.resolve(fallbackCopyText(text));
}

function fallbackCopyText(text) {
    const textArea = document.createElement("textarea");
    textArea.value = text;
    textArea.style.position = "fixed";
    textArea.style.left = "-999999px";
    textArea.style.top = "-999999px";
    document.body.appendChild(textArea);
    textArea.focus();
    textArea.select();
    let successful = false;
    try {
        successful = document.execCommand("copy");
    } catch (err) {
        successful = false;
    }
    document.body.removeChild(textArea);
    return successful;
}

async function copyUnallocatedRawPlates() {
    if (!cachedUnallocatedItems || cachedUnallocatedItems.length === 0) {
        if (typeof showToast === "function") {
            showToast("No unallocated plates found to copy.", "warning");
        }
        return;
    }

    const plates = cachedUnallocatedItems.map(item => item.plate || item.display_plate).filter(Boolean);
    if (plates.length === 0) {
        if (typeof showToast === "function") {
            showToast("No valid plate numbers found in unallocated list.", "warning");
        }
        return;
    }

    const text = plates.join("\n");
    const ok = await copyTextToClipboard(text);
    if (ok) {
        if (typeof showToast === "function") {
            showToast(`Copied ${plates.length} plate number${plates.length === 1 ? "" : "s"} for the MVR officers.`, "success");
        }
    } else {
        if (typeof showToast === "function") {
            showToast("Failed to copy plates to clipboard.", "error");
        }
    }
}

async function copyMvrDocket() {
    try {
        let url = "/api/stock/mvr-docket/";
        if (reportCurrentDate) {
            url += `?date=${encodeURIComponent(reportCurrentDate)}`;
        }
        const resp = await fetch(url);
        const data = await resp.json();

        if (!data.success || !data.docket) {
            if (typeof showToast === "function") {
                showToast("Could not generate MVR Docket: " + (data.error || "Unknown error"), "error");
            }
            return;
        }

        const docketText = data.docket.formatted_docket;
        const count = data.docket.count || 0;
        const ok = await copyTextToClipboard(docketText);
        if (ok) {
            if (typeof showToast === "function") {
                showToast(`Copied the MVR docket (${count} plate${count === 1 ? "" : "s"}).`, "success");
            }
        } else {
            if (typeof showToast === "function") {
                showToast("Failed to copy MVR Docket to clipboard.", "error");
            }
        }
    } catch (err) {
        console.error("Error copying MVR docket:", err);
        if (typeof showToast === "function") {
            showToast("Error generating MVR docket: " + err, "error");
        }
    }
}


function toggleShiftCsvMenu(event) {
    if (event) {
        event.stopPropagation();
    }
    const menu = document.getElementById("shift-csv-dropdown");
    if (!menu) return;
    const isShown = menu.style.display === "block";
    menu.style.display = isShown ? "none" : "block";

    if (!isShown) {
        const closeHandler = () => {
            menu.style.display = "none";
            document.removeEventListener("click", closeHandler);
        };
        setTimeout(() => document.addEventListener("click", closeHandler), 10);
    }
}

if (typeof window.downloadCsvFile !== "function") {
    window.downloadCsvFile = async function(url, fallbackFilename) {
        try {
            const resp = await fetch(url);
            if (!resp.ok) {
                let errorMsg = `HTTP ${resp.status}`;
                try {
                    const json = await resp.json();
                    errorMsg = json.error || (json.errors && json.errors[0]?.message) || errorMsg;
                } catch (_) {
                    const txt = await resp.text();
                    if (txt && txt.length < 120) errorMsg = txt;
                }
                if (typeof showToast === "function") {
                    showToast(`Export failed: ${errorMsg}`, "error");
                } else {
                    alert(`Export failed: ${errorMsg}`);
                }
                return;
            }

            let filename = fallbackFilename || "export.csv";
            const disposition = resp.headers.get("Content-Disposition");
            if (disposition && disposition.includes("filename=")) {
                const matches = /filename[^;=\n]*=((['"]).*?\2|[^;\n]*)/.exec(disposition);
                if (matches && matches[1]) {
                    filename = matches[1].replace(/['"]/g, "").trim();
                }
            }

            const blob = await resp.blob();
            const blobUrl = window.URL.createObjectURL(blob);
            const a = document.createElement("a");
            a.style.display = "none";
            a.href = blobUrl;
            a.download = filename;
            document.body.appendChild(a);
            a.click();
            window.URL.revokeObjectURL(blobUrl);
            document.body.removeChild(a);

            if (typeof showToast === "function") {
                showToast(`Downloaded ${filename}`, "success");
            }
        } catch (err) {
            console.warn("Direct fetch download failed, falling back to direct navigation:", err);
            window.location.href = url;
        }
    };
}

function downloadReportCsv(type) {
    const suf = (window.activeShiftDateInfo && window.activeShiftDateInfo.suffix) ? window.activeShiftDateInfo.suffix : (reportCurrentDate || "ALL");
    const exportType = encodeURIComponent(type);
    const url = `/api/export/report/?type=${exportType}&date=${encodeURIComponent(suf)}`;
    const menu = document.getElementById("shift-csv-dropdown");
    if (menu) menu.style.display = "none";
    if (typeof downloadCsvFile === "function") {
        downloadCsvFile(url, `itms_${type}_${suf}.csv`);
    } else {
        window.location.href = url;
    }
}

function downloadCategoryCsv(category) {
    downloadReportCsv(category);
}

function downloadShiftPairsReport(event) {
    if (event) event.preventDefault();
    downloadReportCsv("master");
}

function openShiftReconcileModal() {
    const sufInput = document.getElementById("shift-reconcile-suffix");
    if (sufInput) {
        sufInput.value = reportCurrentDate || "";
    }
    if (typeof openModal === "function") {
        openModal("modal-shift-reconcile");
    } else {
        const modal = document.getElementById("modal-shift-reconcile");
        if (modal) modal.classList.add("active");
    }
}

function onShiftInputCountChanged() {
    const input = document.getElementById("shift-reconcile-morning-input");
    const countEl = document.getElementById("shift-reconcile-morning-count");
    if (!input || !countEl) return;
    const raw = input.value || "";
    const lines = raw.split(/[\r\n,;]+/).map(s => s.trim()).filter(s => s.length > 0);
    const unique = new Set(lines.map(s => s.toUpperCase().replace(/\s+/g, "")));
    countEl.textContent = `${unique.size} unique plate(s) entered`;
}

async function submitShiftReconciliation() {
    const morningInput = document.getElementById("shift-reconcile-morning-input");
    const returnsInput = document.getElementById("shift-reconcile-returns-input");
    const suffixInput = document.getElementById("shift-reconcile-suffix");
    const operatorInput = document.getElementById("shift-reconcile-operator");
    const syncChk = document.getElementById("shift-reconcile-sync-chk");
    const runBtn = document.getElementById("btn-run-shift-reconcile");

    const payload = {
        morning_plates: morningInput ? morningInput.value : "",
        return_plates: returnsInput ? returnsInput.value : "",
        date_suffix: suffixInput ? suffixInput.value : "",
        operator_name: operatorInput ? operatorInput.value : "Operator",
        sync_itms: syncChk ? syncChk.checked : true,
    };

    if (runBtn) {
        runBtn.disabled = true;
        runBtn.textContent = "Reconciling…";
    }

    try {
        const resp = await fetch("/api/stock/shift/reconcile/", {
            method: "POST",
            headers: {
                "Content-Type": "application/json",
            },
            body: JSON.stringify(payload),
        });

        const data = await resp.json();
        if (!data.success) {
            alert("Shift reconciliation failed: " + (data.error || "Unknown error"));
            return;
        }

        // Render results card
        const card = document.getElementById("shift-reconcile-results-card");
        if (card) {
            card.style.display = "flex";
            const s = data.summary || {};
            const dispEl = document.getElementById("shift-res-dispatched");
            const archEl = document.getElementById("shift-res-archived");
            const pendEl = document.getElementById("shift-res-pending");
            const retEl = document.getElementById("shift-res-returned");
            const unallocEl = document.getElementById("shift-res-unallocated");

            if (dispEl) dispEl.textContent = s.dispatched_count ?? 0;
            if (archEl) archEl.textContent = s.reconciled_installed_count ?? 0;
            if (pendEl) pendEl.textContent = s.on_line_active_count ?? 0;
            if (retEl) retEl.textContent = s.returned_count ?? 0;
            if (unallocEl) unallocEl.textContent = s.unallocated_count ?? 0;

            const cntUnalloc = document.getElementById("btn-cnt-unallocated");
            const cntArch = document.getElementById("btn-cnt-archived");
            const cntPend = document.getElementById("btn-cnt-pending");
            const cntDisp = document.getElementById("btn-cnt-dispatched");

            if (cntUnalloc) cntUnalloc.textContent = s.unallocated_count ?? 0;
            if (cntArch) cntArch.textContent = s.reconciled_installed_count ?? 0;
            if (cntPend) cntPend.textContent = s.on_line_active_count ?? 0;
            if (cntDisp) cntDisp.textContent = s.dispatched_count ?? 0;
        }

        if (typeof showToast === "function") {
            showToast(`Day reconciled: ${data.summary?.unallocated_count ?? 0} not on an order, ${data.summary?.reconciled_installed_count ?? 0} installed.`, "success");
        }

        // Refresh underlying totals in reports tab
        fetchReportTotals();
    } catch (err) {
        console.error("Error submitting shift reconciliation:", err);
        alert("Network or server error during reconciliation: " + err);
    } finally {
        if (runBtn) {
            runBtn.disabled = false;
            runBtn.textContent = "Run reconciliation";
        }
    }
}

function downloadShiftCsvFromModal(category) {
    const suffixInput = document.getElementById("shift-reconcile-suffix");
    const suf = (suffixInput && suffixInput.value) ? suffixInput.value : (reportCurrentDate || "today");
    const cat = encodeURIComponent(category);
    const url = `/api/stock/export/category/${cat}/?date=${encodeURIComponent(suf)}`;
    if (typeof downloadCsvFile === "function") {
        downloadCsvFile(url, `shift_${suf}_${category}.csv`);
    } else {
        window.location.href = url;
    }
}

function openStockKitSyncModal() {
    refreshStockKitReadinessInModal();
    if (typeof openModal === "function") {
        openModal("modal-sync-stock-kits");
    } else {
        const modal = document.getElementById("modal-sync-stock-kits");
        if (modal) modal.classList.add("active");
    }
}

async function refreshStockKitReadinessInModal() {
    try {
        const resp = await fetch("/api/stock/kits/readiness/");
        const data = await resp.json();
        if (data.success && data.readiness) {
            const r = data.readiness;
            const elTotal = document.getElementById("sync-kits-val-total");
            const elNew = document.getElementById("sync-kits-val-new");
            const elAlloc = document.getElementById("sync-kits-val-alloc");
            const elInst = document.getElementById("sync-kits-val-inst");
            const elWh = document.getElementById("sync-kits-wh-name");
            const elBadge = document.getElementById("sync-kits-header-badge");

            if (elTotal) elTotal.textContent = r.total_kits ?? 0;
            if (elNew) elNew.textContent = r.new_unallocated ?? 0;
            if (elAlloc) elAlloc.textContent = r.allocated_orders ?? 0;
            if (elInst) elInst.textContent = r.installed_archived ?? 0;
            if (elWh && r.facility_name) elWh.textContent = r.facility_name.substring(0, 24);
            if (elBadge) {
                elBadge.textContent = `${r.new_unallocated ?? 0} unallocated, ready for the line`;
            }
        }
    } catch (err) {
        console.warn("Could not load kit readiness:", err);
    }
}

function onSyncKitsInputCountChanged() {
    const input = document.getElementById("sync-kits-plates-input");
    const countEl = document.getElementById("sync-kits-input-count");
    if (!input || !countEl) return;
    const raw = input.value || "";
    const lines = raw.split(/[\r\n,;]+/).map(s => s.trim()).filter(s => s.length > 0);
    const unique = new Set(lines.map(s => s.toUpperCase().replace(/\s+/g, "")));
    countEl.textContent = `${unique.size} plate(s) entered`;
}

async function submitStockKitSync() {
    const input = document.getElementById("sync-kits-plates-input");
    const syncChk = document.getElementById("sync-kits-itms-chk");
    const runBtn = document.getElementById("btn-run-kits-sync");

    const payload = {
        plates: input ? input.value : "",
        sync_itms: syncChk ? syncChk.checked : true,
    };

    if (runBtn) {
        runBtn.disabled = true;
        runBtn.textContent = "Syncing kits…";
    }

    try {
        const resp = await fetch("/api/stock/kits/sync/", {
            method: "POST",
            headers: {
                "Content-Type": "application/json",
            },
            body: JSON.stringify(payload),
        });

        const data = await resp.json();
        if (!data.success) {
            alert("Stock kit sync failed: " + (data.error || "Unknown error"));
            return;
        }

        const resCard = document.getElementById("sync-kits-results-card");
        if (resCard) {
            resCard.style.display = "flex";
            const resTitle = document.getElementById("sync-kits-res-title");
            const resTime = document.getElementById("sync-kits-res-time");
            const resMsg = document.getElementById("sync-kits-res-msg");
            const resSeries = document.getElementById("sync-kits-res-series");

            if (resTitle) resTitle.textContent = `${data.result?.new_kits_ready_count ?? 0} kits ready as new`;
            if (resTime) resTime.textContent = `${data.result?.duration_ms ?? 0}ms`;
            if (resMsg) resMsg.textContent = data.result?.message || "Stock kits synchronized.";

            const seriesObj = data.result?.series_breakdown || {};
            const seriesStr = Object.entries(seriesObj).map(([s, c]) => `${s}: ${c}`).join(", ") || "All series ready";
            if (resSeries) resSeries.textContent = `By series: ${seriesStr}`;
        }

        if (typeof showToast === "function") {
            showToast(`Kits synced: ${data.result?.new_kits_ready_count ?? 0} ready as new.`, "success");
        }

        // Refresh live stats in modal and reports pane
        refreshStockKitReadinessInModal();
        fetchReportTotals();
    } catch (err) {
        console.error("Error running stock kit sync:", err);
        alert("Network or server error during kit sync: " + err);
    } finally {
        if (runBtn) {
            runBtn.disabled = false;
            runBtn.textContent = "Sync kits";
        }
    }
}




/**
 * Synchronizes active orders and completed archive orders for the selected shift work date.
 * Enforces authenticated session envelope, provides live UI feedback, and immediately reloads totals.
 */
async function syncReportShiftOrders() {
    const btn = document.getElementById("btn-sync-report-shift");
    const selectedDate = reportCurrentDate || "TODAY";

    const origText = btn ? btn.innerHTML : "Sync day orders";
    if (btn) {
        btn.disabled = true;
        btn.innerHTML = "<span>Syncing…</span>";
    }

    if (typeof showToast === "function") {
        showToast(`Syncing this day's orders from ITMS (${selectedDate})…`, "info");
    }

    try {
        const csrf = (typeof getCsrfToken === "function" ? getCsrfToken() : "")
            || document.querySelector('meta[name="csrf-token"]')?.content
            || (document.cookie.split('; ').find(row => row.startsWith('csrftoken='))?.split('=')[1] || '')
            || (document.querySelector('[name=csrfmiddlewaretoken]')?.value || '');

        const res = await fetch("/api/itms/orders/sync/now/", {
            method: "POST",
            headers: {
                "Content-Type": "application/x-www-form-urlencoded",
                "X-CSRFToken": csrf,
            },
            body: `tab=shift&date=${encodeURIComponent(selectedDate)}&pages=25`,
        });
        const data = await res.json();
        if (data.success) {
            const msg = `Day orders synced: ${data.active_seen || 0} active, ${data.archive_seen || 0} on the archive (${data.target_date || selectedDate}).`;
            if (typeof showToast === "function") showToast(msg, "success");
            await fetchReportTotals();
        } else {
            const err = data.error || data.message || "Shift sync failed";
            if (typeof showToast === "function") showToast(err, "error");
        }
    } catch (err) {
        if (typeof showToast === "function") showToast("Error syncing shift: " + err, "error");
    } finally {
        if (btn) {
            btn.disabled = false;
            btn.innerHTML = origText;
        }
    }
}

// Explicit window attachment to guarantee availability across tab lifecycles
window.syncReportShiftOrders = syncReportShiftOrders;
