/**
 * CLOSE Copilot - Tab 1: Today.
 * Fetches /api/stats/, fills the five counts, the five steps and the day summary,
 * keeps the phone-status poll running, and tidies the stock ledger that tab_stock.js fills.
 */

function _dashNum(v) {
    const n = Number(v || 0);
    return Number.isFinite(n) ? n.toLocaleString() : "0";
}

// The working day is always one day (v1.3.2). The old "all time" view toggle
// (hotkey D on Today) only re-renders now; all-time totals are always shown under each count.
function setDashboardViewMode(mode) {
    dashboardViewMode = mode;
    updateDashboardDisplay();
}

function updateDashboardDisplay() {
    if (!telemetryTotalStats) return;
    const total = telemetryTotalStats;
    const shift = telemetryShiftStats || {
        date: new Date().toISOString().slice(0, 10),
        total_pairs: 0,
        pending_review: 0,
        approved: 0,
        submitted: 0,
        issues: 0,
        batches_count: 0,
        total_photos: 0,
    };

    const rev = shift.pending_review || 0;
    const app = shift.approved || 0;
    const sub = shift.submitted || 0;
    const iss = shift.issues || 0;
    const pairs = shift.total_pairs || 0;
    const photos = shift.total_photos || 0;
    const batches = shift.batches_count || 0;

    // Summary line under the title
    const summary = document.getElementById("dash-shift-summary-text");
    if (summary) {
        if (!pairs && !photos) {
            summary.textContent = "No photos yet for this day. Start by adding photos.";
        } else {
            const ready = app ? ` ${_dashNum(app)} approved and ready to send.` : "";
            summary.textContent = `${_dashNum(sub)} of ${_dashNum(pairs)} pairs are on ITMS.${ready}`;
        }
    }
    setText("dash-submit-label", app ? `Submit ${_dashNum(app)} approved` : "Submit approved");

    // Five counts
    setText("kpi-review", _dashNum(rev));
    setText("kpi-approved", _dashNum(app));
    setText("kpi-submitted", _dashNum(sub));
    setText("kpi-issues", _dashNum(iss));
    setText("kpi-orders", _dashNum(total.total_orders));

    const priorReview = Math.max(0, (total.pending_review || 0) - rev);
    const priorApproved = Math.max(0, (total.approved || 0) - app);
    setText("kpi-context-review", `All time ${_dashNum(total.pending_review)}` + (priorReview ? `, ${_dashNum(priorReview)} from earlier days` : ""));
    setText("kpi-context-approved", `All time ${_dashNum(total.approved)}` + (priorApproved ? `, ${_dashNum(priorApproved)} from earlier days` : ""));
    setText("kpi-context-submitted", `All time ${_dashNum(total.submitted)}`);
    setText("kpi-context-issues", iss ? `All time ${_dashNum(total.issues)}` : `Nothing to fix. All time ${_dashNum(total.issues)}`);
    setText("kpi-context-orders", `${_dashNum(total.pending_orders)} pending`);
    const issuesTile = document.getElementById("dash-count-issues");
    if (issuesTile) issuesTile.classList.toggle("is-bad", iss > 0);

    // Five steps
    setText("flow-count-ingest", _dashNum(photos));
    setText("dash-step-batches", _dashNum(batches));
    setText("flow-count-pairs", _dashNum(pairs));
    setText("flow-count-vision", _dashNum(pairs));
    setText("flow-count-review", _dashNum(rev));
    setText("flow-count-submitted", _dashNum(sub));
    setText("dash-step-ready", _dashNum(app));

    let current = 1;
    if (photos) current = 2;
    if (pairs) current = 4;
    if (pairs && !rev) current = 5;
    for (let i = 1; i <= 5; i++) {
        const li = document.getElementById(`dash-step-${i}`);
        if (!li) continue;
        const done = i < current || (i === 5 && pairs > 0 && !rev && !app && sub > 0);
        li.classList.toggle("is-done", done);
        li.classList.toggle("is-current", i === current && !done);
    }

    // Phone progress bar
    const bar = document.getElementById("dash-progress");
    if (bar) {
        const parts = { sub, app, rev, bad: iss };
        let sum = 0;
        Object.keys(parts).forEach((k) => {
            const seg = document.getElementById(`dash-progress-${k}`);
            if (seg) seg.style.flexGrow = String(parts[k]);
            sum += parts[k];
        });
        bar.classList.toggle("is-empty", sum === 0);
        bar.setAttribute("aria-label", `${sub} on ITMS, ${app} approved, ${rev} waiting for review, ${iss} need fixing`);
    }

    // Footer
    setText("dash-shift-photos-val", `${_dashNum(photos)} photos this day (${_dashNum(total.total_photos)} in all)`);
    setText("dash-shift-batches-val", `${_dashNum(batches)} batches this day (${_dashNum(total.batches_count)} in all)`);
}

async function fetchStats() {
    try {
        const res = await fetch("/api/stats/");
        const data = await res.json();
        if (data.success) {
            const s = data.stats || data;
            telemetryTotalStats = s;
            telemetryShiftStats = s.shift || null;

            // Menu badge on Review: pairs waiting for review this day
            const shiftPending = s.shift ? s.shift.pending_review : s.pending_review;
            setText("badge-nav-queue", shiftPending !== undefined ? shiftPending : (s.pending_review || 0));

            // Review tab approved counter and submit button
            const shiftAppCount = s.shift && s.shift.approved !== undefined ? s.shift.approved : (s.approved || 0);
            const totalAppCount = s.approved !== undefined ? s.approved : 0;
            const activeScope = typeof currentQueueDateScope !== "undefined" ? currentQueueDateScope : "TODAY";
            const effectiveAppCount = (activeScope === "TODAY") ? shiftAppCount : totalAppCount;

            setText("queue-approved-count-text", `${effectiveAppCount} approved pair${effectiveAppCount === 1 ? '' : 's'} ready (${activeScope})`);
            const qAppBtn = document.getElementById("btn-queue-batch-submit");
            if (qAppBtn) {
                qAppBtn.innerHTML = `${typeof icon === "function" ? icon("send") : ""} Submit approved (${effectiveAppCount}) <span class="hotkey">B</span>`;
                qAppBtn.disabled = (effectiveAppCount === 0);
                qAppBtn.style.opacity = effectiveAppCount === 0 ? "0.6" : "1";
                qAppBtn.style.cursor = effectiveAppCount === 0 ? "not-allowed" : "pointer";
            }

            // Submission lock state (one submission at a time across the bond)
            const isLocked = Boolean(data.submission_locked !== undefined ? data.submission_locked : s.submission_locked);
            const lockInfo = data.submission_lock_info || s.submission_lock_info || null;
            if (typeof updateSubmissionLockState === "function") {
                updateSubmissionLockState(isLocked, lockInfo);
            }

            updateDashboardDisplay();
            if (typeof fetchStockDetails === "function") {
                fetchStockDetails();
            }

            // Live/dry-run state from config.json / Backoffice Controls
            if (data.dry_run !== undefined && typeof updateDryRunBadges === "function") {
                updateDryRunBadges(Boolean(data.dry_run), Boolean(data.dry_run_locked));
            }
        }
    } catch (err) {
        console.warn("Telemetry fetch error:", err);
    }
}

// ---------------------------------------------------------------------------
// Stock ledger: tab_stock.js writes the numbers and dark-theme colours into the
// kpi-* cells. Turn its "Variance" text into the Difference row and mark a
// shortfall in red, using classes instead of its inline colours.
// ---------------------------------------------------------------------------
function _dashTidyStockLedger() {
    const varSub = document.getElementById("kpi-sub-physical");
    const diff = document.getElementById("dash-stock-diff");
    if (varSub && diff) {
        const m = (varSub.textContent || "").match(/-?\+?\d[\d,]*/);
        const v = m ? parseInt(m[0].replace(/[,+]/g, ""), 10) : 0;
        const txt = v > 0 ? `+${v.toLocaleString()}` : (v < 0 ? `−${Math.abs(v).toLocaleString()}` : "0");
        if (diff.textContent !== txt) diff.textContent = txt;
        const row = document.getElementById("dash-stock-diff-row");
        if (row) row.classList.toggle("is-bad", v !== 0);
    }
    const closingSub = document.getElementById("kpi-sub-closing");
    const closingRow = document.getElementById("kpi-card-closing");
    if (closingSub && closingRow) {
        const shortfall = /shortfall/i.test(closingSub.textContent || "");
        closingRow.classList.toggle("is-bad", shortfall);
        const clean = shortfall ? "Shortfall: record missing deliveries" : "Calculated balance";
        if (closingSub.textContent !== clean) closingSub.textContent = clean;
    }
    ["kpi-sub-opening", "kpi-sub-received", "kpi-sub-installed"].forEach((id) => {
        const el = document.getElementById(id);
        if (el && el.textContent.indexOf(" | ") !== -1) el.textContent = el.textContent.replace(" | ", ", ");
    });
}

function _dashWatchStockLedger() {
    const table = document.querySelector("#pane-dashboard .t-ledger");
    if (!table || !window.MutationObserver) return;
    let queued = false;
    const obs = new MutationObserver(() => {
        if (queued) return;
        queued = true;
        requestAnimationFrame(() => { queued = false; _dashTidyStockLedger(); });
    });
    obs.observe(table, { subtree: true, childList: true, characterData: true });
    _dashTidyStockLedger();
}

// ---------------------------------------------------------------------------
// Phone connection. The QR code, address choice, copy link and guide live in the
// "Open on phone" dialog (modals.html, utils.js). These stay as safe no-ops for
// any old caller; the status poll keeps the menu's phone badge and the
// "new photos from phone" refresh working.
// ---------------------------------------------------------------------------
function onDashboardMobileIpChanged(selectedUrl) {
    if (!selectedUrl) return;
    if (typeof onMobileIpChanged === "function") onMobileIpChanged(selectedUrl);
}

function copyDashMobileUrl() {
    if (typeof copyMobileUrl === "function") copyMobileUrl();
}

async function initDashboardMobileQr() {
    if (typeof pollMobileCompanionStatus === "function") {
        try { await pollMobileCompanionStatus(); } catch (err) { console.warn("Phone status error:", err); }
    }
}

document.addEventListener("DOMContentLoaded", () => {
    _dashWatchStockLedger();
    initDashboardMobileQr();
    // Poll every 10s so phone connections and new phone photos show up
    setInterval(initDashboardMobileQr, 10000);
});
