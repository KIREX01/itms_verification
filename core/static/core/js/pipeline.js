
// ============================================================================
// Concurrency Lock & Truthful Batch Submission Controllers (Section 16)
// ============================================================================
window.isGlobalSubmissionLocked = false;
window.globalSubmissionLockInfo = null;
window.lastBatchFailures = [];

window.updateSubmissionLockState = function(isLocked, lockInfo) {
    window.isGlobalSubmissionLocked = Boolean(isLocked);
    window.globalSubmissionLockInfo = lockInfo || null;

    const qAppBtn = document.getElementById("btn-queue-batch-submit");
    const qActionBtn = document.getElementById("btn-submit-action");
    const subConfirmBtn = document.getElementById("btn-sub-start-confirm");
    const headerPill = document.getElementById("header-submission-indicator");
    const headerText = document.getElementById("header-submission-text");

    if (isLocked) {
        const activePlate = lockInfo ? (lockInfo.registration_number || lockInfo.order_number || '') : '';
        const activeOp = lockInfo ? (lockInfo.operator || 'operator') : 'operator';
        const elapsed = lockInfo && lockInfo.elapsed_seconds ? Math.round(lockInfo.elapsed_seconds) : 0;
        const lockMsg = `${activeOp} is submitting ${activePlate || 'an order'} (${elapsed}s)...`;

        if (!isBatchSubmitting) {
            if (qAppBtn) {
                qAppBtn.textContent = `Submitting ${activePlate || 'an order'} (${elapsed}s)...`;
                qAppBtn.disabled = true;
                qAppBtn.style.opacity = "0.7";
                qAppBtn.style.cursor = "not-allowed";
                qAppBtn.title = lockMsg;
            }
            if (qActionBtn) {
                qActionBtn.disabled = true;
                qActionBtn.style.opacity = "0.7";
                qActionBtn.title = lockMsg;
            }
            if (subConfirmBtn && !isBatchSubmitting) {
                subConfirmBtn.disabled = true;
                subConfirmBtn.style.opacity = "0.7";
                subConfirmBtn.title = lockMsg;
            }
            if (headerText) headerText.innerText = `${activeOp} is submitting ${activePlate || 'an order'} (${elapsed}s)`;
            if (headerPill) {
                headerPill.className = "badge badge-yellow";
                headerPill.style.display = "inline-flex";
                headerPill.title = `Wait: ${activeOp} is sending ${activePlate || 'an order'} to ITMS.`;
            }
        }
    } else {
        if (!isBatchSubmitting) {
            if (qActionBtn) {
                qActionBtn.disabled = false;
                qActionBtn.style.opacity = "1";
                qActionBtn.title = "Submit this pair to ITMS (Enter)";
            }
            if (subConfirmBtn) {
                subConfirmBtn.disabled = false;
                subConfirmBtn.style.opacity = "1";
            }
            if (headerPill && headerPill.className.includes("badge-yellow")) {
                headerPill.className = "badge badge-green";
                hideTopSubmissionIndicator();
            }
        }
    }
};

window.reviewConflictsFromSubmitModal = function() {
    closeSubmissionModal();
    if (typeof switchNavTab === "function") switchNavTab(4); // Switch to Queue Tab
    setTimeout(() => {
        if (typeof setWorkQueueFilter === "function") {
            setWorkQueueFilter("ISSUES");
        }
        if (typeof showToast === "function") {
            showToast("Review now shows the pairs that need fixing.", "warning");
        }
    }, 120);
};

window.jumpToFailedPairsInQueue = function(failedPairIds) {
    closeSubmissionModal();
    const ids = failedPairIds || window.lastBatchFailures.map(f => f.pairId);
    if (typeof switchNavTab === "function") switchNavTab(4); // Switch to Queue Tab
    setTimeout(() => {
        if (typeof setWorkQueueFilter === "function") {
            setWorkQueueFilter("ISSUES");
        }
        if (ids && ids.length > 0 && typeof selectPair === "function") {
            selectPair(ids[0]);
        }
        if (typeof showToast === "function") {
            showToast(`Review now shows the ${ids ? ids.length : ''} pair(s) that failed to submit.`.replace("  ", " "), "warning");
        }
    }, 120);
};

/**
 * ITMS CLOSING SYSTEM - BACKGROUND PIPELINE & ACTIVITY CONSOLE
 * Triggers dual-stream joint vision, order sync, batch submissions,
 * progress polling, and terminal stream logging.
 */

async function triggerPipeline(taskType = "full_pipeline") {
    appendConsoleLog(`Starting background task '${taskType}'...`, "info");
    try {
        const res = await fetch("/api/pipeline/run/", {
            method: "POST",
            headers: { "Content-Type": "application/x-www-form-urlencoded" },
            body: `task_type=${encodeURIComponent(taskType)}`,
        });
        const data = await res.json();
        if (data.success) {
            showToast(data.message, "info");
            startPipelineSSE();
        } else {
            showToast(data.message || "Failed to start pipeline", "warning");
        }
    } catch (err) {
        showToast("Pipeline error: " + err, "error");
    }
}

async function triggerMatching() {
    triggerPipeline("matcher");
}

async function triggerSyncOrders() {
    appendConsoleLog("Triggered order registry sync from ITMS WebApp...", "info");
    try {
        const res = await fetch("/api/orders/sync/", { method: "POST" });
        const data = await res.json();
        if (data.success) {
            showToast(data.message, "info");
            startPipelineSSE();
        }
    } catch (err) {
        showToast("Sync error: " + err, "error");
    }
}

let batchSubmissionAborted = false;
let isBatchSubmitting = false;
let currentSubmissionTask = null; // { type: "single", pair: {...} } or { type: "batch", pairs: [...] }
let currentSubmissionDryRun = true;
let currentSubmissionDryRunLocked = false;

/**
 * Fetches the latest system configuration from /api/settings/
 * to ensure submission mode strictly adheres to config.json.
 */
async function fetchLatestSubmissionSettings() {
    try {
        const res = await fetch("/api/settings/");
        const data = await res.json();
        if (data && data.dry_run !== undefined) {
            currentSubmissionDryRunLocked = Boolean(data.dry_run_locked);
            currentSubmissionDryRun = currentSubmissionDryRunLocked ? true : Boolean(data.dry_run);
            if (typeof updateDryRunBadges === "function") {
                updateDryRunBadges(currentSubmissionDryRun, currentSubmissionDryRunLocked);
            }
            return currentSubmissionDryRun;
        }
    } catch (err) {
        console.warn("Could not refresh settings before submission:", err);
    }
    const headerBadge = document.getElementById("header-dryrun-badge");
    if (headerBadge) {
        currentSubmissionDryRunLocked = headerBadge.innerText.includes("Locked");
        currentSubmissionDryRun = currentSubmissionDryRunLocked || headerBadge.innerText.includes("Dry Run");
    }
    return currentSubmissionDryRun;
}

/**
 * Updates UI labels and mode badge in the submission confirmation modal.
 */
function updateSubModalModeDisplay(isDry) {
    const locked = Boolean(currentSubmissionDryRunLocked || window.isDryRunLocked);
    const effectiveDry = locked ? true : Boolean(isDry);

    const modeBadge = document.getElementById("sub-modal-mode-badge");
    if (modeBadge) {
        modeBadge.innerText = locked ? "Dry run (Locked)" : (effectiveDry ? "Dry run" : "Live");
        modeBadge.className = effectiveDry ? "badge badge-yellow" : "badge badge-red";
    }

    const dryChk = document.getElementById("sub-modal-dryrun-chk");
    if (dryChk) {
        dryChk.checked = effectiveDry;
        dryChk.disabled = locked;
        dryChk.title = locked ? "Locked ON by Backoffice Controls" : "";
    }

    const desc = document.getElementById("sub-confirm-dryrun-desc");
    if (desc) {
        desc.innerText = locked
            ? "Dry run is locked ON by Backoffice Controls: every step runs, but nothing is sent to stock.itms.ug."
            : (effectiveDry
                ? "Dry run is on: every step runs, but nothing is sent to stock.itms.ug."
                : "Dry run is off: the photos and records are sent to stock.itms.ug.");
    }

    const btnConfirm = document.getElementById("btn-sub-start-confirm");
    if (btnConfirm && currentSubmissionTask) {
        const sendIcon = (typeof icon === "function") ? icon("send") : "";
        if (currentSubmissionTask.type === "batch") {
            const count = (currentSubmissionTask.pairs || []).length;
            btnConfirm.innerHTML = effectiveDry
                ? `${sendIcon} Dry run ${count} orders <kbd>Enter</kbd>`
                : `${sendIcon} Submit ${count} orders <kbd>Enter</kbd>`;
        } else {
            btnConfirm.innerHTML = effectiveDry
                ? `${sendIcon} Dry run this pair <kbd>Enter</kbd>`
                : `${sendIcon} Confirm and submit <kbd>Enter</kbd>`;
        }
        btnConfirm.style.background = "";
        btnConfirm.style.borderColor = "";
        btnConfirm.style.color = "";
    }
}

/**
 * Handles toggling the Dry-Run switch directly inside the submission modal.
 * Persists the preference to config.json via /api/settings/toggle-dry-run/.
 */
async function onSubModalDryRunToggled() {
    const dryChk = document.getElementById("sub-modal-dryrun-chk");
    if (!dryChk) return;
    if (currentSubmissionDryRunLocked || window.isDryRunLocked) {
        dryChk.checked = true;
        updateSubModalModeDisplay(true);
        showToast("Dry run mode is locked ON from Backoffice Controls.", "warning");
        return;
    }
    const isDry = dryChk.checked;
    currentSubmissionDryRun = isDry;
    updateSubModalModeDisplay(isDry);
    if (typeof updateDryRunBadges === "function") {
        updateDryRunBadges(isDry, false);
    }

    try {
        const res = await fetch("/api/settings/toggle-dry-run/", {
            method: "POST",
            headers: { "Content-Type": "application/x-www-form-urlencoded" },
            body: `dry_run=${isDry}`,
        });
        const data = await res.json();
        if (data && data.success) {
            const serverLocked = Boolean(data.dry_run_locked);
            const serverDry = serverLocked ? true : Boolean(data.dry_run ?? isDry);
            currentSubmissionDryRunLocked = serverLocked;
            currentSubmissionDryRun = serverDry;
            updateSubModalModeDisplay(serverDry);
            if (typeof updateDryRunBadges === "function") {
                updateDryRunBadges(serverDry, serverLocked);
            }
            showToast(serverDry ? "Dry run on: nothing will be sent to ITMS." : "Dry run off: submissions go to ITMS.", "info");
        } else if (data) {
            await fetchLatestSubmissionSettings();
            updateSubModalModeDisplay(currentSubmissionDryRun);
            showToast(data.error || "Could not change dry run mode.", "warning");
        }
    } catch (err) {
        console.warn("Error persisting modal dry-run toggle:", err);
    }
}

/**
 * Opens pre-submission review & confirmation modal for a SINGLE pair.
 */
async function openSingleSubmissionModal(pair) {
    if (!pair) return;
    if (!pair.order && !pair.order_number) {
        showToast("This pair has no ITMS order yet. Link an order first (L).", "warning");
        return;
    }

    // Refresh live config from config.json
    const isDry = await fetchLatestSubmissionSettings();
    currentSubmissionTask = { type: "single", pair: pair };

    const plate = pair.registration_number_detected || "Pair #" + pair.id;
    const orderNo = pair.order ? pair.order.order_number : (pair.order_number || "—");

    setText("sub-modal-title", "Submit this pair to ITMS");
    setText("sub-confirm-scope-title", "One pair");
    setText("sub-confirm-count-badge", "1 order ready");
    setText("sub-confirm-target-main", plate);
    setText("sub-confirm-target-sub", `Order ${orderNo} · front and rear photos checked`);

    const batchListBox = document.getElementById("sub-confirm-batch-list-box");
    if (batchListBox) batchListBox.style.display = "none";

    updateSubModalModeDisplay(isDry);

    // Switch phases: Show confirm phase, hide progress phase
    const pConfirm = document.getElementById("sub-phase-confirm");
    const pProgress = document.getElementById("sub-phase-progress");
    if (pConfirm) pConfirm.style.display = "flex";
    if (pProgress) pProgress.style.display = "none";

    openModal("modal-submission-progress");
}

/**
 * Opens pre-submission review & confirmation modal for ALL approved pairs (Batch).
 */
async function triggerBatchSubmit(requestedScope, shiftDate = null) {
    if (isBatchSubmitting) {
        reopenSubmissionModal();
        return;
    }

    if (window.isGlobalSubmissionLocked && !isBatchSubmitting) {
        const lockInfo = window.globalSubmissionLockInfo;
        const activePlate = lockInfo ? (lockInfo.registration_number || lockInfo.order_number || '') : '';
        const activeOp = lockInfo ? (lockInfo.operator || 'another operator') : 'another operator';
        showToast(`${activeOp} is submitting ${activePlate || 'an order'} right now. Wait for it to finish.`, "warning");
        return;
    }

    const currentShiftDate = shiftDate || (window.activeShiftDateInfo && (window.activeShiftDateInfo.date || window.activeShiftDateInfo.suffix)) || "";

    try {
        // Always query for all approved pairs across all shift batches for the active shift date
        // limit=5000 is the API maximum; a lower cap silently dropped approved pairs past it.
        let pairsUrl = `/api/pairs/?batch=ALL&status=SENDABLE&limit=5000`;  // approved + waiting to send (offline)
        if (currentShiftDate && currentShiftDate !== "ALL") {
            pairsUrl += `&date=${encodeURIComponent(currentShiftDate)}`;
        }
        const res = await fetch(pairsUrl);
        const data = await res.json();
        const allPairs = data.pairs || [];

        // Exclude pairs that are already SUBMITTED to ITMS to prevent false discrepancy alarms
        const approvedPairs = allPairs.filter(p => 
            (p.verification_status === "APPROVED" || p.verification_status === "OFFLINE_OUTBOX") && 
            p.submission_status !== "SUBMITTED"
        );
        const totalInScope = (data.counts && data.counts.all !== undefined) ? data.counts.all : allPairs.length;
        const approvedInScope = approvedPairs.length;
        // Everything in scope that is not yet approved/submitted: issues AND pairs still awaiting review.
        const doneInScope = (data.counts && data.counts.done !== undefined) ? data.counts.done : approvedInScope;
        const unapprovedCount = Math.max(0, totalInScope - doneInScope);

        // User-friendly label for the current working target
        const targetLabel = (currentShiftDate && currentShiftDate !== "ALL") 
            ? `${data.shift_display || currentShiftDate}`
            : "all days";

        if (approvedPairs.length === 0) {
            showToast(`Nothing approved to submit for ${targetLabel}. ${unapprovedCount} pair(s) still need review.`, "info");
            return;
        }

        // Refresh live config from config.json
        const isDry = await fetchLatestSubmissionSettings();
        currentSubmissionTask = {
            type: "batch",
            pairs: approvedPairs,
            scope: "ALL",
            targetLabel: targetLabel,
            totalInScope: totalInScope,
            approvedInScope: approvedInScope,
            unapprovedCount: unapprovedCount,
        };

        setText("sub-modal-title", "Submit approved pairs to ITMS");
        setText("sub-confirm-scope-title", `Working day: ${targetLabel}`);
        setText("sub-confirm-count-badge", `${approvedPairs.length} ready`);
        setText("sub-confirm-target-main", `${approvedPairs.length} approved ${approvedPairs.length === 1 ? 'order' : 'orders'}`);
        setText("sub-confirm-target-sub", "They are sent one after another, in this order.");

        // Pre-Submission Physical Discrepancy Banner (Section 16.3 B)
        const discBanner = document.getElementById("sub-confirm-discrepancy-banner");
        const btnReviewConflicts = document.getElementById("btn-sub-review-conflicts");
        if (discBanner) {
            if (unapprovedCount > 0) {
                setText("sub-discrepancy-approved-count", approvedInScope);
                setText("sub-discrepancy-total-count", totalInScope);
                setText("sub-discrepancy-unapproved-count", unapprovedCount);
                const descContainer = discBanner.querySelector("div:last-child");
                if (descContainer) {
                    descContainer.innerHTML = `
                        Only <strong>${approvedInScope}</strong> of <strong>${totalInScope}</strong> pairs for ${escapeHtml(targetLabel)} are approved.
                        <strong>${unapprovedCount}</strong> pair(s) that still need review will not be sent until they are approved.
                    `;
                }
                discBanner.style.display = "block";
                if (btnReviewConflicts) btnReviewConflicts.style.display = "inline-flex";
            } else {
                discBanner.style.display = "none";
                if (btnReviewConflicts) btnReviewConflicts.style.display = "none";
            }
        }

        // Reset any leftover exception summary elements
        const exSummary = document.getElementById("sub-exception-summary");
        const btnJumpFailed = document.getElementById("btn-sub-jump-failed");
        if (exSummary) exSummary.style.display = "none";
        if (btnJumpFailed) btnJumpFailed.style.display = "none";

        const batchListBox = document.getElementById("sub-confirm-batch-list-box");
        if (batchListBox) {
            batchListBox.style.display = "flex";
            batchListBox.innerHTML = approvedPairs.slice(0, 50).map((p, idx) => {
                const pPlate = p.registration_number_detected || "Pair #" + p.id;
                const pOrder = p.order ? p.order.order_number : (p.order_number || "—");
                const shiftTag = p.is_latest_batch ? 'Latest batch' : (p.is_today ? 'Today' : 'Earlier');
                return `<div class="c-list-row">
                    <span class="n">${idx+1}</span>
                    <span class="plate sm">${escapeHtml(pPlate)}</span>
                    <span class="grow">Order ${escapeHtml(pOrder)}</span>
                    <span class="muted small">${shiftTag}</span>
                </div>`;
            }).join("") + (approvedPairs.length > 50 ? `<div class="c-list-more">and ${approvedPairs.length - 50} more pairs</div>` : "");
        }

        updateSubModalModeDisplay(isDry);

        // Switch phases: Show confirm phase, hide progress phase
        const pConfirm = document.getElementById("sub-phase-confirm");
        const pProgress = document.getElementById("sub-phase-progress");
        if (pConfirm) pConfirm.style.display = "flex";
        if (pProgress) pProgress.style.display = "none";

        openModal("modal-submission-progress");
    } catch (err) {
        showToast("Could not load the approved pairs: " + err, "error");
    }
}

/**
 * Executes the active submission task (Single or Batch) with full telemetry.
 */
async function startSubmissionExecution() {
    if (!currentSubmissionTask) return;

    const isDryRun = currentSubmissionDryRun;
    batchSubmissionAborted = false;
    isBatchSubmitting = true;

    // Transition from Phase 1 (Confirm) to Phase 2 (Progress)
    const pConfirm = document.getElementById("sub-phase-confirm");
    const pProgress = document.getElementById("sub-phase-progress");
    if (pConfirm) pConfirm.style.display = "none";
    if (pProgress) pProgress.style.display = "flex";

    setText("sub-modal-title", isDryRun ? "Dry run in progress" : "Submitting to ITMS");

    const modeBadge = document.getElementById("sub-modal-mode-badge");
    if (modeBadge) {
        modeBadge.innerText = isDryRun ? "Dry run" : "Live";
        modeBadge.className = isDryRun ? "badge badge-yellow" : "badge badge-red";
    }

    const btnAbort = document.getElementById("btn-sub-abort");
    if (btnAbort) {
        btnAbort.style.display = "inline-flex";
        btnAbort.disabled = false;
        btnAbort.innerHTML = `${(typeof icon === "function") ? icon("stop") : ""} Stop`;
    }
    const btnDone = document.getElementById("btn-sub-done");
    if (btnDone) btnDone.style.display = "none";

    const logStream = document.getElementById("sub-live-log-stream");
    if (logStream) logStream.innerHTML = "";

    const progressBar = document.getElementById("sub-progress-bar-fill");
    if (progressBar) progressBar.style.width = "0%";

    if (currentSubmissionTask.type === "single") {
        const p = currentSubmissionTask.pair;
        const plate = p.registration_number_detected || "Pair #" + p.id;
        const orderNo = p.order ? p.order.order_number : (p.order_number || "—");

        setText("sub-kpi-total", 1);
        setText("sub-kpi-success", 0);
        setText("sub-kpi-failed", 0);
        setText("sub-kpi-remaining", 1);
        setText("sub-progress-percent", "0%");
        setText("sub-item-index-badge", "1 / 1");

        setText("sub-active-plate", plate);
        setText("sub-active-order", `Order ${orderNo}`);
        setText("sub-status-desc", `Sending the photos to ITMS (${isDryRun ? 'dry run' : 'live'})...`);

        appendSubmissionLog(`1 of 1: submitting ${plate}, order ${orderNo} (${isDryRun ? 'dry run' : 'live'})...`, "info");
        showTopSubmissionIndicator(`Submitting ${plate}...`);
        updateSubmitPillProgress(1, 1, plate, 50);

        let success = false;
        try {
            const subRes = await fetch(`/api/pairs/${p.id}/action/`, {
                method: "POST",
                headers: { "Content-Type": "application/x-www-form-urlencoded" },
                body: `action=submit&dry_run=${isDryRun}`,
            });
            let subData = {};
            try {
                subData = await subRes.json();
            } catch (jsonErr) {
                subData = { success: false, error: "Invalid response from server." };
            }

            if (subRes.status === 409 || subData.code === "SUBMISSION_IN_PROGRESS") {
                const lockMsg = subData.error || subData.message || "Another submission is currently in progress.";
                setText("sub-kpi-failed", 0);
                setText("sub-status-desc", `Submission paused: ${lockMsg}`);
                setText("sub-active-plate", "Waiting: someone else is submitting");
                appendSubmissionLog(`Waiting: ${lockMsg}`, "warning");
                showToast(lockMsg, "warning");
                isBatchSubmitting = false;
                if (btnAbort) btnAbort.style.display = "none";
                if (btnDone) btnDone.style.display = "inline-flex";
                hideTopSubmissionIndicator();
                if (typeof fetchStats === "function") fetchStats();
                return;
            }

            if (subData.success) {
                success = true;
                setText("sub-kpi-success", 1);
                setText("sub-kpi-remaining", 0);
                setText("sub-progress-percent", "100%");
                if (progressBar) progressBar.style.width = "100%";
                setText("sub-status-desc", `Sent to ITMS. Receipt: ${subData.token || 'OK'}`);
                appendSubmissionLog(`Sent: ${plate}. Receipt: ${subData.token || 'OK'}`, "success");
                showToast(`Submitted ${plate} (${isDryRun ? 'dry run' : 'live'}).`, "success");
            } else {
                setText("sub-kpi-failed", 1);
                setText("sub-kpi-remaining", 0);
                setText("sub-progress-percent", "100%");
                if (progressBar) progressBar.style.width = "100%";
                setText("sub-status-desc", `Not sent: ${subData.error || subData.message}`);
                appendSubmissionLog(`Failed: ${plate}: ${subData.error || subData.message}`, "error");
                showToast(`${plate} was not sent: ${subData.error || subData.message}`, "error");
            }
        } catch (netErr) {
            setText("sub-kpi-failed", 1);
            setText("sub-kpi-remaining", 0);
            setText("sub-progress-percent", "100%");
            setText("sub-status-desc", `Could not reach the server: ${netErr}`);
            appendSubmissionLog(`Failed: ${plate}: could not reach the server (${netErr})`, "error");
            showToast(`Could not reach the server: ${netErr}`, "error");
        }

        isBatchSubmitting = false;
        if (btnAbort) btnAbort.style.display = "none";
        if (btnDone) btnDone.style.display = "inline-flex";

        showTopSubmissionIndicator(`Done: ${plate} ${success ? 'sent' : 'not sent'}`);
        finishSubmitPill(success ? 1 : 0, success ? 0 : 1, 1);
        setTimeout(() => {
            if (!isBatchSubmitting) hideTopSubmissionIndicator();
        }, 5000);

        fetchStats();
        fetchPairs();
        if (typeof fetchHistoryEvents === "function" && activeNavTab === 5) {
            fetchHistoryEvents();
        }

    } else if (currentSubmissionTask.type === "batch") {
        const approvedPairs = currentSubmissionTask.pairs || [];
        const total = approvedPairs.length;

        setText("sub-kpi-total", total);
        setText("sub-kpi-success", 0);
        setText("sub-kpi-failed", 0);
        setText("sub-kpi-remaining", total);
        setText("sub-progress-percent", "0%");
        setText("sub-item-index-badge", `1 / ${total}`);

        appendSubmissionLog(`Starting: ${total} approved pairs (${isDryRun ? 'dry run' : 'live'})...`, "info");
        showTopSubmissionIndicator(`Submitting 0 of ${total}`);
        updateSubmitPillProgress(0, total, "", 0);

        let succeeded = 0;
        let failed = 0;
        let batchFailures = [];
        window.lastBatchFailures = [];

        for (let i = 0; i < total; i++) {
            if (batchSubmissionAborted) {
                appendSubmissionLog("Stopped by you.", "warning");
                break;
            }

            const p = approvedPairs[i];
            const plate = p.registration_number_detected || "Pair #" + p.id;
            const orderNo = p.order ? p.order.order_number : (p.order_number || "—");
            const currentIdx = i + 1;

            setText("sub-item-index-badge", `${currentIdx} / ${total}`);
            setText("sub-active-plate", plate);
            setText("sub-active-order", `Order ${orderNo}`);
            setText("sub-status-desc", `Sending the photos to ITMS (${isDryRun ? 'dry run' : 'live'})...`);

            const currentPct = Math.round(((i) / total) * 100);
            setText("sub-progress-percent", `${currentPct}%`);
            if (progressBar) progressBar.style.width = `${currentPct}%`;

            showTopSubmissionIndicator(`Submitting ${currentIdx} of ${total}: ${plate}`);
            updateSubmitPillProgress(currentIdx, total, plate, currentPct);
            appendSubmissionLog(`${currentIdx} of ${total}: submitting ${plate}, order ${orderNo}...`, "info");

            try {
                const subRes = await fetch(`/api/pairs/${p.id}/action/`, {
                    method: "POST",
                    headers: { "Content-Type": "application/x-www-form-urlencoded" },
                    body: `action=submit&dry_run=${isDryRun}`,
                });
                let subData = {};
                try {
                    subData = await subRes.json();
                } catch (jsonErr) {
                    subData = { success: false, error: "Invalid response from server." };
                }

                // Section 16.3 A: Mutual Exclusion Lock Conflict (HTTP 409)
                if (subRes.status === 409 || subData.code === "SUBMISSION_IN_PROGRESS") {
                    const lockMsg = subData.error || subData.message || "Another submission is currently in progress.";
                    appendSubmissionLog(`${currentIdx} of ${total}: waiting, ${lockMsg}`, "warning");
                    showToast(lockMsg, "warning");

                    // Do NOT count as failed; stop further execution safely so operator can wait
                    isBatchSubmitting = false;
                    if (btnAbort) btnAbort.style.display = "none";
                    if (btnDone) btnDone.style.display = "inline-flex";
                    setText("sub-status-desc", `Paused: ${lockMsg}`);
                    setText("sub-active-plate", "Waiting: someone else is submitting");
                    hideTopSubmissionIndicator();
                    if (typeof fetchStats === "function") fetchStats();
                    return;
                }

                if (subData.success) {
                    succeeded++;
                    setText("sub-kpi-success", succeeded);
                    appendSubmissionLog(`${currentIdx} of ${total}: sent ${plate}. Receipt: ${subData.token || 'OK'}`, "success");
                } else {
                    failed++;
                    setText("sub-kpi-failed", failed);
                    const errMsg = subData.error || subData.message || 'Error';
                    const isOutbox = Boolean(subData.queued_outbox || errMsg.includes("Offline Outbox"));
                    batchFailures.push({
                        pairId: p.id,
                        plate: plate,
                        orderNumber: orderNo,
                        error: errMsg,
                        isOutbox: isOutbox
                    });
                    appendSubmissionLog(`${currentIdx} of ${total}: failed ${plate}: ${errMsg}`, "error");
                }
            } catch (netErr) {
                failed++;
                setText("sub-kpi-failed", failed);
                const errMsg = String(netErr);
                batchFailures.push({
                    pairId: p.id,
                    plate: plate,
                    orderNumber: orderNo,
                    error: errMsg,
                    isOutbox: false
                });
                appendSubmissionLog(`${currentIdx} of ${total}: failed ${plate}: could not reach the server (${errMsg})`, "error");
            }

            const remaining = total - (i + 1);
            setText("sub-kpi-remaining", remaining);
            const stepPct = Math.round(((i + 1) / total) * 100);
            setText("sub-progress-percent", `${stepPct}%`);
            if (progressBar) progressBar.style.width = `${stepPct}%`;
        }

        isBatchSubmitting = false;
        finishSubmitPill(succeeded, failed, total);
        window.lastBatchFailures = batchFailures;

        const unapprovedCount = (currentSubmissionTask && currentSubmissionTask.unapprovedCount) || 0;
        const btnJumpFailed = document.getElementById("btn-sub-jump-failed");
        const exSummary = document.getElementById("sub-exception-summary");
        const exList = document.getElementById("sub-exception-list");

        // Section 16.3 C: Truthful Completion State & Exceptions Breakdown
        if (batchSubmissionAborted) {
            setText("sub-status-desc", `Stopped. ${succeeded} sent, ${failed} failed.`);
            setText("sub-active-plate", "Stopped");
            const modeBadge = document.getElementById("sub-modal-mode-badge");
            if (modeBadge) {
                modeBadge.innerText = "Stopped";
                modeBadge.className = "badge badge-yellow";
            }
        } else if (failed > 0) {
            // Exceptions Encountered (Amber/Red Truthful Header)
            const outboxCount = batchFailures.filter(f => f.isOutbox).length;
            const outboxMsg = outboxCount > 0 ? ` (${outboxCount} waiting in the offline outbox)` : '';
            setText("sub-status-desc", `Finished with problems: ${succeeded} sent, ${failed} failed${outboxMsg}.`);
            setText("sub-active-plate", `${succeeded} of ${total} sent, ${failed} failed`);
            setText("sub-item-index-badge", `${total} / ${total}`);

            const modeBadge = document.getElementById("sub-modal-mode-badge");
            if (modeBadge) {
                modeBadge.innerText = "Finished with problems";
                modeBadge.className = "badge badge-red";
            }

            // Populate exception list panel
            if (exSummary && exList) {
                exList.innerHTML = batchFailures.map(f => `
                    <div class="c-list-row">
                        <span class="plate sm">${escapeHtml(f.plate)}</span>
                        <span class="grow">Order ${escapeHtml(f.orderNumber || '—')}</span>
                        <span class="err">${escapeHtml(f.error)}</span>
                    </div>
                `).join("");
                exSummary.style.display = "block";
            }

            if (btnJumpFailed) {
                btnJumpFailed.style.display = "inline-flex";
                btnJumpFailed.innerHTML = `${(typeof icon === "function") ? icon("search") : ""} Show failed pairs (${failed})`;
                btnJumpFailed.onclick = () => jumpToFailedPairsInQueue(batchFailures.map(f => f.pairId));
            }
        } else if (unapprovedCount > 0) {
            // Approved subset succeeded, but unapproved pairs remain in queue
            setText("sub-status-desc", `All ${succeeded} approved pairs sent. ${unapprovedCount} pair(s) still need review.`);
            setText("sub-active-plate", `${succeeded} approved pairs sent`);
            setText("sub-item-index-badge", `${total} / ${total}`);

            const modeBadge = document.getElementById("sub-modal-mode-badge");
            if (modeBadge) {
                modeBadge.innerText = "Partly sent";
                modeBadge.className = "badge badge-yellow";
            }
            if (exSummary) exSummary.style.display = "none";
            if (btnJumpFailed) {
                btnJumpFailed.style.display = "inline-flex";
                btnJumpFailed.innerHTML = `${(typeof icon === "function") ? icon("review") : ""} Review ${unapprovedCount} open pairs`;
                btnJumpFailed.onclick = reviewConflictsFromSubmitModal;
            }
        } else {
            // 100% Truthful Green Completion
            setText("sub-status-desc", `All ${succeeded} pairs sent to ITMS.`);
            setText("sub-active-plate", "All pairs sent");
            setText("sub-item-index-badge", `${total} / ${total}`);

            const modeBadge = document.getElementById("sub-modal-mode-badge");
            if (modeBadge) {
                modeBadge.innerText = "All sent";
                modeBadge.className = "badge badge-green";
            }
            if (exSummary) exSummary.style.display = "none";
            if (btnJumpFailed) btnJumpFailed.style.display = "none";
        }

        if (btnAbort) btnAbort.style.display = "none";
        if (btnDone) btnDone.style.display = "inline-flex";

        showTopSubmissionIndicator(`Done: ${succeeded} sent, ${failed} failed`);
        setTimeout(() => {
            if (!isBatchSubmitting) hideTopSubmissionIndicator();
        }, 5000);

        showToast(`Submit finished: ${succeeded} sent, ${failed} failed.`, succeeded > 0 ? "success" : "warning");
        fetchStats();
        fetchPairs();
        if (typeof fetchHistoryEvents === "function" && activeNavTab === 5) {
            fetchHistoryEvents();
        }
    }
}

function abortBatchSubmission() {
    if (!isBatchSubmitting) return;
    batchSubmissionAborted = true;
    appendSubmissionLog("Stopping after the current pair...", "warning");
    const btnAbort = document.getElementById("btn-sub-abort");
    if (btnAbort) {
        btnAbort.disabled = true;
        btnAbort.innerText = "Stopping...";
    }
}

function minimizeSubmissionModal() {
    closeModal("modal-submission-progress");
    const pill = document.getElementById("global-bg-submit-pill");
    if (pill) pill.style.display = "block";
    showToast("Submitting in the background. Click the progress box to open it again.", "info");
}

function reopenSubmissionModal() {
    const pill = document.getElementById("global-bg-submit-pill");
    if (pill) pill.style.display = "none";
    openModal("modal-submission-progress");
}

function updateSubmitPillProgress(currentIdx, total, plate, pct) {
    const pill = document.getElementById("global-bg-submit-pill");
    if (!pill) return;
    const label = document.getElementById("global-bg-submit-label");
    const pctEl = document.getElementById("global-bg-submit-pct");
    const fill = document.getElementById("global-bg-submit-fill");
    const desc = document.getElementById("global-bg-submit-desc");
    if (label) label.textContent = `Submitting ${currentIdx} of ${total}`;
    if (pctEl) pctEl.textContent = `${pct}%`;
    if (fill) fill.style.width = `${pct}%`;
    if (desc) desc.textContent = plate ? `Now: ${plate}` : "Sending to ITMS...";
}

function finishSubmitPill(succeeded, failed, total) {
    const pill = document.getElementById("global-bg-submit-pill");
    if (!pill) return;
    const label = document.getElementById("global-bg-submit-label");
    const pctEl = document.getElementById("global-bg-submit-pct");
    const fill = document.getElementById("global-bg-submit-fill");
    const desc = document.getElementById("global-bg-submit-desc");
    if (label) label.textContent = failed > 0 ? "Finished with problems" : "All submitted";
    if (pctEl) pctEl.textContent = "100%";
    if (fill) fill.style.width = "100%";
    if (desc) desc.textContent = `${succeeded} sent, ${failed} failed. Click to open.`;
    setTimeout(() => {
        if (!isBatchSubmitting && pill) pill.style.display = "none";
    }, 15000);
}

function appendSubmissionLog(msg, type = "info") {
    const stream = document.getElementById("sub-live-log-stream");
    if (!stream) return;
    const timeStr = new Date().toTimeString().split(" ")[0];
    const div = document.createElement("div");
    const cls = type === "success" ? "ok" : type === "error" ? "err" : type === "warning" ? "warn" : "info";
    div.innerHTML = `<span class="t">${timeStr}</span> <span class="${cls}">${escapeHtml(msg)}</span>`;
    stream.appendChild(div);
    stream.scrollTop = stream.scrollHeight;
}

let pipelineEventSource = null;

function handlePipelineStatusUpdate(st) {
    const qInd = document.getElementById("queue-processing-indicator");
    const qTxt = document.getElementById("queue-processing-text");
    if (st.running) {
        if (qInd) qInd.style.display = "flex";
        if (qTxt) qTxt.innerText = `Vision: ${st.stage || 'Processing'} (${st.progress || 0}%)`;
        appendConsoleLog(`Stage: ${st.stage || 'Processing'} (${st.progress || 0}%) - ${st.message || ''}`, "info");
    } else {
        if (qInd) qInd.style.display = "none";
        appendConsoleLog(`Pipeline task finished: ${st.message || 'Complete'}`, st.success ? "success" : "error");
        fetchStats();
        fetchPairs();
    }
}

function startPipelineSSE() {
    if (!window.EventSource) {
        startPipelinePolling();
        return;
    }
    if (pipelineEventSource) {
        pipelineEventSource.close();
        pipelineEventSource = null;
    }
    try {
        pipelineEventSource = new EventSource("/api/stream/events/");
        pipelineEventSource.onmessage = function (event) {
            try {
                const data = JSON.parse(event.data);
                if (data && data.pipeline) {
                    handlePipelineStatusUpdate(data.pipeline);
                    if (!data.pipeline.running && pipelineEventSource) {
                        pipelineEventSource.close();
                        pipelineEventSource = null;
                    }
                }
            } catch (e) {
                console.warn("Error parsing SSE data:", e);
            }
        };
        pipelineEventSource.onerror = function () {
            if (pipelineEventSource) {
                pipelineEventSource.close();
                pipelineEventSource = null;
            }
            startPipelinePolling();
        };
    } catch (e) {
        startPipelinePolling();
    }
}

function startPipelinePolling() {
    if (pipelinePollInterval) clearInterval(pipelinePollInterval);
    const qInd = document.getElementById("queue-processing-indicator");
    const qTxt = document.getElementById("queue-processing-text");

    pipelinePollInterval = setInterval(async () => {
        try {
            const res = await fetch("/api/pipeline/status/");
            const st = await res.json();
            handlePipelineStatusUpdate(st);
            if (!st.running) {
                clearInterval(pipelinePollInterval);
                pipelinePollInterval = null;
            }
        } catch (err) {
            console.warn("Polling error:", err);
        }
    }, 1500);
}

function appendConsoleLog(message, type = "info") {
    // Latest background activity (pipeline stages, uploads, ITMS sync) shows as one line in the day bar.
    const timeStr = new Date().toTimeString().split(" ")[0];
    console.log(`[${timeStr}] [${type.toUpperCase()}] ${message}`);
    const line = document.getElementById("activity-stream");
    if (!line) return;
    line.textContent = message;
    line.title = `${timeStr}: ${message}`;
    line.className = `day-bar-activity ${type}`;
    line.hidden = false;
    clearTimeout(window._activityLineTimer);
    // Final messages clear themselves; running stages stay until the next update.
    if (type !== "info") {
        window._activityLineTimer = setTimeout(() => { line.hidden = true; }, 10000);
    }
}


// -----------------------------------------------------------------------------
// Universal CSRF & Application-Wide Shift Date Controller
// -----------------------------------------------------------------------------

if (typeof window.getCsrfToken !== "function") {
    window.getCsrfToken = function() {
        const input = document.querySelector('[name=csrfmiddlewaretoken]');
        if (input && input.value) return input.value;
        const match = document.cookie.match(/(?:^|; )csrftoken=([^;]*)/);
        return match ? decodeURIComponent(match[1]) : "";
    };
}

window.activeShiftDateInfo = {
    suffix: "",
    formatted_date: "",
    mode: "today",
    is_today: true,
    display: ""
};

window.cachedAvailableShiftDates = [];

window.initGlobalShiftDate = async function() {
    try {
        const res = await fetch("/api/settings/shift-date/");
        const data = await res.json();
        if (data.success) {
            if (data.active_shift) {
                window.activeShiftDateInfo = data.active_shift;
            }
            if (data.available_dates) {
                window.cachedAvailableShiftDates = data.available_dates;
            }
            populateAllShiftDropdowns(window.cachedAvailableShiftDates, window.activeShiftDateInfo);
            syncAllDateSelectorsUI(window.activeShiftDateInfo);
        }
    } catch (err) {
        console.warn("initGlobalShiftDate error:", err);
    }
};

window.populateAllShiftDropdowns = function(dates, activeShift) {
    if (activeShift) {
        window.activeShiftDateInfo = activeShift;
    }
    const activeSfx = activeShift ? activeShift.suffix : "";

    // Top Centralized Header, Dashboard & Mobile Drawer Selectors
    const shiftSelects = document.querySelectorAll("select.header-shift-select, #global-shift-select, #dash-global-shift-select, #drawer-global-shift-select");
    if (!shiftSelects || shiftSelects.length === 0) return;

    shiftSelects.forEach(sel => {
        const currentSelected = sel.value || activeSfx;
        sel.innerHTML = "";

        // v1.3.2: always one working day; no "All dates" option.

        if (Array.isArray(dates) && dates.length > 0) {
            dates.forEach(d => {
                const opt = document.createElement("option");
                opt.value = d.suffix;
                const star = d.is_today ? " (Live Shift)" : "";
                opt.textContent = `${d.formatted_date} [${d.suffix}]${star}`;
                if (d.suffix === currentSelected || (!currentSelected && d.suffix === activeSfx)) {
                    opt.selected = true;
                }
                sel.appendChild(opt);
            });
        } else if (activeShift && activeShift.suffix) {
            const opt = document.createElement("option");
            opt.value = activeShift.suffix;
            opt.textContent = `${activeShift.formatted_date || activeShift.suffix} [${activeShift.suffix}] (Live Shift)`;
            opt.selected = true;
            sel.appendChild(opt);
        }
    });
};

window.setGlobalShiftDate = async function(targetVal) {
    if (!targetVal) return;
    try {
        const csrf = typeof getCsrfToken === "function" ? getCsrfToken() : "";
        const res = await fetch("/api/settings/shift-date/", {
            method: "POST",
            headers: {
                "Content-Type": "application/json",
                "X-CSRFToken": csrf,
            },
            body: JSON.stringify({ target_date: targetVal })
        });
        const data = await res.json();
        if (data.success && data.active_shift) {
            const previousDay = window.activeShiftDateInfo && (window.activeShiftDateInfo.suffix || window.activeShiftDateInfo.date);
            window.activeShiftDateInfo = data.active_shift;
            syncAllDateSelectorsUI(data.active_shift);
            const dayChanged = previousDay !== (data.active_shift.suffix || data.active_shift.date);
            if (dayChanged && typeof showToast === "function") {
                showToast(`Working day: ${data.active_shift.formatted_date || data.active_shift.display}`, "success");
            }

            // Dispatch global event
            window.dispatchEvent(new CustomEvent("shiftDateChanged", { detail: data.active_shift }));

            // Update Reports Hub
            let reportCurrentDate = data.active_shift.suffix;
            if (typeof window.reportCurrentDate !== "undefined") {
                window.reportCurrentDate = reportCurrentDate;
            }
            if (typeof fetchReportTotals === "function") {
                void fetchReportTotals();
            }

            // Update Stock Hub
            let currentStockDateSuffix = data.active_shift.suffix;
            if (typeof window.currentStockDateSuffix !== "undefined") {
                window.currentStockDateSuffix = currentStockDateSuffix;
            }
            if (typeof refreshStockLedger === "function") {
                void refreshStockLedger();
            }

            // Update ITMS Orders Explorer
            if (typeof loadItmsOrders === "function") {
                void loadItmsOrders();
            }

            // Update Batches Ingestion Tab (Global Shift Scoping)
            if (typeof loadBatchesList === "function") {
                void loadBatchesList();
            } else if (typeof fetchBatchesList === "function") {
                void fetchBatchesList();
            }

            // Update Review Queue Tab (Global Shift Scoping)
            if (typeof fetchPairs === "function") {
                void fetchPairs(data.active_shift.date || data.active_shift.suffix);
            }
        } else {
            if (typeof showToast === "function") {
                showToast(`Shift date update failed: ${data.error || "Unknown error"}`, "error");
            }
        }
    } catch (err) {
        console.error("Error setting global shift date:", err);
    }
};

function attachLaptopCalendarPicker(picker) {
    if (!picker || picker.dataset.hasPickerListener === "1") return;
    picker.dataset.hasPickerListener = "1";
    picker.addEventListener("click", () => {
        try {
            if (typeof picker.showPicker === "function") {
                picker.showPicker();
            }
        } catch (e) {
            // Browser might already show picker or not support method
        }
    });
}

window.syncAllDateSelectorsUI = function(shiftInfo) {
    if (!shiftInfo) return;
    window.activeShiftDateInfo = shiftInfo;
    const sfx = shiftInfo.suffix;
    const shiftLabel = shiftInfo.formatted_date ? `${shiftInfo.formatted_date} (${sfx})` : (shiftInfo.display || sfx || "Live Shift");

    // Synchronize all shift selectors across desktop and mobile header/drawer
    const shiftSelects = document.querySelectorAll("select.header-shift-select, #global-shift-select, #dash-global-shift-select, #drawer-global-shift-select, #header-global-shift-select");
    shiftSelects.forEach(sel => {
        if (sfx) {
            sel.value = sfx;
        }
    });

    // Synchronize interactive calendar date pickers across header, drawer, and settings
    const datePickers = document.querySelectorAll("input.header-shift-datepicker, #settings-manual-date-picker, #header-global-shift-date, #drawer-global-shift-date");
    let isoVal = "";
    if (shiftInfo.date && shiftInfo.date !== "ALL") {
        isoVal = shiftInfo.date;
    } else if (shiftInfo.suffix && /^\d{6}$/.test(shiftInfo.suffix)) {
        const s = shiftInfo.suffix;
        isoVal = `20${s.substring(4, 6)}-${s.substring(2, 4)}-${s.substring(0, 2)}`;
    }
    datePickers.forEach(dp => {
        attachLaptopCalendarPicker(dp);
        if (isoVal) {
            dp.value = isoVal;
        }
    });

    // Reports Hub - Read-only active shift badge & focus indicator
    const repBadge = document.getElementById("report-active-shift-badge");
    if (repBadge) {
        repBadge.textContent = shiftLabel;
    }
    const repFocusBadge = document.getElementById("report-selected-date-badge");
    if (repFocusBadge) {
        repFocusBadge.textContent = `Focus: ${shiftLabel}`;
    }

    // Stock Management - Read-only active shift badge
    const stockBadge = document.getElementById("stock-active-shift-badge");
    if (stockBadge) {
        stockBadge.textContent = shiftLabel;
    }

};

document.addEventListener("DOMContentLoaded", () => {
    void initGlobalShiftDate();
    document.querySelectorAll("input.header-shift-datepicker, #header-global-shift-date, #drawer-global-shift-date, #settings-manual-date-picker").forEach(attachLaptopCalendarPicker);
});

window.addEventListener("shiftDateChanged", (e) => {
    if (e && e.detail) {
        syncAllDateSelectorsUI(e.detail);
    }
});


/* Background progress: while an upload or a submission runs and its dialog is closed,
   its pill (with the percentage) shows on every tab, phone included. */
function syncBackgroundProgressPills() {
    const isOpen = id => { const m = document.getElementById(id); return !!(m && m.classList.contains("active")); };
    const up = document.getElementById("global-bg-upload-pill");
    const sub = document.getElementById("global-bg-submit-pill");
    const uploading = typeof isBatchIngesting !== "undefined" && isBatchIngesting;
    const submitting = typeof isBatchSubmitting !== "undefined" && isBatchSubmitting;
    if (up && uploading) up.style.display = isOpen("modal-batch-upload") ? "none" : "block";
    if (sub && submitting) sub.style.display = isOpen("modal-submission-progress") ? "none" : "block";
    const shown = el => !!(el && el.style.display === "block");
    document.body.classList.toggle("bg-two", shown(up) && shown(sub));
}
setInterval(syncBackgroundProgressPills, 600);
