/**
 * CLOSE Copilot - TAB 2: ITMS ORDERS
 * ITMS sign-in and connection strip, the active orders / archive / kits explorer,
 * the order inspector and links to the evidence photos held on ITMS.
 */

const ITMS_DASH = "—";

function itmsClock(value) {
    let d = null;
    if (value instanceof Date) d = value;
    else if (typeof value === "number" && value > 0) d = new Date(value < 1e12 ? value * 1000 : value);
    else if (typeof value === "string" && value) {
        const n = Number(value);
        d = Number.isFinite(n) && n > 0 ? new Date(n < 1e12 ? n * 1000 : n) : new Date(value);
    }
    if (!d || Number.isNaN(d.getTime())) return "";
    return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

function renderItmsLastSync(st) {
    const el = document.getElementById("itms-last-sync");
    if (!el) return;
    if (window.itmsLastSyncAt) {
        el.textContent = `Last sync ${itmsClock(window.itmsLastSyncAt)}`;
    } else if (st && st.authenticated && st.last_verified_at) {
        const t = itmsClock(st.last_verified_at);
        el.textContent = t ? `Session checked ${t}` : "";
    } else {
        el.textContent = "";
    }
}

var itmsAutoSubviewDone = false;

async function fetchItmsStatus(force = false) {
    try {
        const res = await fetch(force ? "/api/itms/status/?force=1" : "/api/itms/status/");
        const data = await res.json();
        if (data.success && data.status) {
            const st = data.status;
            const pane = document.getElementById("pane-itms");
            const wasConnected = pane ? pane.dataset.itmsConnected : "";
            const badge = document.getElementById("header-itms-badge");
            const strip = document.getElementById("itms-conn-strip");
            const dot = document.getElementById("itms-conn-dot");
            const sessionBadge = document.getElementById("itms-session-badge");
            const accountEmail = document.getElementById("itms-account-email");
            const accountDetails = document.getElementById("itms-account-details");
            const btnDisconnectView = document.getElementById("btn-disconnect-itms-view");
            const btnSettingsDisconnect = document.getElementById("btn-settings-itms-disconnect");
            const signinStatus = document.getElementById("itms-signin-status");
            const signinDot = document.getElementById("itms-signin-dot");
            const signinTitle = document.getElementById("itms-signin-status-title");
            const signinDetail = document.getElementById("itms-signin-status-detail");
            const btnSync = document.getElementById("btn-itms-sync-all");
            const settingsEmail = document.getElementById("settings-itms-email");
            const modalBadge = document.getElementById("itms-modal-badge");
            const modalUser = document.getElementById("itms-modal-user");
            const modalDetail = document.getElementById("itms-modal-detail");
            const modalBtnDisconnect = document.getElementById("btn-itms-disconnect");

            if (pane) pane.dataset.itmsConnected = st.authenticated ? "1" : "0";

            if (st.authenticated) {
                if (badge) {
                    badge.className = "day-bar-pill badge-green";
                    badge.innerText = st.user_email ? `ITMS · ${st.user_email}` : "ITMS connected";
                    badge.title = st.user_email
                        ? `ITMS connected as ${st.user_email} on ${st.url || "stock.itms.ug"} (click to manage)`
                        : `ITMS connected on ${st.url || "stock.itms.ug"}`;
                }
                if (strip) strip.dataset.state = "connected";
                if (dot) dot.className = "c-dot good";
                if (sessionBadge) sessionBadge.innerText = "Connected to ITMS";
                if (accountEmail) {
                    accountEmail.innerHTML = st.user_email
                        ? `Signed in as <strong>${escapeHtml(st.user_email)}</strong>`
                        : "Signed in";
                }
                if (accountDetails) {
                    const days = Number(st.expires_in_days);
                    accountDetails.innerText = `Session on ${st.url || "stock.itms.ug"}` +
                        (Number.isFinite(days) && days > 0 ? `, ends in about ${days} day${days === 1 ? "" : "s"}.` : ".");
                }
                if (signinStatus) signinStatus.dataset.state = "connected";
                if (signinDot) signinDot.className = "c-dot good";
                if (signinTitle) signinTitle.innerText = "Connected to ITMS";
                if (signinDetail) signinDetail.innerText = st.user_email ? `Signed in as ${st.user_email}.` : "ITMS session is active.";
                if (btnDisconnectView) btnDisconnectView.style.display = "inline-flex";
                if (btnSettingsDisconnect) btnSettingsDisconnect.style.display = "inline-flex";
                if (btnSync) btnSync.classList.add("primary");
                if (settingsEmail) settingsEmail.innerText = st.user_email ? `${st.user_email} (${st.url || "stock.itms.ug"})` : `Connected (${st.url || "stock.itms.ug"})`;
                if (modalBadge) { modalBadge.className = "badge badge-green"; modalBadge.innerText = "Connected"; }
                if (modalUser) modalUser.innerText = st.user_email || "Connected operator";
                if (modalDetail) modalDetail.innerText = `Session active on ${st.url || "stock.itms.ug"}.`;
                if (modalBtnDisconnect) modalBtnDisconnect.style.display = "inline-block";

                if (itmsCurrentSubview === "CONNECT") {
                    switchItmsSubview("ORDERS");
                }
            } else {
                if (badge) {
                    badge.className = st.expired ? "day-bar-pill badge-red" : "day-bar-pill badge-yellow";
                    const expiredEmailText = st.expired_email || st.user_email || "";
                    badge.innerText = st.expired
                        ? (expiredEmailText ? `ITMS expired · ${expiredEmailText}` : "ITMS sign-in expired")
                        : "ITMS not connected";
                    badge.title = st.expired
                        ? "ITMS session expired — click to sign in again"
                        : "ITMS not connected — click to sign in";
                }
                if (strip) strip.dataset.state = "disconnected";
                if (dot) dot.className = "c-dot bad";
                if (sessionBadge) sessionBadge.innerText = "Not connected to ITMS";
                const expiredEmail = st.expired_email || st.user_email || "";
                if (st.expired && expiredEmail) {
                    if (accountEmail) accountEmail.innerHTML = `Sign-in for <strong>${escapeHtml(expiredEmail)}</strong> has expired`;
                    if (accountDetails) accountDetails.innerText = "Sign in to ITMS again so your orders, kits and queued installs keep syncing.";
                    if (sessionBadge) sessionBadge.innerText = "ITMS sign-in expired";
                    if (signinStatus) signinStatus.dataset.state = "expired";
                    if (signinDot) signinDot.className = "c-dot bad";
                    if (signinTitle) signinTitle.innerHTML = `Sign-in for <strong>${escapeHtml(expiredEmail)}</strong> has expired`;
                    if (signinDetail) signinDetail.innerText = "Sign in to ITMS again so your orders, kits and queued installs keep syncing.";
                } else if (st.expired) {
                    if (accountEmail) accountEmail.innerText = "ITMS sign-in expired";
                    if (accountDetails) accountDetails.innerText = "Sign in to ITMS again so your orders, kits and queued installs keep syncing.";
                    if (sessionBadge) sessionBadge.innerText = "ITMS sign-in expired";
                    if (signinStatus) signinStatus.dataset.state = "expired";
                    if (signinDot) signinDot.className = "c-dot bad";
                    if (signinTitle) signinTitle.innerText = "ITMS sign-in expired";
                    if (signinDetail) signinDetail.innerText = "Sign in to ITMS again so your orders, kits and queued installs keep syncing.";
                } else {
                    if (accountEmail) accountEmail.innerText = "No account connected";
                    if (accountDetails) accountDetails.innerText = "Orders, archive and kits come from ITMS. Sign in to look them up and send installs.";
                    if (signinStatus) signinStatus.dataset.state = "disconnected";
                    if (signinDot) signinDot.className = "c-dot bad";
                    if (signinTitle) signinTitle.innerText = "Not connected to ITMS";
                    if (signinDetail) signinDetail.innerText = "Orders, archive and kits come from ITMS. Sign in to look them up and send installs.";
                }
                const emailInput = document.getElementById("itms-input-email");
                if (emailInput && !emailInput.value && expiredEmail) {
                    emailInput.value = expiredEmail;
                }
                if (btnDisconnectView) btnDisconnectView.style.display = "none";
                if (btnSettingsDisconnect) btnSettingsDisconnect.style.display = "none";
                if (btnSync) btnSync.classList.remove("primary");
                if (settingsEmail) {
                    settingsEmail.innerText = st.expired
                        ? (expiredEmail ? `Expired (${expiredEmail}). Sign in again to resume.` : "Session expired. Sign in again to resume.")
                        : "Not connected. Submissions in simulation mode.";
                }
                if (modalBadge) { modalBadge.className = "badge badge-yellow"; modalBadge.innerText = st.expired ? "Expired" : "Not connected"; }
                if (modalUser) modalUser.innerText = expiredEmail || "No account connected";
                if (modalDetail) modalDetail.innerText = st.expired ? "Session expired. Sign in again with your ITMS portal credentials." : "Connect your ITMS portal credentials.";
                if (modalBtnDisconnect) modalBtnDisconnect.style.display = "none";

                // Show inline sign-in form on initial load or when session becomes disconnected/expired.
                if ((!itmsAutoSubviewDone || wasConnected === "1") && itmsCurrentSubview !== "CONNECT") {
                    switchItmsSubview("CONNECT");
                }
            }
            itmsAutoSubviewDone = true;
            renderItmsLastSync(st);
            const btnAccount = document.getElementById("btn-sub-connect");
            if (btnAccount) btnAccount.innerText = st.authenticated ? "Change account" : "Sign in";

            if (data.active_bond) applyActiveBond(data.active_bond, { refresh: true });
        }
    } catch (err) {
        console.warn("ITMS status fetch error:", err);
    }
}

/**
 * The bond (warehouse) this person is working in. One place updates every bond label
 * (ITMS, Settings, shift and kit-sync dialogs, the ledger's bond choice) and, when the bond
 * actually changes, reloads every bond-scoped screen so nothing keeps showing the old bond.
 */
function applyActiveBond(bond, opts = {}) {
    if (!bond || !bond.code) return;
    const code = String(bond.code);
    const name = String(bond.name || bond.code);
    const previous = window.activeBond && window.activeBond.code;
    window.activeBond = { code: code, name: name };

    const setText = (id, text) => { const el = document.getElementById(id); if (el) el.textContent = text; };
    setText("itms-active-bond-badge", name === code ? code : `${name} (${code})`);
    setText("settings-bond-badge", `Active: ${code}`);
    setText("shift-modal-bond-badge", code);
    setText("sync-kits-wh-name", name);

    const sel = document.getElementById("itms-select-bond");
    if (sel && sel.value !== code) {
        if (![...sel.options].some(o => o.value === code)) {
            const opt = document.createElement("option");
            opt.value = code;
            opt.textContent = name === code ? code : `${name} (${code})`;
            sel.appendChild(opt);
        }
        sel.value = code;
    }
    const ledgerSel = document.getElementById("edit-ledger-bond");
    if (ledgerSel) {
        if (![...ledgerSel.options].some(o => o.value === name)) {
            const opt = document.createElement("option");
            opt.value = name;
            opt.textContent = name;
            ledgerSel.appendChild(opt);
        }
        ledgerSel.value = name;
    }

    window.dispatchEvent(new CustomEvent("activeBondChanged", { detail: window.activeBond }));
    if (opts.refresh && previous && previous !== code) refreshBondScopedViews();
}

/** Reload every screen whose data depends on the bond. */
function refreshBondScopedViews() {
    const calls = [
        () => typeof fetchStats === "function" && fetchStats(),
        () => typeof fetchPairs === "function" && fetchPairs(),
        () => typeof fetchItmsExplorerOrders === "function" && fetchItmsExplorerOrders(),
        () => typeof refreshStockTab === "function" && refreshStockTab(),
        () => typeof fetchReportTotals === "function" && fetchReportTotals(),
        () => typeof fetchBatchesList === "function" && fetchBatchesList(),
        () => typeof fetchHistoryEvents === "function" && fetchHistoryEvents(),
    ];
    calls.forEach(fn => { try { const r = fn(); if (r && typeof r.catch === "function") r.catch(err => console.warn("Bond refresh:", err)); } catch (err) { console.warn("Bond refresh:", err); } });
}
window.applyActiveBond = applyActiveBond;
window.refreshBondScopedViews = refreshBondScopedViews;

async function loadOperatingBonds(forceProbe = false) {
    if (forceProbe) {
        void fetchItmsStatus(true);
    }
    try {
        const res = await fetch("/api/itms/warehouses/");
        const data = await res.json();
        if (data.success && data.warehouses) {
            const sel = document.getElementById("itms-select-bond");
            if (sel) {
                sel.innerHTML = "";
                data.warehouses.forEach(w => {
                    const opt = document.createElement("option");
                    opt.value = w.code;
                    opt.innerText = `${w.name} (${w.code})`;
                    if (data.active_bond && data.active_bond.code === w.code) {
                        opt.selected = true;
                    }
                    sel.appendChild(opt);
                });
            }
            const ledgerSel = document.getElementById("edit-ledger-bond");
            if (ledgerSel && data.warehouses.length) {
                ledgerSel.innerHTML = "";
                data.warehouses.forEach(w => {
                    const opt = document.createElement("option");
                    opt.value = w.name || w.code;
                    opt.textContent = w.name || w.code;
                    ledgerSel.appendChild(opt);
                });
            }
            if (data.active_bond) applyActiveBond(data.active_bond, { refresh: true });
        }
    } catch (err) {
        console.warn("Failed to load operating warehouses:", err);
    }
}

async function onBondSelectionChanged() {
    const sel = document.getElementById("itms-select-bond");
    if (!sel) return;
    const code = sel.value;
    const opt = sel.options[sel.selectedIndex];
    const name = opt ? opt.text.replace(/\s*\([^)]*\)$/, "").trim() : "";

    try {
        const res = await fetch("/api/itms/warehouses/", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ code: code, name: name }),
        });
        const data = await res.json();
        if (data.success) {
            showToast(`Working bond set to ${code}.`, "info");
            if (data.active_bond) {
                applyActiveBond(data.active_bond, { refresh: true });
                if (typeof appendConsoleLog === "function") {
                    appendConsoleLog(`Now working in ${data.active_bond.name || data.active_bond.code} (${data.active_bond.code})`, "success");
                }
            }
        } else {
            showToast(data.error || "Could not switch the bond.", "error");
        }
    } catch (err) {
        showToast("Error switching the bond: " + err, "error");
    }
}

function openItmsModal() {
    openModal("modal-itms");
}

async function submitItmsConnect() {
    let email = "";
    let password = "";
    const modalEmail = document.getElementById("itms-connect-email");
    const modalPass = document.getElementById("itms-connect-password");
    if (modalEmail && modalPass && (modalEmail.value || modalPass.value)) {
        email = modalEmail.value.trim();
        password = modalPass.value.trim();
    } else {
        const inputEmail = document.getElementById("itms-input-email");
        const inputPass = document.getElementById("itms-input-password");
        if (inputEmail) email = inputEmail.value.trim();
        if (inputPass) password = inputPass.value.trim();
    }

    if (!email || !password) {
        showToast("Enter your ITMS username and password.", "error");
        return;
    }

    const selBond = document.getElementById("itms-select-bond");
    let bondCode = selBond ? selBond.value : "";
    let bondName = selBond && selBond.options[selBond.selectedIndex] ? selBond.options[selBond.selectedIndex].text.replace(/\s*\([^)]*\)$/, "").trim() : "";

    const btnModal = document.getElementById("btn-itms-connect");
    const btnPane = document.getElementById("btn-submit-itms-connect");
    if (btnModal) { btnModal.disabled = true; btnModal.innerText = "Connecting..."; }
    if (btnPane) { btnPane.disabled = true; btnPane.innerText = "Signing in…"; }

    try {
        const res = await fetch("/api/itms/connect/", {
            method: "POST",
            headers: { "Content-Type": "application/x-www-form-urlencoded" },
            body: `email=${encodeURIComponent(email)}&password=${encodeURIComponent(password)}&bond_code=${encodeURIComponent(bondCode)}&bond_name=${encodeURIComponent(bondName)}`,
        });
        const data = await res.json();
        if (data.success) {
            showToast(data.message || "Connected to ITMS.", "success");
            if (typeof appendConsoleLog === "function") appendConsoleLog(`ITMS session authenticated as '${email}' for ${bondCode}.`, "success");
            if (modalPass) modalPass.value = "";
            const inputPass = document.getElementById("itms-input-password");
            if (inputPass) inputPass.value = "";
            closeModal("modal-itms");
            fetchItmsStatus(true);
            if (typeof switchItmsSubview === "function") switchItmsSubview("ORDERS");
        } else {
            showToast(data.message || data.error || "ITMS sign-in failed.", "error");
            if (typeof appendConsoleLog === "function") appendConsoleLog(`ITMS login failed: ${data.error || data.message}`, "error");
        }
    } catch (err) {
        showToast("Connection error: " + err, "error");
    } finally {
        if (btnModal) { btnModal.disabled = false; btnModal.innerText = "Connect Account"; }
        if (btnPane) { btnPane.disabled = false; btnPane.innerText = "Connect and sign in"; }
    }
}

async function submitItmsCredentials() {
    return submitItmsConnect();
}

async function disconnectItms() {
    if (!confirm("Disconnect this ITMS account? Orders stop loading until someone signs in again.")) return;
    try {
        const res = await fetch("/api/itms/disconnect/", { method: "POST" });
        const data = await res.json();
        if (data.success) {
            showToast("Disconnected from ITMS.", "info");
            if (typeof appendConsoleLog === "function") appendConsoleLog("Disconnected from ITMS WebApp session.", "warning");
            fetchItmsStatus(true);
            switchItmsSubview("CONNECT");
        }
    } catch (err) {
        showToast("Error disconnecting: " + err, "error");
    }
}

var itmsCurrentSubview = "ORDERS";
var itmsExplorerSource = "live";
var itmsExplorerOrders = [];
var itmsExplorerPage = 1;
var itmsExplorerSearch = "";
var selectedItmsOrder = null;

const ITMS_ORDER_HEAD = `<tr>
    <th scope="col">Order</th>
    <th scope="col">Plate</th>
    <th scope="col" class="hide-mobile">VIN</th>
    <th scope="col">Stage</th>
    <th scope="col" class="hide-mobile itms-col-wh">Warehouse</th>
    <th scope="col" class="hide-mobile">Officer</th>
    <th scope="col" class="hide-mobile">Date</th>
</tr>`;

const ITMS_KIT_HEAD = `<tr>
    <th scope="col">Kit</th>
    <th scope="col">Plate</th>
    <th scope="col" class="hide-mobile">Front plate</th>
    <th scope="col" class="hide-mobile">Rear plate</th>
    <th scope="col" class="hide-mobile">Front tracker</th>
    <th scope="col" class="hide-mobile">Rear tracker</th>
    <th scope="col" class="hide-mobile">GPS tracker</th>
    <th scope="col" class="hide-mobile itms-col-wh">Warehouse</th>
    <th scope="col">Status</th>
    <th scope="col" class="hide-mobile">Created</th>
</tr>`;

function itmsColCount() {
    return (itmsCurrentSubview === "KITS") ? 10 : 7;
}

function itmsMessageRow(text, isProblem = false) {
    return `<tr><td colspan="${itmsColCount()}" class="itms-empty${isProblem ? " is-bad" : ""}">${text}</td></tr>`;
}

function switchItmsSubview(subview) {
    itmsCurrentSubview = subview;
    itmsAutoSubviewDone = true;

    const pane = document.getElementById("pane-itms");
    if (pane) pane.dataset.subview = subview;

    const btnConnect = document.getElementById("btn-sub-connect");
    const btnOrders = document.getElementById("btn-sub-orders");
    const btnArchive = document.getElementById("btn-sub-archive");
    const btnKits = document.getElementById("btn-sub-kits");
    const viewConnect = document.getElementById("itms-view-connect");
    const viewOrders = document.getElementById("itms-view-orders");
    const thead = document.getElementById("itms-explorer-thead");

    if (btnConnect) {
        btnConnect.classList.toggle("active", subview === "CONNECT");
        btnConnect.setAttribute("aria-expanded", subview === "CONNECT" ? "true" : "false");
    }
    [[btnOrders, "ORDERS"], [btnArchive, "ARCHIVE"], [btnKits, "KITS"]].forEach(([btn, name]) => {
        if (!btn) return;
        btn.classList.toggle("active", subview === name);
        btn.setAttribute("aria-selected", subview === name ? "true" : "false");
    });

    if (thead) {
        thead.innerHTML = (subview === "KITS") ? ITMS_KIT_HEAD : ITMS_ORDER_HEAD;
    }

    if (subview === "CONNECT") {
        if (viewConnect) viewConnect.classList.add("active");
        if (viewOrders) viewOrders.classList.remove("active");
        const email = document.getElementById("itms-input-email");
        if (email && email.offsetParent && window.innerWidth > 900) email.focus();
    } else {
        if (viewConnect) viewConnect.classList.remove("active");
        if (viewOrders) viewOrders.classList.add("active");
        itmsExplorerPage = 1;
        fetchItmsExplorerOrders();
    }
}

function setItmsExplorerSource(src) {
    itmsExplorerSource = "live";
    itmsExplorerPage = 1;
    fetchItmsExplorerOrders();
}

function doItmsExplorerSearch() {
    const input = document.getElementById("itms-explorer-search");
    itmsExplorerSearch = input.value.trim();
    itmsExplorerPage = 1;
    if (itmsCurrentSubview === "CONNECT") {
        switchItmsSubview("ORDERS");
        return;
    }
    fetchItmsExplorerOrders();
}

function clearItmsExplorerSearch() {
    const input = document.getElementById("itms-explorer-search");
    input.value = "";
    itmsExplorerSearch = "";
    itmsExplorerPage = 1;
    if (itmsCurrentSubview === "CONNECT") return;
    fetchItmsExplorerOrders();
}

function changeItmsExplorerPage(delta) {
    itmsExplorerPage = Math.max(1, itmsExplorerPage + delta);
    fetchItmsExplorerOrders();
}

async function fetchItmsExplorerOrders() {
    itmsExplorerSource = "live";
    let tabName = "active";
    if (itmsCurrentSubview === "KITS") {
        tabName = "kits";
    } else if (itmsCurrentSubview === "ARCHIVE") {
        tabName = "archive";
    }

    const tbody = document.getElementById("itms-explorer-tbody");
    const labelKind = (tabName === "kits") ? "kits" : (tabName === "archive" ? "archive records" : "active orders");
    tbody.innerHTML = itmsMessageRow(`Loading ${labelKind} from ITMS…`);

    const sourceTag = document.getElementById("itms-explorer-source-tag");
    if (sourceTag) sourceTag.innerText = "Live ITMS";

    try {
        const url = `/api/itms/orders/?tab=${encodeURIComponent(tabName)}&source=live&page=${itmsExplorerPage}&search=${encodeURIComponent(itmsExplorerSearch)}`;
        const res = await fetch(url);
        const data = await res.json();

        if (data.success) {
            itmsExplorerOrders = data.orders || data.kits || [];
            renderItmsOrdersTable(itmsExplorerOrders);

            setText("itms-explorer-summary", data.summary || `${itmsExplorerOrders.length} ${itmsExplorerOrders.length === 1 ? "record" : "records"} on this page`);
            setText("itms-explorer-page-label", `Page ${itmsExplorerPage}${data.total_pages ? " of " + data.total_pages : ""}`);
            document.getElementById("btn-explorer-prev").disabled = (itmsExplorerPage <= 1);
            document.getElementById("btn-explorer-next").disabled = !data.has_next_page;

            // Desktop: show the first record in the side panel straight away.
            if (itmsExplorerOrders.length > 0 && window.innerWidth > 900) {
                selectItmsOrder(itmsExplorerOrders[0], 0);
            }
        } else {
            itmsExplorerOrders = [];
            const notLinked = /NOT_LINKED|CONNECTION_REQUIRED|AUTHENTICATION/i.test(String(data.code || ""));
            tbody.innerHTML = notLinked
                ? itmsMessageRow("ITMS is not connected, so there is nothing to show yet. Sign in above to load orders.")
                : itmsMessageRow(escapeHtml(data.error || "Could not load records from ITMS."), true);
            setText("itms-explorer-summary", "Not loaded");
            document.getElementById("btn-explorer-prev").disabled = (itmsExplorerPage <= 1);
            document.getElementById("btn-explorer-next").disabled = true;
        }
    } catch (err) {
        tbody.innerHTML = itmsMessageRow(`Connection error: ${escapeHtml(String(err))}`, true);
        setText("itms-explorer-summary", "Not loaded");
    }
}

function itmsStageCell(status) {
    const low = String(status || "").toLowerCase();
    const done = low.includes("installed") || low.includes("archive");
    return `<span class="itms-stage"><span class="c-dot${done ? " good" : ""}" aria-hidden="true"></span>${escapeHtml(status)}</span>`;
}

function itmsPlateChip(value) {
    const v = String(value || "").trim();
    if (!v || v === "---" || v === ITMS_DASH) return `<span class="muted">${ITMS_DASH}</span>`;
    return `<span class="plate">${escapeHtml(v)}</span>`;
}

function renderItmsOrdersTable(items) {
    const tbody = document.getElementById("itms-explorer-tbody");
    if (!items || items.length === 0) {
        tbody.innerHTML = itmsMessageRow(itmsExplorerSearch
            ? `Nothing matches “${escapeHtml(itmsExplorerSearch)}”.`
            : (itmsCurrentSubview === "KITS" ? "No kits on ITMS for this bond." : (itmsCurrentSubview === "ARCHIVE" ? "No archive records yet." : "No active orders right now.")));
        return;
    }

    const rowAttrs = (idx) => `id="itms-row-${idx}" tabindex="0" onclick="selectItmsOrderAtIndex(${idx})" onkeydown="if(event.key==='Enter'){selectItmsOrderAtIndex(${idx})}"`;

    if (itmsCurrentSubview === "KITS") {
        tbody.innerHTML = items.map((k, idx) => {
            const dj = k.details_json || {};
            const kitCode = escapeHtml(k.kit_code || k.number || ITMS_DASH);
            const frontPlate = escapeHtml(k.front_plate || (dj.front_plate && dj.front_plate.serial_number) || ITMS_DASH);
            const rearPlate = escapeHtml(k.rear_plate || (dj.rear_plate && dj.rear_plate.serial_number) || ITMS_DASH);
            const frontTracker = escapeHtml(k.front_tracker || (dj.front_tracker && dj.front_tracker.serial_number) || ITMS_DASH);
            const rearTracker = escapeHtml(k.rear_tracker || (dj.rear_tracker && dj.rear_tracker.serial_number) || ITMS_DASH);
            const gps = escapeHtml(k.gps_tracker || (dj.gps_tracker && dj.gps_tracker.serial_number) || ITMS_DASH);
            const wh = escapeHtml(k.warehouse || ITMS_DASH);
            const created = escapeHtml(k.created_date || ITMS_DASH);

            return `<tr ${rowAttrs(idx)}>
                <td class="itms-strong">${kitCode}</td>
                <td>
                    ${itmsPlateChip(k.registration_number)}
                    <div class="itms-row-sub">Plates ${frontPlate} / ${rearPlate} · GPS ${gps}</div>
                </td>
                <td class="hide-mobile">${frontPlate}</td>
                <td class="hide-mobile">${rearPlate}</td>
                <td class="hide-mobile">${frontTracker}</td>
                <td class="hide-mobile">${rearTracker}</td>
                <td class="hide-mobile">${gps}</td>
                <td class="hide-mobile itms-col-wh">${wh}</td>
                <td>${itmsStageCell(k.status || "New")}</td>
                <td class="hide-mobile muted">${created}</td>
            </tr>`;
        }).join("");
        return;
    }

    tbody.innerHTML = items.map((o, idx) => {
        const orderNum = escapeHtml(o.order_number || ITMS_DASH);
        const vin = escapeHtml(o.vin || ITMS_DASH);
        const wh = escapeHtml(o.warehouse || o.warehouse_name || ITMS_DASH);
        const officer = escapeHtml(o.officer || o.installation_officer || ITMS_DASH);
        const date = escapeHtml(o.installation_date || ITMS_DASH);
        const hasPhoto = Boolean(o.has_photos || (o.photos && o.photos.length > 0));
        const photoMark = hasPhoto ? `<span class="itms-photo-mark" title="Photos on ITMS">${icon("camera")}<span class="sr-only">Photos on ITMS</span></span>` : "";

        const hw = o.hardware || {};
        const gpsId = escapeHtml(o.gps_tracker_id || hw.gps_tracker_id || (o.gps_tracker && o.gps_tracker.serial_number) || "");
        const fbId = escapeHtml(o.front_beacon_id || hw.front_beacon_id || (o.front_beacon && o.front_beacon.serial_number) || "");
        const rbId = escapeHtml(o.rear_beacon_id || hw.rear_beacon_id || (o.rear_beacon && o.rear_beacon.serial_number) || "");
        const fpId = escapeHtml(o.front_plate_serial || hw.front_plate_serial || (o.front_plate && o.front_plate.serial_number) || "");
        const rpId = escapeHtml(o.rear_plate_serial || hw.rear_plate_serial || (o.rear_plate && o.rear_plate.serial_number) || "");
        const sub = [
            o.vin ? `VIN ${vin}` : "",
            gpsId ? `GPS ${gpsId}` : "",
            (fbId || rbId) ? `Beacon ${fbId || rbId}` : "",
            (fpId || rpId) ? `Plates ${fpId || ITMS_DASH} / ${rpId || ITMS_DASH}` : "",
        ].filter(Boolean).join(" · ");

        return `<tr ${rowAttrs(idx)}>
            <td class="itms-strong">${orderNum}</td>
            <td>
                <span class="itms-plate-cell">${itmsPlateChip(o.registration_number)}${photoMark}</span>
                ${sub ? `<div class="itms-row-sub">${sub}</div>` : ""}
            </td>
            <td class="hide-mobile">${vin}</td>
            <td>${itmsStageCell(o.order_status || o.status || "Pending")}</td>
            <td class="hide-mobile itms-col-wh">${wh}</td>
            <td class="hide-mobile">${officer}</td>
            <td class="hide-mobile muted">${date}</td>
        </tr>`;
    }).join("");
}

function renderItmsPhotoCards(photos, isKit = false) {
    if (!photos || photos.length === 0) {
        return `<p class="muted itms-photos-empty">${isKit
            ? "Kits have no photos. Photos are added when the kit is fitted to a vehicle."
            : "No photos on ITMS for this order yet."}</p>`;
    }

    return photos.map(p => {
        const lbl = escapeHtml(p.label || (p.orientation === "FRONT" ? "Front plate" : "Rear plate"));
        const url = escapeHtml(p.url || "");
        const open = `if(typeof openLightbox==='function'){openLightbox('${url}')}else{window.open('${url}','_blank')}`;
        return `<figure class="itms-photo">
            <button type="button" class="itms-photo-thumb" onclick="${open}" title="Enlarge">
                <img src="${url}" alt="${lbl}" loading="lazy" onerror="previewUnavailableFallback(this)">
            </button>
            <figcaption>
                <span>${lbl}</span>
                <a href="${url}" target="_blank" rel="noopener noreferrer">Open ${icon("external")}</a>
            </figcaption>
        </figure>`;
    }).join("");
}

function itmsVal(v) {
    if (v === undefined || v === null) return ITMS_DASH;
    const s = String(v).trim();
    return (!s || s === "---") ? ITMS_DASH : s;
}

/** One titled block of label/value rows. Values are escaped here. */
function itmsDetailBlock(title, rows) {
    return `<section class="itms-dl-block">
        <h3>${escapeHtml(title)}</h3>
        <dl class="itms-dl">
            ${rows.map(([label, value, cls]) => `<dt>${escapeHtml(label)}</dt><dd${cls ? ` class="${cls}"` : ""}>${escapeHtml(itmsVal(value))}</dd>`).join("")}
        </dl>
    </section>`;
}

function renderItmsDetailsHtml(order, isKit, isArchive) {
    if (!order) {
        return `<p class="muted itms-insp-hint">Pick a record to see its details.</p>`;
    }

    const obj = (v) => (v && typeof v === "object") ? v : {};
    const dj = order.details_json || {};

    // Installation kit (as on https://stock.itms.ug/installation-kit/<uuid>/main/information)
    if (isKit) {
        const infoWh = order.warehouse || order.warehouse_name || "";
        const part = (key, articleKey, fallbackSerialKey) => {
            const raw = order[key] || dj[key] || {};
            const o = obj(raw);
            return {
                article: order[articleKey] || o.article_name || "",
                serial: (typeof raw === "object" ? o.serial_number : raw) || (fallbackSerialKey ? order[fallbackSerialKey] : "") || "",
                reg: o.registration_number || order.registration_number || "",
                mac: o.mac_address || "",
                wh: o.current_warehouse || o.warehouse || infoWh,
            };
        };
        const fp = part("front_plate", "front_plate_article");
        const rp = part("rear_plate", "rear_plate_article");
        const gps = part("gps_tracker", "gps_article");
        const sim = part("sim_card", "sim_article", "sim_serial");
        sim.mac = order.sim_mac || sim.mac;
        const ft = part("front_tracker", "front_tracker_article");
        ft.mac = order.front_tracker_mac || ft.mac;
        const rt = part("rear_tracker", "rear_tracker_article");
        rt.mac = order.rear_tracker_mac || rt.mac;

        const plateRows = (p) => [["Article", p.article], ["Serial number", p.serial, "tnum"], ["Registration", p.reg], ["Warehouse", p.wh]];
        const deviceRows = (p) => [["Article", p.article], ["Serial number", p.serial, "tnum"], ["MAC address", p.mac, "tnum"], ["Warehouse", p.wh]];

        return [
            itmsDetailBlock("Kit", [
                ["Registration", order.registration_number || order.kit_code],
                ["Status", order.status || order.order_status || "New"],
                ["Created by", order.created_by_user || dj.created_by_user],
                ["Created", order.created_date || order.installation_date],
                ["Warehouse", infoWh],
            ]),
            itmsDetailBlock("Front plate", plateRows(fp)),
            itmsDetailBlock("Rear plate", plateRows(rp)),
            itmsDetailBlock("GPS tracker", deviceRows(gps)),
            itmsDetailBlock("SIM card", deviceRows(sim)),
            itmsDetailBlock("Front tracker", deviceRows(ft)),
            itmsDetailBlock("Rear tracker", deviceRows(rt)),
        ].join("");
    }

    const hw = order.hardware || (order.order_details && order.order_details.hardware) || {};
    const serial = (key) => obj(order[key]).serial_number || "";

    // Completed archive record
    if (isArchive) {
        const reg = order.registration_number || "";
        const plateStr = (key, typeKey, serialKey) => {
            const article = obj(order[key]).article_name || hw[typeKey] || "";
            const s = serial(key) || hw[serialKey] || order[serialKey] || (typeof order[key] === "string" ? order[key] : "") || "";
            return [article, s ? `(${s})` : "", reg ? `(${reg})` : ""].filter(Boolean).join(" ");
        };
        return [
            itmsDetailBlock("Fitted", [
                ["Fitted by", order.installation_officer || order.installed_by || order.officer],
                ["Warehouse", order.warehouse_name || order.warehouse],
                ["VIN", order.vin, "tnum"],
            ]),
            itmsDetailBlock("Parts", [
                ["Front plate", plateStr("front_plate", "front_plate_type", "front_plate_serial")],
                ["Rear plate", plateStr("rear_plate", "rear_plate_type", "rear_plate_serial")],
                ["GPS tracker", serial("gps_tracker") || hw.gps_tracker_id || order.gps_tracker_id || (typeof order.gps_tracker === "string" ? order.gps_tracker : ""), "tnum"],
                ["Front beacon", serial("front_beacon") || hw.front_beacon_id || order.front_beacon_id || (typeof order.front_tracker === "string" ? order.front_tracker : ""), "tnum"],
                ["Rear beacon", serial("rear_beacon") || hw.rear_beacon_id || order.rear_beacon_id || (typeof order.rear_tracker === "string" ? order.rear_tracker : ""), "tnum"],
            ]),
        ].join("");
    }

    // Active order
    return [
        itmsDetailBlock("Vehicle", [
            ["VIN", order.vin, "tnum"],
            ["Old plate", order.old_registration_number || dj["Old plate number"]],
            ["Registration", order.registration_number],
            ["Front plate", serial("front_plate") || hw.front_plate_serial || order.front_plate_serial, "tnum"],
            ["Rear plate", serial("rear_plate") || hw.rear_plate_serial || order.rear_plate_serial, "tnum"],
        ]),
        itmsDetailBlock("Trackers", [
            ["GPS tracker", serial("gps_tracker") || hw.gps_tracker_id || order.gps_tracker_id, "tnum"],
            ["Front beacon", serial("front_beacon") || hw.front_beacon_id || order.front_beacon_id, "tnum"],
            ["Rear beacon", serial("rear_beacon") || hw.rear_beacon_id || order.rear_beacon_id, "tnum"],
        ]),
    ].join("");
}

function updateItmsModalFlagButton(order, isKit) {
    const flagBtn = document.getElementById("btn-modal-itms-flag");
    if (!flagBtn) return;
    const details = (order && order.order_details) || {};
    const kitMode = Boolean(isKit || (order && order.is_kit) || details.is_kit);
    const targetId = details.id || (order && order.id) || (kitMode ? (order && (order.kit_code || order.kit_uuid)) : (order && order.order_number)) || "";
    const label = (order && (order.registration_number || order.kit_code || order.order_number)) || details.registration_number || "";
    if (targetId && typeof window.openFlagModal === "function") {
        flagBtn.style.display = "inline-flex";
        flagBtn.onclick = () => {
            window.openFlagModal(kitMode ? "KIT" : "ORDER", targetId, label);
        };
    } else {
        flagBtn.style.display = "none";
        flagBtn.onclick = null;
    }
}

function openItmsOrderDetailsModal(order) {
    if (!order) return;
    const isKit = (itmsCurrentSubview === "KITS" || (order.kit_code && !order.vin));
    const isArchive = (itmsCurrentSubview === "ARCHIVE" || Boolean(order.is_archived));

    setText("itms-modal-insp-title", isKit ? "Kit on ITMS" : (isArchive ? "Archive record" : "Order details"));
    const stBadge = document.getElementById("itms-modal-insp-status-badge");
    const status = order.order_status || order.status || "Pending";
    if (stBadge) {
        stBadge.innerText = status;
        let badgeClass = "badge-yellow";
        const stLow = status.toLowerCase();
        if (stLow.includes("installed") || stLow.includes("archive")) {
            badgeClass = "badge-green";
        } else if (stLow.includes("new")) {
            badgeClass = "badge-blue";
        }
        stBadge.className = "badge " + badgeClass;
    }

    setText("itms-modal-insp-plate", order.registration_number || order.kit_code || ITMS_DASH);
    setText("itms-modal-insp-order", isKit ? ("Kit " + (order.kit_code || "")) : ("Order " + (order.order_number || "")));
    setText("itms-modal-insp-wh", order.warehouse || order.warehouse_name || ITMS_DASH);
    setText("itms-modal-insp-date", order.installation_date || order.created_date || ITMS_DASH);

    const modalDetailsCont = document.getElementById("itms-modal-insp-details-container");
    if (modalDetailsCont) {
        modalDetailsCont.innerHTML = renderItmsDetailsHtml(order, isKit, isArchive);
    }

    const modalPhotosSec = document.getElementById("itms-modal-insp-photos-section");
    const modalPhotosGrid = document.getElementById("itms-modal-insp-photos-grid");
    if (modalPhotosSec) {
        modalPhotosSec.style.display = isKit ? "none" : "block";
    }
    if (modalPhotosGrid && !isKit) {
        const photos = (order.order_details && order.order_details.photos) || order.photos || [];
        if (photos.length > 0) {
            modalPhotosGrid.innerHTML = renderItmsPhotoCards(photos, isKit);
        } else if (order.is_loading_details) {
            modalPhotosGrid.innerHTML = `<p class="muted itms-photos-empty">Loading photos from ITMS…</p>`;
        } else {
            modalPhotosGrid.innerHTML = renderItmsPhotoCards([], isKit);
        }
    }

    const qBtn = document.getElementById("btn-modal-itms-jump-queue");
    if (qBtn) {
        const matched = order.matched_pair || (order.order_details && order.order_details.matched_pair);
        if (matched) {
            qBtn.style.display = "inline-flex";
            qBtn.onclick = () => {
                closeModal("modal-itms-order-details");
                switchNavTab(4);
                if (typeof selectPair === "function") selectPair(matched.id);
            };
        } else {
            qBtn.style.display = "none";
        }
    }

    const kitLink = document.getElementById("link-modal-itms-kit-web");
    if (kitLink) {
        const detailUrl = order.detail_url || (order.kit_uuid ? `https://stock.itms.ug/installation-kit/${order.kit_uuid}/main/information` : "");
        if (isKit && detailUrl) {
            kitLink.style.display = "inline-flex";
            kitLink.href = detailUrl;
        } else {
            kitLink.style.display = "none";
        }
    }

    const modalQuickInstallBtn = document.getElementById("btn-modal-itms-quick-install");
    if (modalQuickInstallBtn) {
        if (!isKit && !isArchive && order && order.order_number) {
            modalQuickInstallBtn.style.display = "inline-flex";
            const qNote = document.getElementById("itms-modal-quick-note"); if (qNote) qNote.style.display = "";
            modalQuickInstallBtn.onclick = () => {
                closeModal("modal-itms-order-details");
                if (typeof window.openOrderInstallModal === "function") {
                    window.openOrderInstallModal(order.order_number);
                }
            };
        } else {
            modalQuickInstallBtn.style.display = "none";
            const qNote = document.getElementById("itms-modal-quick-note"); if (qNote) qNote.style.display = "none";
        }
    }

    updateItmsModalFlagButton(order, isKit);

    openModal("modal-itms-order-details");
}

function openCurrentOrderInModal() {
    if (selectedItmsOrder) {
        openItmsOrderDetailsModal(selectedItmsOrder);
    } else if (itmsExplorerOrders && itmsExplorerOrders.length > 0) {
        openItmsOrderDetailsModal(itmsExplorerOrders[0]);
    } else {
        if (typeof showToast === "function") showToast("Pick an order in the list first.", "info");
    }
}

/** Row click: show the record in the side panel (below the list on a phone). */
function selectItmsOrderAtIndex(idx) {
    if (itmsExplorerOrders && itmsExplorerOrders[idx]) {
        const order = itmsExplorerOrders[idx];
        selectItmsOrder(order, idx);
        // As in the old version: tapping a record opens its details in a pop-up.
        openItmsOrderDetailsModal(order);
    }
}

function openItmsMobileInspector() {
    if (selectedItmsOrder) {
        openItmsOrderDetailsModal(selectedItmsOrder);
    }
}

function closeItmsMobileInspector() {
    closeModal("modal-itms-order-details");
}

async function selectItmsOrder(order, idx) {
    if (!order) return;
    selectedItmsOrder = order;

    const rows = document.querySelectorAll("#itms-explorer-tbody tr");
    rows.forEach(r => r.classList.remove("selected"));
    if (typeof idx === "number") {
        const selRow = document.getElementById(`itms-row-${idx}`);
        if (selRow) selRow.classList.add("selected");
    }

    const kitBanner = document.getElementById("itms-insp-kit-banner");
    const linkKitWeb = document.getElementById("link-itms-kit-web");
    const qBanner = document.getElementById("itms-insp-queue-banner");
    const photosSec = document.getElementById("itms-insp-photos-section");
    const photosGrid = document.getElementById("itms-insp-photos-grid");
    const modalPhotosGrid = document.getElementById("itms-modal-insp-photos-grid");

    const isKit = (itmsCurrentSubview === "KITS" || (order.kit_code && !order.vin));
    const isArchive = (itmsCurrentSubview === "ARCHIVE" || Boolean(order.is_archived));

    // Inspector header
    const plateText = order.registration_number || order.kit_code || "";
    const plateEl = document.getElementById("itms-insp-plate");
    if (plateEl) {
        plateEl.textContent = plateText || ITMS_DASH;
        plateEl.classList.toggle("is-empty", !plateText);
    }
    setText("itms-insp-order", isKit
        ? `Kit ${order.kit_code || ""}`.trim()
        : `Order ${order.order_number || ""}`.trim());

    const inspDetailsCont = document.getElementById("itms-insp-details-container");
    if (inspDetailsCont) {
        inspDetailsCont.innerHTML = renderItmsDetailsHtml(order, isKit, isArchive);
    }

    const loadingHtml = `<p class="muted itms-photos-empty">Loading photos and details from ITMS…</p>`;

    if (isKit) {
        if (photosSec) photosSec.style.display = "none";
        if (photosGrid) photosGrid.innerHTML = renderItmsPhotoCards([], true);
        if (modalPhotosGrid) modalPhotosGrid.innerHTML = renderItmsPhotoCards([], true);
        if (qBanner) qBanner.style.display = "none";

        const quickInstallBtn = document.getElementById("btn-itms-insp-quick-install");
        if (quickInstallBtn) quickInstallBtn.style.display = "none";

        if (kitBanner && linkKitWeb) {
            const detailUrl = order.detail_url || (order.kit_uuid ? `https://stock.itms.ug/installation-kit/${order.kit_uuid}/main/information` : "");
            if (detailUrl) {
                kitBanner.style.display = "flex";
                linkKitWeb.href = detailUrl;
                linkKitWeb.style.display = "inline-flex";
            } else {
                kitBanner.style.display = "none";
                linkKitWeb.style.display = "none";
            }
        }
    } else {
        if (kitBanner) kitBanner.style.display = "none";
        if (photosSec) photosSec.style.display = "block";

        const quickInstallBtn = document.getElementById("btn-itms-insp-quick-install");
        if (quickInstallBtn) {
            quickInstallBtn.style.display = (!isArchive && order.order_number) ? "inline-flex" : "none";
        }

        const existingPhotos = (order.order_details && order.order_details.photos) || order.photos || [];
        if (existingPhotos.length > 0) {
            if (photosGrid) photosGrid.innerHTML = renderItmsPhotoCards(existingPhotos, false);
            if (modalPhotosGrid) modalPhotosGrid.innerHTML = renderItmsPhotoCards(existingPhotos, false);
        } else {
            if (photosGrid) photosGrid.innerHTML = loadingHtml;
            if (modalPhotosGrid) modalPhotosGrid.innerHTML = loadingHtml;
        }
    }

    order.is_loading_details = true;

    try {
        const ident = order.order_number || order.kit_code || order.kit_uuid || order.registration_number || "";
        const res = await fetch(`/api/itms/orders/${encodeURIComponent(ident)}/?live=1`);
        const data = await res.json();
        order.is_loading_details = false;
        if (selectedItmsOrder !== order) return; // another record was picked meanwhile
        if (data.success && data.order) {
            const o = data.order;
            if (o.id && !order.id) order.id = o.id;
            if (data.is_kit !== undefined) order.is_kit = Boolean(data.is_kit);
            order.order_details = o;
            order.photos = o.photos || [];
            order.hardware = o.hardware || {};
            order.matched_pair = o.matched_pair || null;
            if (o.front_plate) order.front_plate = o.front_plate;
            if (o.rear_plate) order.rear_plate = o.rear_plate;
            if (o.gps_tracker) order.gps_tracker = o.gps_tracker;
            if (o.sim_card) order.sim_card = o.sim_card;
            if (o.front_tracker) order.front_tracker = o.front_tracker;
            if (o.rear_tracker) order.rear_tracker = o.rear_tracker;
            if (o.created_by_user) order.created_by_user = o.created_by_user;
            if (o.old_registration_number) order.old_registration_number = o.old_registration_number;

            const inspCont = document.getElementById("itms-insp-details-container");
            if (inspCont) inspCont.innerHTML = renderItmsDetailsHtml(order, isKit, isArchive);

            const modalCont = document.getElementById("itms-modal-insp-details-container");
            if (modalCont) modalCont.innerHTML = renderItmsDetailsHtml(order, isKit, isArchive);

            updateItmsModalFlagButton(order, isKit || Boolean(data.is_kit));

            if (!isKit) {
                const photoCardsHtml = renderItmsPhotoCards(o.photos || [], false);
                if (photosGrid) photosGrid.innerHTML = photoCardsHtml;
                if (modalPhotosGrid) modalPhotosGrid.innerHTML = photoCardsHtml;
            }

            const qBtn = document.getElementById("btn-itms-jump-queue");
            if (o.matched_pair && qBanner && qBtn) {
                qBanner.style.display = "flex";
                qBtn.onclick = () => {
                    switchNavTab(4);
                    selectPair(o.matched_pair.id);
                };
            } else if (qBanner) {
                qBanner.style.display = "none";
            }

            const modalQBtn = document.getElementById("btn-modal-itms-jump-queue");
            if (modalQBtn) {
                if (o.matched_pair) {
                    modalQBtn.style.display = "inline-flex";
                    modalQBtn.onclick = () => {
                        closeModal("modal-itms-order-details");
                        switchNavTab(4);
                        if (typeof selectPair === "function") selectPair(o.matched_pair.id);
                    };
                } else {
                    modalQBtn.style.display = "none";
                }
            }
        } else if (!isKit) {
            const notLinked = /NOT_LINKED|CONNECTION_REQUIRED|AUTHENTICATION/i.test(String(data.code || ""));
            const errHtml = `<p class="muted itms-photos-empty">${notLinked ? "Photos load once ITMS is connected." : escapeHtml(data.error || "ITMS sent no photos or details for this order.")}</p>`;
            if (photosGrid && (!order.photos || order.photos.length === 0)) photosGrid.innerHTML = errHtml;
            if (modalPhotosGrid && (!order.photos || order.photos.length === 0)) modalPhotosGrid.innerHTML = errHtml;
        }
    } catch (err) {
        order.is_loading_details = false;
        console.warn("Error fetching order detail:", err);
        if (!isKit) {
            const errHtml = `<p class="itms-photos-empty bad">Could not load details: ${escapeHtml(String(err))}</p>`;
            if (photosGrid && (!order.photos || order.photos.length === 0)) photosGrid.innerHTML = errHtml;
            if (modalPhotosGrid && (!order.photos || order.photos.length === 0)) modalPhotosGrid.innerHTML = errHtml;
        }
    }
}

function getCsrfToken() {
    return document.querySelector('meta[name="csrf-token"]')?.content
        || (document.cookie.split('; ').find(row => row.startsWith('csrftoken='))?.split('=')[1] || '')
        || (document.querySelector('[name=csrfmiddlewaretoken]')?.value || '');
}

/**
 * Reload session: re-checks the ITMS session and bonds, reloads the list and the picked record.
 */
async function refreshItmsTab() {
    const icon = document.getElementById("itms-refresh-icon");
    const btn = document.getElementById("btn-itms-central-refresh");
    if (icon) icon.classList.add("spin-animation");
    if (btn) btn.disabled = true;

    try {
        const p1 = (typeof fetchItmsStatus === "function") ? fetchItmsStatus(true) : Promise.resolve();
        const p2 = (typeof loadOperatingBonds === "function") ? loadOperatingBonds() : Promise.resolve();
        let p3 = Promise.resolve();
        if (itmsCurrentSubview !== "CONNECT") {
            p3 = fetchItmsExplorerOrders();
        }
        await Promise.allSettled([p1, p2, p3]);

        if (selectedItmsOrder && itmsCurrentSubview !== "CONNECT" && typeof selectItmsOrder === "function") {
            selectItmsOrder(selectedItmsOrder);
        }
        if (typeof showToast === "function") {
            showToast("ITMS session and records reloaded.", "info");
        }
    } catch (err) {
        console.warn("Error refreshing ITMS tab:", err);
    } finally {
        if (icon) icon.classList.remove("spin-animation");
        if (btn) btn.disabled = false;
    }
}

/**
 * One sync for the day's orders (active and archive) and the installation kits.
 */
async function syncItmsAll() {
    const btn = document.getElementById("btn-itms-sync-all");
    const icon = document.getElementById("itms-sync-icon");
    const text = document.getElementById("itms-sync-text");
    const origText = text ? text.innerText : "Sync orders, archive and kits";
    if (btn) btn.disabled = true;
    if (icon) icon.classList.add("spin-animation");
    if (text) text.innerText = "Syncing…";

    if (typeof appendConsoleLog === "function") {
        appendConsoleLog("Starting unified ITMS synchronization (orders, archive, and kits)...", "info");
    }
    if (typeof showToast === "function") {
        showToast("Syncing orders, archive and kits from ITMS…", "info");
    }

    try {
        const csrf = getCsrfToken();
        const targetDate = (window.activeShiftDateInfo && window.activeShiftDateInfo.suffix) ? window.activeShiftDateInfo.suffix : "";
        const bodyPayload = `tab=all&pages=25${targetDate ? '&target_date=' + encodeURIComponent(targetDate) : ''}`;
        const res = await fetch("/api/itms/orders/sync/now/", {
            method: "POST",
            headers: {
                "Content-Type": "application/x-www-form-urlencoded",
                "X-CSRFToken": csrf,
            },
            body: bodyPayload,
        });
        const data = await res.json();
        if (data.success) {
            const msg = data.message || "ITMS sync finished.";
            window.itmsLastSyncAt = new Date();
            renderItmsLastSync(null);
            if (typeof showToast === "function") showToast(msg, "success");
            if (typeof appendConsoleLog === "function") appendConsoleLog(msg, "success");
            if (typeof fetchStats === "function") fetchStats();
            if (typeof fetchReportTotals === "function") fetchReportTotals();
            await refreshItmsTab();
        } else {
            const err = data.error || data.message || "ITMS sync failed.";
            if (typeof showToast === "function") showToast(err, "error");
            if (typeof appendConsoleLog === "function") appendConsoleLog(`ITMS sync error: ${err}`, "error");
        }
    } catch (err) {
        if (typeof showToast === "function") showToast("Error during ITMS sync: " + err, "error");
    } finally {
        if (btn) btn.disabled = false;
        if (icon) icon.classList.remove("spin-animation");
        if (text) text.innerText = origText;
    }
}

async function syncItmsShiftOrders() {
    return syncItmsAll();
}

async function syncCurrentItmsPage() {
    return syncItmsAll();
}

async function autoSyncAllItmsKits() {
    return syncItmsAll();
}

document.addEventListener("DOMContentLoaded", () => {
    loadOperatingBonds();
});

// Explicit window attachment to guarantee availability across subviews
window.refreshItmsTab = refreshItmsTab;
window.syncItmsAll = syncItmsAll;
window.syncItmsShiftOrders = syncItmsAll;
window.syncCurrentItmsPage = syncItmsAll;
window.autoSyncAllItmsKits = syncItmsAll;
window.fetchItmsExplorerOrders = fetchItmsExplorerOrders;

window.openItmsOrderDetailsModal = openItmsOrderDetailsModal;
window.openCurrentOrderInModal = openCurrentOrderInModal;
window.openCurrentOrderInInstallModal = function () {
    if (selectedItmsOrder && selectedItmsOrder.order_number) {
        if (typeof window.openOrderInstallModal === "function") {
            window.openOrderInstallModal(selectedItmsOrder.order_number);
        }
    }
};
