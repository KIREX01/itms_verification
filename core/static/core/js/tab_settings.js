/**
 * CLOSE Copilot - TAB 7: TEAM AND SETTINGS
 * Keeps only vital operator controls in the Web UI (Active Bond, Shift Date,
 * Dry run, Time-Bound Email Invitation, and Version Updates).
 * Full Device/MAC/IP Firewall & Time-Bound Access Management lives in the TUI.
 */

async function loadSettings() {
    try {
        const res = await fetch("/api/settings/");
        const data = await res.json();
        if (data && data.success) {
            if (data.dry_run !== undefined || data.dry_run_locked !== undefined) {
                updateDryRunBadges(Boolean(data.dry_run), Boolean(data.dry_run_locked));
            }
            if (data.user_settings) {
                const strictChk = document.getElementById("settings-strict-bond-toggle");
                if (strictChk && data.user_settings.bond_strict_bond_scoping !== undefined) {
                    strictChk.checked = Boolean(data.user_settings.bond_strict_bond_scoping.value);
                }
                const step3Chk = document.getElementById("settings-submit-step3-toggle");
                if (step3Chk && data.user_settings.submission_submit_step3 !== undefined) {
                    step3Chk.checked = Boolean(data.user_settings.submission_submit_step3.value);
                }
            }
        }
    } catch (err) {
        console.warn("Failed to load settings:", err);
    }
}

async function toggleDryRun() {
    if (window.isDryRunLocked) {
        showToast("Dry run mode is locked ON from Backoffice Controls.", "warning");
        updateDryRunBadges(true, true);
        return;
    }
    try {
        const res = await fetch("/api/settings/toggle-dry-run/", { method: "POST" });
        const data = await res.json();
        if (data.success) {
            const isDry = data.dry_run ?? data.dry_run_mode;
            const isLocked = Boolean(data.dry_run_locked);
            showToast(data.message, "info");
            updateDryRunBadges(isDry, isLocked);
            fetchStats();
        } else {
            showToast(data.error || "Could not change dry run mode.", "warning");
            await loadSettings();
        }
    } catch (err) {
        showToast("Failed to toggle mode: " + err, "error");
    }
}

function updateDryRunBadges(isDry, isLocked) {
    if (typeof isLocked === "boolean") {
        window.isDryRunLocked = isLocked;
    }
    const locked = Boolean(window.isDryRunLocked);
    const effectiveDry = locked ? true : Boolean(isDry);

    const chk = document.getElementById("settings-dryrun-toggle");
    if (chk) {
        chk.checked = effectiveDry;
        chk.disabled = locked;
        chk.title = locked ? "Locked ON by Backoffice Controls" : "Toggle dry run mode";
        const chkLabel = chk.closest("label");
        if (chkLabel) {
            chkLabel.classList.toggle("is-locked", locked);
            chkLabel.title = locked ? "Locked ON by Backoffice Controls" : "";
        }
    }

    const badge = document.getElementById("settings-dryrun-badge");
    if (badge) {
        badge.className = effectiveDry
            ? (locked ? "set-mode is-dry is-locked" : "set-mode is-dry")
            : "set-mode is-live";
        badge.innerText = locked
            ? "Locked ON by Backoffice Controls"
            : (effectiveDry ? "Dry run: nothing is sent" : "Submitting live");
        badge.title = locked
            ? "Dry run is locked ON globally by Backoffice Controls"
            : (effectiveDry ? "Dry run: nothing is sent to stock.itms.ug" : "Submitting live to stock.itms.ug");
    }

    const lockNote = document.getElementById("settings-dryrun-locked-note");
    if (lockNote) {
        lockNote.hidden = !locked;
    }

    const headerBadge = document.getElementById("header-dryrun-badge");
    if (headerBadge) {
        headerBadge.className = effectiveDry
            ? (locked ? "day-bar-pill badge-yellow is-locked" : "day-bar-pill badge-yellow")
            : "day-bar-pill badge-red";
        headerBadge.innerText = locked
            ? "Dry Run (Locked)"
            : (effectiveDry ? "Dry Run" : "Live");
        headerBadge.title = locked
            ? "Locked ON by Backoffice Controls: nothing is sent to stock.itms.ug"
            : (effectiveDry
                ? "Dry run: nothing is sent to stock.itms.ug"
                : "Live mode: submissions are sent to stock.itms.ug");
    }

    const switchBtn = document.querySelector(".day-bar-mode-switch");
    if (switchBtn) {
        switchBtn.disabled = locked;
        switchBtn.classList.toggle("is-locked", locked);
        switchBtn.title = locked
            ? "Locked ON by Backoffice Controls"
            : "Switch between Live and Dry Run";
    }

    const orderInstallDryChk = document.getElementById("order-install-dry-run-chk");
    if (orderInstallDryChk) {
        if (locked) {
            orderInstallDryChk.checked = true;
            orderInstallDryChk.disabled = true;
            orderInstallDryChk.title = "Locked ON by Backoffice Controls";
        } else {
            orderInstallDryChk.disabled = false;
            orderInstallDryChk.title = "";
        }
    }
}

async function checkForUpdates(force = false) {
    const badge = document.getElementById("settings-update-badge");
    const desc = document.getElementById("settings-update-desc");
    const applyBtn = document.getElementById("btn-apply-update");
    const checkBtn = document.getElementById("btn-check-updates");
    const notesBox = document.getElementById("settings-release-notes-box");
    const notesContent = document.getElementById("release-notes-content");
    const notesTitle = document.getElementById("release-notes-title");
    const notesLink = document.getElementById("release-notes-link");
    const tagSpan = document.getElementById("btn-new-version-tag");

    if (badge) {
        badge.className = "set-status";
        badge.innerText = "Checking...";
    }
    if (checkBtn) checkBtn.disabled = true;

    try {
        const res = await fetch(`/api/updates/check/?force=${force ? "true" : "false"}`);
        const data = await res.json();

        if (data.success) {
            if (data.update_available) {
                if (badge) {
                    badge.className = "set-status is-new";
                    badge.innerText = `Update v${data.latest_version} available`;
                }
                if (desc) {
                    desc.innerHTML = `<strong>Version v${escapeHtml(data.latest_version)} is available.</strong> You have v${escapeHtml(data.current_version)}.`;
                }
                if (applyBtn) {
                    applyBtn.style.display = "inline-flex";
                    if (tagSpan) tagSpan.innerText = `v${escapeHtml(data.latest_version)}`;
                }
                if (notesBox) {
                    notesBox.style.display = "block";
                    if (notesTitle) notesTitle.innerText = `Release notes: ${escapeHtml(data.release_name || "v" + data.latest_version)}`;
                    if (notesLink && data.html_url) notesLink.href = data.html_url;
                    if (notesContent) notesContent.innerText = data.release_notes || "No release notes provided.";
                }
                showToast(`Update v${data.latest_version} is available.`, "info");
            } else {
                if (badge) {
                    badge.className = "set-status is-good";
                    badge.innerText = "Up to date";
                }
                if (desc) {
                    desc.innerText = `Running CLOSE Copilot v${escapeHtml(data.current_version)}. System is on the latest release.`;
                }
                if (applyBtn) applyBtn.style.display = "none";
                if (notesBox) notesBox.style.display = "none";
                if (force) showToast(`System is up to date (v${data.current_version}).`, "success");
            }
        } else {
            if (badge) {
                badge.className = "set-status";
                badge.innerText = "Could not check";
            }
            if (applyBtn) applyBtn.style.display = "none";
            if (notesBox) notesBox.style.display = "none";
            if (force) showToast(data.error || "Could not reach GitHub API", "warning");
        }
    } catch (err) {
        console.warn("Update check error:", err);
        if (badge) {
            badge.className = "set-status";
            badge.innerText = "Offline";
        }
    } finally {
        if (checkBtn) checkBtn.disabled = false;
    }
}

async function applySystemUpdate() {
    const applyBtn = document.getElementById("btn-apply-update");
    if (!confirm("Download and apply the update now?\n\nYour database and evidence photos are strictly protected.")) {
        return;
    }

    if (applyBtn) {
        applyBtn.disabled = true;
        applyBtn.innerText = "Downloading and applying update...";
    }
    showToast("Applying update from GitHub Releases...", "info");

    try {
        const res = await fetch("/api/updates/apply/", { method: "POST" });
        const data = await res.json();
        if (data.success) {
            showToast(data.message || "Update completed successfully!", "success");
            alert(data.message || "Update applied successfully!");
            checkForUpdates(true);
        } else {
            showToast(data.error || "Update failed", "error");
            alert("Update error: " + (data.error || "Failed applying update"));
        }
    } catch (err) {
        showToast("Update error: " + err, "error");
    } finally {
        if (applyBtn) {
            applyBtn.disabled = false;
            applyBtn.innerHTML = `${icon("download")}Update now`;
        }
    }
}

async function updateSetting(key, value) {
    try {
        const res = await fetch("/api/settings/", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ key, value }),
        });
        const data = await res.json();
        if (data.success) {
            showToast(`Setting updated: ${key}`, "success");
        } else {
            showToast(`Update error: ${data.error || "Unknown error"}`, "error");
        }
    } catch (err) {
        showToast(`Failed to update setting: ${err}`, "error");
    }
}

async function changeActiveBond(selectEl) {
    const code = selectEl.value;
    const name = selectEl.options[selectEl.selectedIndex].text;
    try {
        const res = await fetch("/api/itms/warehouses/", {
            method: "POST",
            headers: { "Content-Type": "application/x-www-form-urlencoded" },
            body: `code=${encodeURIComponent(code)}&name=${encodeURIComponent(name)}`,
        });
        const data = await res.json();
        if (data.success) {
            const badge = document.getElementById("settings-bond-badge");
            if (badge) badge.innerText = `Active: ${code}`;
            showToast(`Active bond facility set to ${code}`, "success");
        }
    } catch (err) {
        showToast(`Failed to switch bond facility: ${err}`, "error");
    }
}

function _renderWarehouseOptions(targetSel, warehouses, activeBond) {
    if (!targetSel) return;
    const currVal = targetSel.value;
    targetSel.innerHTML = "";
    warehouses.forEach(w => {
        const opt = document.createElement("option");
        opt.value = w.code;
        opt.textContent = `${w.code} - ${w.name}`;
        if (w.code === currVal || (activeBond && w.code === activeBond.code)) {
            opt.selected = true;
        }
        targetSel.appendChild(opt);
    });
}

function _updateBondSyncUI(data) {
    const sel = document.getElementById("settings-bond-select");
    const selItms = document.getElementById("itms-select-bond");
    if (data.warehouses && data.warehouses.length > 0) {
        _renderWarehouseOptions(sel, data.warehouses, data.active_bond);
        _renderWarehouseOptions(selItms, data.warehouses, data.active_bond);
    }
    if (data.active_bond) {
        const badge = document.getElementById("settings-bond-badge");
        if (badge) badge.innerText = `Active: ${data.active_bond.code}`;
        const itmsBadge = document.getElementById("itms-active-bond-badge");
        if (itmsBadge) itmsBadge.innerText = `${data.active_bond.name} (${data.active_bond.code})`;
    }
}

async function syncBondsFromITMS() {
    const btn = document.getElementById("btn-sync-bonds");
    if (btn) {
        btn.disabled = true;
        btn.innerHTML = `${icon("refresh")}Syncing...`;
    }
    showToast("Connecting to ITMS to discover bonded warehouses...", "info");
    try {
        const res = await fetch("/api/itms/sync_bonds/", { method: "POST" });
        const data = await res.json();
        if (data.success) {
            showToast(`Found ${data.count || 0} bonds in ITMS.`, "success");
            _updateBondSyncUI(data);
        } else {
            showToast(data.error || "Could not sync bonds from ITMS.", "warning");
        }
    } catch (err) {
        showToast(`Failed syncing bonds: ${err}`, "error");
    } finally {
        if (btn) {
            btn.disabled = false;
            btn.innerHTML = `${icon("refresh")}Sync bonds from ITMS`;
        }
    }
}

// ============================================================================
// Time-Bound Operator Email Invitation (Web UI)
// ============================================================================

async function sendTimeBoundEmailInvite() {
    const input = document.getElementById("security-preapprove-email");
    const durSel = document.getElementById("security-invite-duration");
    const btn = document.getElementById("btn-send-email-invite");
    const resultEl = document.getElementById("security-preapprove-result");

    if (!input || !input.value.trim()) {
        showToast("Enter an operator email address to invite.", "warning");
        return;
    }

    const email = input.value.trim();
    const durationHours = durSel ? parseInt(durSel.value, 10) || 24 : 24;

    if (btn) {
        btn.disabled = true;
        btn.innerText = "Sending...";
    }

    try {
        const res = await fetch("/api/security/action/", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
                action: "preapprove_email",
                email: email,
                duration_hours: durationHours,
            }),
        });
        const data = await res.json();
        if (data.success) {
            input.value = "";
            showToast(data.message || "Access code sent.", "success");
            if (resultEl) {
                resultEl.innerHTML = `Sent to <strong>${escapeHtml(email)}</strong>. Code <strong class="tnum">${escapeHtml(data.activation_code || "")}</strong>, valid until <strong class="tnum">${escapeHtml(data.expires_at || "")}</strong>.`;
            }
        } else {
            showToast(data.error || "Failed to send email invitation.", "error");
        }
    } catch (err) {
        showToast("Invitation error: " + err, "error");
    } finally {
        if (btn) {
            btn.disabled = false;
            btn.innerHTML = `${icon("mail")}Send access code`;
        }
    }
}

// Backwards-compatible alias
const preapproveOperatorEmail = sendTimeBoundEmailInvite;
