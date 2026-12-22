/**
 * tab_stock.js
 * Frontend logic for the Stock & Bond Logistics Tab (Tab 8)
 * Mirrors the Textual TUI workflow, ergonomics, and live Kit Inspector.
 */

let currentStockMode = 'dispatch';
let currentStockDateSuffix = '';
let stagedMovements = [];
let lastReconData = null;
let cachedShiftDates = null;
let isSyncingStock = false;
let currentStockCategory = 'PSV';
let stockAddMovement = 'DISPATCH';

// Plain-language helpers for the redesign: no emoji, no ALL CAPS from the server.
const STOCK_SYMBOLS_RE = /[\u{1F000}-\u{1FAFF}\u{2190}-\u{21FF}\u{2300}-\u{23FF}\u{2460}-\u{27BF}\u{27F0}-\u{27FF}\u{2900}-\u{297F}\u{2B00}-\u{2BFF}\u{FE0F}\u{200D}]/gu;

function stockPlain(text) {
    if (text === null || text === undefined) return '';
    let t = String(text).replace(STOCK_SYMBOLS_RE, '').replace(/\s{2,}/g, ' ').trim();
    // Sentence-case shouty labels such as "NOT ON STOCK" or "ON LINE".
    const letters = t.replace(/[^A-Za-z]/g, '');
    if (letters.length > 2 && letters === letters.toUpperCase()) {
        t = t.charAt(0) + t.slice(1).toLowerCase();
    }
    return t;
}

function stockCatLabel(cat) {
    return cat === 'PMO' ? 'PMO yellow' : 'PSV white';
}

function stockPlateChip(plate, cat, extra = '') {
    const cls = ['plate'];
    if (cat === 'PMO') cls.push('pmo');
    if (extra) cls.push(extra);
    return `<span class="${cls.join(' ')}">${escapeHtml(plate || '')}</span>`;
}

function stockCanEdit() {
    return typeof hasCap === 'function' ? hasCap('stock.edit') : true;
}

function setStockFeedback(text, tone = '') {
    const el = document.getElementById('stock-feedback-alert');
    if (!el) return;
    el.textContent = stockPlain(text);
    el.dataset.tone = tone;
}

// CSRF token for stock POSTs (same lookup as the global fetch wrapper in base.html).
function getStockCsrfToken() {
    const meta = document.querySelector('meta[name="csrf-token"]');
    if (meta && meta.content) return meta.content;
    const row = document.cookie.split('; ').find(r => r.startsWith('csrftoken='));
    return row ? decodeURIComponent(row.split('=')[1]) : '';
}

function escapeHtml(str) {
    if (str === null || str === undefined) return "";
    return String(str)
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;")
        .replace(/'/g, "&#039;");
}

// -----------------------------------------------------------------------------
// DOM Ready & Event Listeners
// -----------------------------------------------------------------------------

document.addEventListener('DOMContentLoaded', () => {
    // Initial fetch for today
    void refreshStockLedger();

    // Universal scan input listener
    const scanInput = document.getElementById('stock-universal-scan');
    if (scanInput) {
        scanInput.addEventListener('keydown', (e) => {
            if (e.key === 'Enter') {
                e.preventDefault();
                const val = scanInput.value.trim();
                scanInput.value = '';
                if (val) {
                    void handleUniversalScan(val);
                }
            }
        });
    }

    // Add plates box: Ctrl+Enter runs the main action; the preview follows the text.
    const pasteArea = document.getElementById('stock-paste-area');
    if (pasteArea) {
        pasteArea.addEventListener('keydown', (e) => {
            if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
                e.preventDefault();
                void processStockPaste();
            }
        });
    }
    onPasteMovementTypeChange('DISPATCH', true);
    renderStockAddPreview();

    // Document-level keyboard shortcuts
    document.addEventListener('keydown', (e) => {
        const stockPane = document.getElementById('pane-stock');
        if (!stockPane || !stockPane.classList.contains('active')) return;

        const activeTag = document.activeElement ? document.activeElement.tagName : '';
        const isEditing = activeTag === 'INPUT' || activeTag === 'TEXTAREA' || activeTag === 'SELECT';

        // '/' shortcut always focuses the universal scan input
        if (e.key === '/') {
            if (!isEditing || document.activeElement !== scanInput) {
                e.preventDefault();
                if (currentStockMode !== 'ledger') toggleStockAddBox(true);
                if (scanInput) {
                    scanInput.focus();
                    scanInput.select();
                }
            }
            return;
        }

        // Escape blurs input or closes modals
        if (e.key === 'Escape') {
            if (document.getElementById('modal-edit-ledger')?.classList.contains('active')) {
                closeEditLedgerModal();
                return;
            }
            const listSearch = document.getElementById('stock-list-search');
            if (listSearch && document.activeElement === listSearch && listSearch.value) {
                clearStockListSearch();
                return;
            }
            if (isEditing) {
                document.activeElement.blur();
            }
            return;
        }

        // Hotkeys when not inside an input
        if (!isEditing) {
            if (e.key === '1') {
                e.preventDefault();
                setStockMode('dispatch');
            } else if (e.key === '2') {
                e.preventDefault();
                setStockMode('movements');
            } else if (e.key === '3') {
                e.preventDefault();
                setStockMode('audit');
            } else if (e.key === '4') {
                e.preventDefault();
                setStockMode('ledger');
            } else if (e.key === 'f' || e.key === 'F') {
                e.preventDefault();
                cycleStockMode();
            } else if (e.key === 'v' || e.key === 'V') {
                e.preventDefault();
                openStockPasteModal();
            } else if (e.key === 'e' || e.key === 'E') {
                e.preventDefault();
                if (currentStockMode === 'dispatch') {
                    exportDispatchCSV();
                } else if (currentStockMode === 'movements') {
                    exportMovementsCSV();
                } else if (currentStockMode === 'audit') {
                    exportAuditCSV();
                } else {
                    exportStockCSV();
                }
            } else if (e.key === 'o' || e.key === 'O') {
                e.preventDefault();
                openEditLedgerModal();
            } else if (e.key === 'r' || e.key === 'R') {
                e.preventDefault();
                void refreshStockTab();
            }
        }
    });
});

// -----------------------------------------------------------------------------
// Toast / Notification Helper
// -----------------------------------------------------------------------------

function notify(message, type = 'info') {
    message = String(message || '').replace(STOCK_SYMBOLS_RE, '').replace(/\s{2,}/g, ' ').trim();
    if (typeof showToast === 'function') {
        showToast(message, type);
    } else {
        console.log(`[${type.toUpperCase()}] ${message}`);
    }
}

// -----------------------------------------------------------------------------
// Mode Navigation & Switching
// -----------------------------------------------------------------------------

const STOCK_MODES = ['dispatch', 'movements', 'audit', 'ledger'];

function cycleStockMode() {
    const idx = STOCK_MODES.indexOf(currentStockMode);
    const nextIdx = (idx + 1) % STOCK_MODES.length;
    setStockMode(STOCK_MODES[nextIdx]);
}

function setStockMode(mode) {
    if (!STOCK_MODES.includes(mode)) mode = 'dispatch';
    currentStockMode = mode;
    const pane = document.getElementById('pane-stock');
    if (pane) pane.dataset.stockMode = mode;

    // Update Nav Buttons
    STOCK_MODES.forEach(m => {
        const btn = document.getElementById(`btn-mode-${m}`);
        if (btn) {
            btn.classList.toggle('active', m === mode);
            btn.setAttribute('aria-selected', m === mode ? 'true' : 'false');
        }
    });

    // Update Mode Containers
    STOCK_MODES.forEach(m => {
        const container = document.getElementById(`mode-${m}`);
        if (container) {
            if (m === mode) {
                container.style.display = 'flex';
                container.classList.add('active');
            } else {
                container.style.display = 'none';
                container.classList.remove('active');
            }
        }
    });

    // Each tab remembers whether its Add plates box was open.
    restoreStockAddBox(mode);

    // Keep the Add plates box on the matching movement.
    if (mode === 'dispatch' && stockAddMovement !== 'DISPATCH') {
        onPasteMovementTypeChange('DISPATCH', true);
    } else if (mode === 'audit' && stockAddMovement !== 'AUDIT') {
        onPasteMovementTypeChange('AUDIT', true);
    } else if (mode === 'movements' && STOCK_MOVEMENT_TYPES.indexOf(stockAddMovement) === -1) {
        onPasteMovementTypeChange(stockCanEdit() ? 'DELIVERY' : 'RETURN', true);
    }

    updateStockSearchCount();
}

// -----------------------------------------------------------------------------
// Add plates box (was the "Paste from Excel" dialog)
// -----------------------------------------------------------------------------

const STOCK_MOVEMENT_TYPES = ['DELIVERY', 'RETURN', 'TRANSFER_IN', 'TRANSFER_OUT'];

function stockModeForMovement(move) {
    if (move === 'DISPATCH') return 'dispatch';
    if (move === 'AUDIT') return 'audit';
    return 'movements';
}

function setStockCategory(cat) {
    currentStockCategory = cat === 'PMO' ? 'PMO' : 'PSV';
    const sel = document.getElementById('stock-category-select');
    if (sel) sel.value = currentStockCategory;
    document.querySelectorAll('#pane-stock .stock-cat').forEach(b => {
        b.setAttribute('aria-checked', b.dataset.cat === currentStockCategory ? 'true' : 'false');
    });
    renderStockAddPreview();
}

// Read plates from typed text, an Excel column or a WhatsApp list.
// Lines, commas, semicolons, tabs and wide gaps separate plates; one space stays inside a plate.
function parseStockPlates(raw) {
    const seen = new Set();
    const plates = [];
    const problems = [];
    let repeats = 0;
    String(raw || '')
        .split(/[\n\r,;\t]+|\s{2,}/)
        .map(p => p.trim().toUpperCase().replace(/\s+/g, ' '))
        .filter(Boolean)
        .forEach(p => {
            if (seen.has(p)) { repeats++; return; }
            seen.add(p);
            if (p.length > 3) plates.push(p);
            else problems.push(p);
        });
    return { plates, problems, repeats };
}

function stockLooksWrong(plate) {
    const compact = plate.replace(/[\s-]/g, '');
    return !/[0-9]/.test(compact) || !/[A-Z]/.test(compact) || compact.length > 10 || /[^A-Z0-9]/.test(compact);
}

function stockBlockedSet() {
    const d = lastNotOnStockData || {};
    const list = d.plates || d.blocked_plates || (d.items || []).map(i => i.plate) || [];
    return new Set(list.map(p => String(p || '').toUpperCase().replace(/\s+/g, ' ')));
}

function stockGoLabel(n) {
    const what = n === 1 ? '1 plate' : (n > 0 ? `${n} plates` : 'plates');
    switch (stockAddMovement) {
        case 'DELIVERY': return `Record delivery of ${what}`;
        case 'RETURN': return `Record ${what} back from the line`;
        case 'TRANSFER_IN': return `Record transfer in of ${what}`;
        case 'TRANSFER_OUT': return `Record transfer out of ${what}`;
        case 'AUDIT': return `Record count of ${what}`;
        default: return `Dispatch ${what} to the line`;
    }
}

function renderStockAddPreview() {
    const area = document.getElementById('stock-paste-area');
    const host = document.getElementById('stock-add-chips');
    const summary = document.getElementById('stock-add-summary');
    const go = document.getElementById('btn-process-stock-paste');
    const parsed = parseStockPlates(area ? area.value : '');
    const blocked = stockBlockedSet();

    let wrong = parsed.problems.length;
    let notOnStock = 0;
    if (host) {
        const chips = parsed.plates.map(p => {
            let bad = '';
            if (blocked.has(p)) { bad = 'bad'; notOnStock++; } else if (stockLooksWrong(p)) { bad = 'bad'; wrong++; }
            const cls = ['plate', 'stock-chip-plate'];
            if (currentStockCategory === 'PMO') cls.push('pmo');
            if (bad) cls.push('bad');
            return `<span class="${cls.join(' ')}">${escapeHtml(p)}<button type="button" aria-label="Remove ${escapeHtml(p)}" onclick="removeStockAddPlate(this)" data-plate="${escapeHtml(p)}">${typeof icon === 'function' ? icon('no') : 'x'}</button></span>`;
        });
        parsed.problems.forEach(p => {
            chips.push(`<span class="plate bad stock-chip-plate" title="Too short to be a plate">${escapeHtml(p)}<button type="button" aria-label="Remove ${escapeHtml(p)}" onclick="removeStockAddPlate(this)" data-plate="${escapeHtml(p)}">${typeof icon === 'function' ? icon('no') : 'x'}</button></span>`);
        });
        host.innerHTML = chips.join('');
    }

    if (summary) {
        const n = parsed.plates.length;
        if (!n && !parsed.problems.length) {
            summary.innerHTML = '';
        } else {
            const parts = [`<strong>${n === 1 ? '1 plate' : `${n} plates`} read.</strong>`];
            if (notOnStock) parts.push(`<span class="bad">${notOnStock} ${notOnStock === 1 ? 'is' : 'are'} not on stock.</span>`);
            if (wrong) parts.push(`<span class="bad">${wrong} ${wrong === 1 ? 'does' : 'do'} not look like a plate.</span>`);
            if (parsed.repeats) parts.push(`<span class="muted">${parsed.repeats} ${parsed.repeats === 1 ? 'was' : 'were'} pasted twice and counted once.</span>`);
            summary.innerHTML = parts.join(' ');
        }
    }
    if (go) go.textContent = stockGoLabel(parsed.plates.length);
}

function removeStockAddPlate(btn) {
    const target = btn && btn.dataset ? btn.dataset.plate : '';
    const area = document.getElementById('stock-paste-area');
    if (!area || !target) return;
    const parsed = parseStockPlates(area.value);
    area.value = parsed.plates.concat(parsed.problems).filter(p => p !== target).join('\n');
    renderStockAddPreview();
}

function clearStockAddBox() {
    const area = document.getElementById('stock-paste-area');
    if (area) area.value = '';
    stagedMovements = [];
    setTextSafe('lbl-movement-staged', '0 plates waiting');
    renderStockAddPreview();
    setStockFeedback('');
    if (area) area.focus();
}

// -----------------------------------------------------------------------------
// Universal Barcode / Plate Scanner
// -----------------------------------------------------------------------------

async function handleUniversalScan(rawVal) {
    const val = rawVal.trim().toUpperCase();
    if (!val) return;

    if (currentStockMode === 'dispatch') {
        await submitDispatch([val]);
    } else if (currentStockMode === 'movements') {
        // Deliveries, returns and transfers collect in the Add plates list; the main button records them.
        const area = document.getElementById('stock-paste-area');
        if (area) {
            area.value = (area.value.trim() ? area.value.trim() + '\n' : '') + val;
            renderStockAddPreview();
        } else {
            stageMovementsPlates([val]);
        }
        await inspectPlate(val);
    } else if (currentStockMode === 'audit') {
        await submitAudit([val]);
    } else {
        // Ledger mode - inspect plate
        await inspectPlate(val);
    }
}

// -----------------------------------------------------------------------------
// Persistent Live Kit Inspector (35% Column & Mobile Overlay)
// -----------------------------------------------------------------------------

function openStockMobileInspector() {
    const card = document.getElementById('stock-inspector-card');
    if (card) {
        card.classList.add('mobile-show');
        card.scrollTop = 0;
    }
}

function closeStockMobileInspector() {
    const card = document.getElementById('stock-inspector-card');
    if (card) {
        // Hides the sheet on phones and the side panel on wide screens; the lists take the room back.
        card.classList.remove('mobile-show', 'has-plate');
    }
}

function setStockPill(el, text, tone) {
    if (!el) return;
    el.style.display = 'inline-flex';
    el.textContent = stockPlain(text);
    el.className = `stock-pill${tone ? ' ' + tone : ''}`;
}

function stockToneFromBadge(cls) {
    const c = String(cls || '');
    if (/red|danger/.test(c)) return 'bad';
    if (/green|success/.test(c)) return 'good';
    return '';
}

function showStockInspectorShell(cleanPlate) {
    const hero = document.getElementById('ins-hero');
    const tags = document.getElementById('ins-tags');
    const desc = document.getElementById('ins-desc');
    const empty = document.getElementById('ins-empty');
    const card = document.getElementById('stock-inspector-card');
    if (card) card.classList.add('has-plate');
    if (hero) hero.hidden = false;
    if (tags) tags.hidden = false;
    if (desc) desc.hidden = false;
    if (empty) empty.hidden = true;
    const heroEl = document.getElementById('ins-plate');
    if (heroEl) heroEl.textContent = cleanPlate;
}

async function inspectPlate(plate, fallbackError = null, options = {}) {
    if (!plate) return;
    const cleanPlate = plate.trim().toUpperCase();

    // Auto-reveal on mobile devices
    openStockMobileInspector();
    showStockInspectorShell(cleanPlate);

    const heroEl = document.getElementById('ins-plate');
    const descEl = document.getElementById('ins-desc');
    if (descEl) descEl.textContent = 'Looking up this kit...';

    const statusBadge = document.getElementById('ins-status');
    const catBadge = document.getElementById('ins-cat-badge');
    const errorBox = document.getElementById('ins-error-box');
    const content = document.getElementById('inspector-content');
    const card = document.getElementById('stock-inspector-card');
    const flagBtn = document.getElementById('btn-ins-flag');
    if (flagBtn) {
        flagBtn.style.display = 'none';
        flagBtn.onclick = null;
    }

    try {
        const recordBlockedParam = (options && options.recordBlocked === false) ? '&record_blocked=0' : '';
        const url = `/api/stock/inspect/?plate=${encodeURIComponent(cleanPlate)}&date_suffix=${currentStockDateSuffix}${recordBlockedParam}`;
        const res = await fetch(url);
        const data = await res.json();

        if (data.success) {
            if (heroEl) {
                heroEl.textContent = data.plate || cleanPlate;
                heroEl.classList.toggle('pmo', data.category === 'PMO');
            }
            setStockPill(catBadge, stockCatLabel(data.category || 'PSV'), '');
            const st = data.stock_status || {};
            const isAlreadyInstalled = st.code === 'ALREADY_INSTALLED';
            setStockPill(
                statusBadge,
                st.badge || (isAlreadyInstalled ? 'Installed (archived)' : 'Checked'),
                data.is_blocked ? 'bad' : stockToneFromBadge(st.badge_class)
            );
            if (descEl) descEl.textContent = stockPlain(st.desc || '');

            if (errorBox) {
                if (data.is_blocked) {
                    errorBox.style.display = 'block';
                    errorBox.textContent = isAlreadyInstalled
                        ? stockPlain(st.desc || 'Already installed.')
                        : `Not on stock. Set this box aside and give the fitter a kit that is on stock. ${stockPlain(st.desc || '')}`;
                    if (card) {
                        card.classList.remove('inspector-flash-error', 'inspector-flash-success');
                        void card.offsetWidth;
                        card.classList.add('inspector-flash-error');
                    }
                } else {
                    errorBox.style.display = 'none';
                    errorBox.textContent = '';
                    if (card) {
                        card.classList.remove('inspector-flash-error', 'inspector-flash-success');
                        void card.offsetWidth;
                        card.classList.add('inspector-flash-success');
                    }
                    const feedback = document.getElementById('stock-feedback-alert');
                    if (feedback && feedback.dataset.tone === 'bad') {
                        setStockFeedback(`${data.plate || cleanPlate}: ${stockPlain(st.badge)}. ${stockPlain(st.desc)}`, 'good');
                    }
                }
            }

            const kit = data.kit_profile || {};
            setTextSafe('ins-kit-code', kit.kit_code || `IK-${cleanPlate}`);
            setTextSafe('ins-warehouse', kit.warehouse || (window.activeBond && (window.activeBond.name || window.activeBond.code)) || '—');
            const gpsText = (kit.gps_tracker && kit.gps_tracker !== '—')
                ? kit.gps_tracker
                : (kit.has_telematics ? '-' : 'Fetching from ITMS...');
            setTextSafe('ins-gps', gpsText);
            setTextSafe('ins-front', kit.front_ble || '-');
            setTextSafe('ins-rear', kit.rear_ble || '-');
            setTextSafe('ins-fplate', kit.front_plate || '-');
            setTextSafe('ins-rplate', kit.rear_plate || '-');

            const order = data.order_linkage || {};
            if (flagBtn) {
                const hasOrderId = Boolean(order && order.order_id);
                const hasKitId = Boolean(kit && kit.id);
                if ((hasOrderId || hasKitId) && typeof window.openFlagModal === 'function') {
                    const targetType = hasOrderId ? 'ORDER' : 'KIT';
                    const targetId = hasOrderId ? order.order_id : kit.id;
                    const flagLabel = data.plate || cleanPlate;
                    flagBtn.style.display = 'inline-flex';
                    flagBtn.onclick = () => window.openFlagModal(targetType, targetId, flagLabel);
                } else {
                    flagBtn.style.display = 'none';
                    flagBtn.onclick = null;
                }
            }
            const orderBox = document.getElementById('ins-order-box');
            const unallocBox = document.getElementById('ins-unallocated-box');
            if (order.has_order) {
                if (orderBox) orderBox.style.display = '';
                if (unallocBox) unallocBox.style.display = 'none';
                setTextSafe('ins-order-num', `#${order.order_number}`);
                setTextSafe('ins-order-status', stockPlain(order.order_status || 'Active'));
                setTextSafe('ins-order-owner', order.owner_name || '-');
                setTextSafe('ins-order-bike', order.motorcycle_model || '-');
                setTextSafe('ins-order-chassis', order.chassis_number || '-');
            } else {
                if (orderBox) orderBox.style.display = 'none';
                if (unallocBox) unallocBox.style.display = 'block';
            }

            const itmsLink = document.getElementById('link-ins-itms-web');
            if (itmsLink) {
                if (order.has_order) {
                    const detailUrl = order.detail_url || (order.kit_uuid ? `https://stock.itms.ug/installation-kit/${order.kit_uuid}/main/information` : (data.plate ? `https://stock.itms.ug/installation-order/index?InstallationOrderSearchFieldSearch%5Bsearch%5D=${encodeURIComponent(data.plate)}` : ''));
                    if (detailUrl) {
                        itmsLink.href = detailUrl;
                        itmsLink.style.display = 'inline-flex';
                    } else {
                        itmsLink.style.display = 'none';
                    }
                } else if (data.plate) {
                    itmsLink.href = `https://stock.itms.ug/installation-kits/index?InstallationKitSearchFieldSearch%5Bsearch%5D=${encodeURIComponent(data.plate)}`;
                    itmsLink.style.display = 'inline-flex';
                } else {
                    itmsLink.style.display = 'none';
                }
            }

            const disp = data.dispatch_record;
            const dispSection = document.getElementById('ins-dispatch-section');
            if (disp && disp.is_dispatched) {
                if (dispSection) dispSection.style.display = 'block';
                setTextSafe('ins-disp-time', disp.dispatched_at || '-');
                setTextSafe('ins-disp-cat', disp.category ? stockCatLabel(disp.category) : '-');
                setTextSafe('ins-disp-suffix', disp.suffix || '-');
                setTextSafe('ins-disp-status', stockPlain(disp.status || '-'));
                setTextSafe('ins-disp-operator', disp.operator || '-');
            } else if (dispSection) {
                dispSection.style.display = 'none';
            }

            if (content) content.style.display = 'flex';
            return;
        }
    } catch (e) {
        console.error('inspectPlate error:', e);
    }

    // Fallback if inspection fails
    setStockPill(statusBadge, 'Not found', 'bad');
    if (descEl) descEl.textContent = stockPlain(fallbackError || 'Plate not found, or it could not be checked.');
    if (errorBox) {
        errorBox.style.display = 'block';
        errorBox.textContent = stockPlain(fallbackError || 'Could not check this kit with ITMS.');
    }
    if (content) content.style.display = 'flex';
}

function setTextSafe(id, text) {
    const el = document.getElementById(id);
    if (el) el.innerText = text;
}

// -----------------------------------------------------------------------------
// Mode 1: Dispatch Operations
// -----------------------------------------------------------------------------

async function submitDispatch(platesList) {
    const category = document.getElementById('stock-category-select').value;
    const payload = {
        plates: platesList.join('\n'),
        date_suffix: currentStockDateSuffix,
        plate_category: category,
        auto_create_kits: true,
    };

    try {
        const res = await fetch('/api/stock/dispatch/', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload),
        });
        const data = await res.json();

        if (data.success) {
            const blocked = (data.rejected_not_on_stock || []).concat(data.already_installed || []);
            const newCount = data.newly_dispatched || 0;

            if (blocked.length > 0) {
                setStockFeedback(`Dispatched ${newCount}. ${blocked.length} not on stock: set ${blocked.length === 1 ? 'that box' : 'those boxes'} aside.`, 'bad');
                notify(`Dispatched ${newCount}. ${blocked.length} not on stock.`, 'warning');
                await inspectPlate(blocked[0]);
                await openNotOnStockModal(data.docket || data);
            } else {
                const bgSyncNote = data.enriching_in_background ? ' Kit details are being fetched from ITMS.' : '';
                const ds = data.dispatch_summary;
                const dayNote = ds && Number.isFinite(Number(ds.total)) ? ` ${ds.total} on the line this day (PSV ${ds.psv || 0}, PMO ${ds.pmo || 0}).` : '';
                setStockFeedback(`Dispatched ${newCount} ${newCount === 1 ? 'plate' : 'plates'} to the line.${dayNote}${bgSyncNote}`, 'good');
                notify(`Dispatched ${newCount} ${stockCatLabel(category)} ${newCount === 1 ? 'plate' : 'plates'}.`, 'success');
                if (platesList.length === 1) {
                    await inspectPlate(platesList[0]);
                } else if (data.verified_plates && data.verified_plates.length > 0) {
                    await inspectPlate(data.verified_plates[0]);
                }
            }

            await refreshStockLedger();
            return true;
        } else {
            const blocked = (data.rejected_not_on_stock || []).concat(data.already_installed || []);
            if (blocked.length > 0) {
                setStockFeedback(`Nothing dispatched. ${blocked.length} not on stock: set ${blocked.length === 1 ? 'that box' : 'those boxes'} aside.`, 'bad');
                await inspectPlate(blocked[0]);
                await openNotOnStockModal(data.docket || data);
            } else {
                setStockFeedback(`Could not dispatch: ${data.error}`, 'bad');
                if (platesList.length === 1) {
                    await inspectPlate(platesList[0], data.error);
                }
            }
            notify(`Could not dispatch: ${data.error}`, 'error');
        }
    } catch (e) {
        notify(`Network error: ${e.message}`, 'error');
    }
    return false;
}

function clearDispatchesToday() {
    if (!confirm('Clear every plate taken to the line on this day? The dispatched count goes back to zero.')) {
        return;
    }

    fetch('/api/stock/dispatch/clear/', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ date_suffix: currentStockDateSuffix }),
    })
        .then(res => res.json())
        .then(data => {
            if (data.success) {
                notify(`Cleared ${data.cleared_count || 0} dispatches for ${data.date_suffix || currentStockDateSuffix}.`, 'success');
                void refreshStockLedger();
            } else {
                notify(`Failed to clear dispatches: ${data.error}`, 'error');
            }
        })
        .catch(e => notify(`Error: ${e.message}`, 'error'));
}

// -----------------------------------------------------------------------------
// Mode 2: Movements & Staging Operations
// -----------------------------------------------------------------------------

function stageMovementsPlates(plates) {
    const valid = plates.map(p => p.trim().toUpperCase()).filter(p => p.length > 3);
    if (valid.length === 0) return;

    // Deduplicate against stagedMovements
    const set = new Set(stagedMovements);
    valid.forEach(p => set.add(p));
    stagedMovements = Array.from(set);

    const lbl = document.getElementById('lbl-movement-staged');
    if (lbl) {
        lbl.innerText = `${stagedMovements.length} plates waiting`;
    }
}

function clearMovementStaged() {
    stagedMovements = [];
    const lbl = document.getElementById('lbl-movement-staged');
    if (lbl) {
        lbl.innerText = '0 plates waiting';
    }
    const pInput = document.getElementById('movement-partner');
    if (pInput) pInput.value = '';
    const rInput = document.getElementById('movement-ref');
    if (rInput) rInput.value = '';

}

async function commitMovement() {
    if (stagedMovements.length === 0) {
        notify('Add plates first: scan, type or paste them.', 'warning');
        const scan = document.getElementById('stock-paste-area');
        if (scan) scan.focus();
        return false;
    }

    const moveType = document.getElementById('movement-type').value;
    const category = document.getElementById('stock-category-select').value;
    const partner = (document.getElementById('movement-partner').value || '').trim();
    const ref = (document.getElementById('movement-ref').value || '').trim();

    let endpoint = '';
    let payload = {
        plates: stagedMovements.join('\n'),
        date_suffix: currentStockDateSuffix,
        plate_category: category,
        notes: ref,
    };

    if (moveType === 'DELIVERY') {
        endpoint = '/api/stock/delivery/';
        payload.supplier = partner || 'Factory / Central Depot';
        payload.paper_note_reference = ref;
    } else if (moveType === 'TRANSFER_IN' || moveType === 'TRANSFER_OUT') {
        endpoint = '/api/stock/bond_transfer/';
        payload.transfer_type = moveType;
        payload.other_bond_name = partner || 'Other Bond';
        payload.plates_count = stagedMovements.length;
    } else if (moveType === 'RETURN') {
        endpoint = '/api/stock/return/';
        payload.reason = partner || 'BIKE_NO_SHOW';
    }

    try {
        const res = await fetch(endpoint, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload),
        });
        const data = await res.json();

        if (data.success) {
            const count = stagedMovements.length;
            const what = { DELIVERY: 'delivery', RETURN: 'line return', TRANSFER_IN: 'transfer in', TRANSFER_OUT: 'transfer out' }[moveType] || 'movement';
            const msg = `Recorded ${what} of ${count} ${count === 1 ? 'plate' : 'plates'}.${moveType === 'DELIVERY' ? ' Kit details are being fetched from ITMS.' : ''}`;
            notify(msg, 'success');
            setStockFeedback(msg, 'good');
            clearMovementStaged();
            await refreshStockLedger();
            return true;
        } else {
            notify(`Could not record it: ${data.error}`, 'error');
            setStockFeedback(`Could not record it: ${data.error}`, 'bad');
        }
    } catch (e) {
        notify(`Network error: ${e.message}`, 'error');
    }
    return false;
}

// -----------------------------------------------------------------------------
// Mode 3: Safe Room Physical Audit
// -----------------------------------------------------------------------------

async function submitAudit(platesList) {
    try {
        notify(`Recording a count of ${platesList.length} ${platesList.length === 1 ? 'plate' : 'plates'}...`, 'info');
        const res = await fetch('/api/stock/audit/', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                plates: platesList.join('\n'),
                date_suffix: currentStockDateSuffix,
            }),
        });
        const data = await res.json();

        if (data.success) {
            const scanned = data.total_scanned || platesList.length;
            const verified = data.verified_count || 0;
            const unregistered = data.unregistered_count || 0;
            const book = data.book_closing_total || 0;
            const variance = data.variance || 0;
            const varSign = variance >= 0 ? `+${variance}` : `${variance}`;

            const sumEl = document.getElementById('audit-summary');
            if (sumEl) {
                sumEl.innerHTML = `Counted <strong class="tnum">${scanned}</strong>. On ITMS <strong class="tnum">${verified}</strong>. <span class="${unregistered > 0 ? 'bad' : ''}">Not registered <strong class="tnum">${unregistered}</strong>.</span> Book closing <strong class="tnum">${book}</strong>. Difference <strong class="tnum">${varSign}</strong>.`;
            }

            const manualInput = document.getElementById('audit-manual-count');
            if (manualInput) manualInput.value = scanned;

            if (unregistered > 0) {
                setStockFeedback(`Count saved: ${scanned} plates, ${unregistered} not registered on ITMS yet. Their kit details are being fetched.`, 'bad');
                notify(`Count saved: ${scanned} plates, ${unregistered} not registered.`, 'warning');
            } else {
                setStockFeedback(`Count saved: ${scanned} plates. Difference from the book: ${varSign}.`, 'good');
                notify(`Count saved: ${scanned} plates. Difference ${varSign}.`, 'success');
            }

            if (platesList.length === 1) {
                await inspectPlate(platesList[0]);
            } else if (data.verified_plates && data.verified_plates.length > 0) {
                await inspectPlate(data.verified_plates[0]);
            }

            await refreshStockLedger();
            return true;
        } else {
            notify(`Could not save the count: ${data.error}`, 'error');
            setStockFeedback(`Could not save the count: ${data.error}`, 'bad');
        }
    } catch (e) {
        notify(`Network error: ${e.message}`, 'error');
    }
    return false;
}

async function setManualAuditCount() {
    const val = document.getElementById('audit-manual-count').value;
    if (!val || Number.isNaN(Number(val))) {
        notify('Please enter a valid numeric physical count (e.g. 1200).', 'warning');
        return;
    }

    try {
        const res = await fetch('/api/stock/physical_count/', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                physical_count: Number.parseInt(val, 10),
                date_suffix: currentStockDateSuffix,
            }),
        });
        const data = await res.json();
        if (data.success) {
            notify(`Count saved: ${Number.parseInt(val, 10).toLocaleString()} plates.`, 'success');
            await refreshStockLedger();
        } else {
            notify(`Failed to update physical count: ${data.error}`, 'error');
        }
    } catch (e) {
        notify(`Error: ${e.message}`, 'error');
    }
}

// -----------------------------------------------------------------------------
// Add plates box actions (the old paste dialog functions keep their names)
// -----------------------------------------------------------------------------

// Hotkey V and older callers: bring the Add plates box into view and focus its list.
/** People who only scan (no stock lists, e.g. Helpers) always see the Add plates box. */
function stockAddAlwaysOpen() {
    return typeof hasCap === 'function' && !hasCap('stock.view');
}

function stockAddOpenKey(mode) { return `close_stock_add_open_${mode || currentStockMode}`; }

/**
 * Show or hide the Add plates box (folded away by default so each tab shows its own list first).
 * force: true to open, false to close, undefined to toggle. Remembered per tab.
 */
function toggleStockAddBox(force) {
    const pane = document.getElementById('pane-stock');
    const btn = document.getElementById('btn-toggle-add-plates');
    if (!pane) return;
    const open = stockAddAlwaysOpen() || (force === undefined ? !pane.classList.contains('add-open') : !!force);
    pane.classList.toggle('add-open', open);
    if (btn) btn.setAttribute('aria-expanded', open ? 'true' : 'false');
    try { localStorage.setItem(stockAddOpenKey(), open ? '1' : '0'); } catch (e) { /* storage blocked */ }
    if (open && force === undefined) {
        const scan = document.getElementById('stock-universal-scan');
        if (scan) setTimeout(() => scan.focus(), 60);
    }
}
window.toggleStockAddBox = toggleStockAddBox;

function restoreStockAddBox(mode) {
    let open = false;
    try { open = localStorage.getItem(stockAddOpenKey(mode)) === '1'; } catch (e) { /* storage blocked */ }
    const pane = document.getElementById('pane-stock');
    const btn = document.getElementById('btn-toggle-add-plates');
    const isOpen = stockAddAlwaysOpen() || open;
    if (pane) pane.classList.toggle('add-open', isOpen);
    if (btn) btn.setAttribute('aria-expanded', isOpen ? 'true' : 'false');
}

function openStockPasteModal() {
    toggleStockAddBox(true);
    const box = document.getElementById('stock-paste-modal');
    const area = document.getElementById('stock-paste-area');
    if (box && typeof box.scrollIntoView === 'function') box.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
    if (area) setTimeout(() => area.focus(), 60);
}

// The box is always on screen now; kept so older callers do not break.
function closeStockPasteModal() {
    const area = document.getElementById('stock-paste-area');
    if (area && document.activeElement === area) area.blur();
}

const STOCK_PARTNER_COPY = {
    DELIVERY: ['Supplier', 'Supplier or factory', 'Delivery note number', 'Delivery note number'],
    RETURN: ['Reason', 'For example: bike did not come, kit swapped', 'Return reference', 'Reference (optional)'],
    TRANSFER_IN: ['From bond', 'For example: Jinja bond', 'Waybill number', 'Waybill number'],
    TRANSFER_OUT: ['To bond', 'For example: Jinja bond', 'Waybill number', 'Waybill number'],
};

// Heading and one-line help for the box, by job.
const STOCK_ADD_HEADINGS = {
    DISPATCH: ['Dispatch to the line', 'Scan each box as it leaves the safe room, or paste a list.'],
    DELIVERY: ['Record a delivery', 'Scan or paste the plates, then record them.'],
    RETURN: ['Record a line return', 'Scan or paste the plates that came back from the line.'],
    TRANSFER_IN: ['Record a bond transfer in', 'Scan or paste the plates, then record them.'],
    TRANSFER_OUT: ['Record a bond transfer out', 'Scan or paste the plates, then record them.'],
    AUDIT: ['Count in the safe room', 'Scan every box on the shelves, or paste the list. Each scan is saved at once.'],
};

// Movement chosen in the Add plates box: DISPATCH, DELIVERY, RETURN, TRANSFER_IN, TRANSFER_OUT or AUDIT.
function onPasteMovementTypeChange(val, fromMode = false) {
    stockAddMovement = val || 'DISPATCH';
    const radio = document.querySelector(`#pane-stock input[name="paste-mvt-type"][value="${stockAddMovement}"]`);
    if (radio && !radio.checked) radio.checked = true;

    const isMovement = STOCK_MOVEMENT_TYPES.indexOf(stockAddMovement) !== -1;
    const mvtSelect = document.getElementById('movement-type');
    if (mvtSelect && isMovement) mvtSelect.value = stockAddMovement;

    const controls = document.getElementById('paste-movements-controls');
    if (controls) controls.style.display = isMovement ? '' : 'none';
    if (isMovement) {
        const copy = STOCK_PARTNER_COPY[stockAddMovement];
        setTextSafe('paste-mvt-partner-label', copy[0]);
        setTextSafe('paste-mvt-ref-label', copy[2]);
        const partnerInput = document.getElementById('paste-mvt-partner');
        const refInput = document.getElementById('paste-mvt-ref');
        if (partnerInput) partnerInput.placeholder = copy[1];
        if (refInput) refInput.placeholder = copy[3];
    }

    const checkBtn = document.getElementById('btn-paste-check-stock');
    if (checkBtn) checkBtn.style.display = stockAddMovement === 'DISPATCH' ? '' : 'none';

    setTextSafe('stock-scan-hint', isMovement ? 'Added to the list below.' : 'Recorded as soon as you press Enter.');
    const head = STOCK_ADD_HEADINGS[stockAddMovement] || STOCK_ADD_HEADINGS.DISPATCH;
    setTextSafe('stock-add-h', head[0]);
    setTextSafe('stock-add-lead', head[1]);

    if (!fromMode) {
        const target = stockModeForMovement(stockAddMovement);
        if (target !== currentStockMode) setStockMode(target);
    }
    renderStockAddPreview();
}

const STOCK_CONFIRM_ACTIONS = {
    DISPATCH: 'Dispatch to the line',
    DELIVERY: 'Delivery in',
    RETURN: 'Line return',
    TRANSFER_IN: 'Bond transfer in',
    TRANSFER_OUT: 'Bond transfer out',
    AUDIT: 'Count in the safe room',
};

async function processStockPaste() {
    const area = document.getElementById('stock-paste-area');
    const raw = area ? area.value : '';
    const plates = parseStockPlates(raw).plates;

    if (plates.length === 0) {
        notify('No plates found. Scan, type or paste at least one plate.', 'warning');
        if (area) area.focus();
        return;
    }

    const move = stockAddMovement;
    const actionLabel = STOCK_CONFIRM_ACTIONS[move] || 'Stock update';
    const catEl = document.getElementById('stock-category-select');
    const category = (catEl && catEl.value) ? catEl.value : currentStockCategory;
    const catLabel = stockCatLabel(category);
    const count = plates.length;
    const confirmMsg = `Confirm ${actionLabel}?\n\n`
        + `Action: ${actionLabel}\n`
        + `Plates: ${count} ${count === 1 ? 'plate' : 'plates'}\n`
        + `Category: ${catLabel}`;

    if (!window.confirm(confirmMsg)) {
        return;
    }

    const target = stockModeForMovement(move);
    if (currentStockMode !== target) setStockMode(target);

    const go = document.getElementById('btn-process-stock-paste');
    if (go) go.disabled = true;
    let ok = false;
    try {
        if (move === 'DISPATCH') {
            ok = await submitDispatch(plates);
        } else if (move === 'AUDIT') {
            ok = await submitAudit(plates);
        } else {
            const partner = (document.getElementById('paste-mvt-partner')?.value || '').trim();
            const ref = (document.getElementById('paste-mvt-ref')?.value || '').trim();
            stageMovementsPlates(plates);
            const mp = document.getElementById('movement-partner');
            const mr = document.getElementById('movement-ref');
            const mt = document.getElementById('movement-type');
            if (mp) mp.value = partner;
            if (mr) mr.value = ref;
            if (mt) mt.value = move;
            ok = await commitMovement();
            if (!ok) stagedMovements = [];
            if (ok) {
                const pp = document.getElementById('paste-mvt-partner');
                const pr = document.getElementById('paste-mvt-ref');
                if (pp) pp.value = '';
                if (pr) pr.value = '';
            }
        }
    } finally {
        if (go) go.disabled = false;
    }

    if (ok && area) {
        area.value = '';
    }
    renderStockAddPreview();
}

// -----------------------------------------------------------------------------
// Not On Stock (Blocked Plates) & ITMS Transfer Docket
// -----------------------------------------------------------------------------

let lastNotOnStockData = null;

async function checkStockPasteAvailability() {
    const area = document.getElementById('stock-paste-area');
    if (!area) return;
    const plates = parseStockPlates(area.value).plates;

    if (plates.length === 0) {
        notify('No plates found. Scan, type or paste at least one plate.', 'warning');
        return;
    }

    notify(`Checking ${plates.length} ${plates.length === 1 ? 'plate' : 'plates'} against stock...`, 'info');

    try {
        const res = await fetch('/api/stock/verify-batch/', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                plates: plates.join('\n'),
                date_suffix: currentStockDateSuffix,
                check_itms_live: true,
            }),
        });
        const data = await res.json();

        if (data.success) {
            const blocked = data.blocked_plates || (data.rejected_not_on_stock || []).concat(data.already_installed || []);
            const validCount = (data.verified_plates || []).length;

            if (blocked.length === 0) {
                notify(`All ${validCount} on stock. Ready to dispatch.`, 'success');
                setStockFeedback(`All ${validCount} ${validCount === 1 ? 'plate is' : 'plates are'} on stock. Ready to dispatch.`, 'good');
            } else {
                notify(`${validCount} on stock, ${blocked.length} not on stock.`, 'warning');
                setStockFeedback(`${validCount} on stock, ${blocked.length} not on stock. See the list beside.`, 'bad');
                await openNotOnStockModal(data.docket || data);
            }
            renderStockAddPreview();
        } else {
            notify(`Could not check stock: ${data.error}`, 'error');
        }
    } catch (e) {
        notify(`Network error: ${e.message}`, 'error');
    }
}

let lastResolvedStockPlates = [];

function updateResolvedBlockedBanner(resolvedPlates) {
    if (Array.isArray(resolvedPlates) && resolvedPlates.length > 0) {
        resolvedPlates.forEach(p => {
            if (p && !lastResolvedStockPlates.includes(p)) {
                lastResolvedStockPlates.push(p);
            }
        });
    }
    const banner = document.getElementById('not-on-stock-resolved-banner');
    const txt = document.getElementById('not-on-stock-resolved-text');
    if (!banner || !txt) return;
    if (lastResolvedStockPlates.length > 0) {
        banner.style.display = 'flex';
        txt.textContent = `Now on stock (${lastResolvedStockPlates.length}): ${lastResolvedStockPlates.join(', ')}.`;
    } else {
        banner.style.display = 'none';
    }
}

async function dispatchResolvedStockPlates() {
    if (!lastResolvedStockPlates.length) return;
    const platesToDispatch = [...lastResolvedStockPlates];
    try {
        const res = await fetch('/api/stock/dispatch/', {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json',
                'X-CSRFToken': getStockCsrfToken()
            },
            body: JSON.stringify({
                plates: platesToDispatch,
                plate_category: currentStockCategory,
                date_suffix: currentStockDateSuffix,
                auto_create_kits: true
            })
        });
        const data = await res.json();
        if (data.success) {
            lastResolvedStockPlates = [];
            updateResolvedBlockedBanner([]);
            notify(`Dispatched ${platesToDispatch.length} ${platesToDispatch.length === 1 ? 'kit that is' : 'kits that are'} now on stock.`, 'success');
            await refreshStockLedger();
        } else {
            notify(data.error || 'Could not dispatch those kits.', 'error');
        }
    } catch (e) {
        notify(`Dispatch error: ${e.message}`, 'error');
    }
}

async function recheckBlockedPlatesLive() {
    const btn = document.getElementById('btn-recheck-blocked-stock');
    const label = btn ? btn.innerHTML : '';
    if (btn) {
        btn.disabled = true;
        btn.textContent = 'Checking ITMS...';
    }
    try {
        await checkShiftBlockedPlates(true, true);
    } finally {
        if (btn) {
            btn.disabled = false;
            btn.innerHTML = label;
        }
    }
}

async function checkShiftBlockedPlates(recheckLive = false, refreshModalIfOpen = false) {
    try {
        const url = `/api/stock/blocked-plates/?date_suffix=${currentStockDateSuffix}${recheckLive ? '&recheck=1' : ''}`;
        const res = await fetch(url);
        const data = await res.json();
        const btn = document.getElementById('btn-view-blocked-stock');
        const lbl = document.getElementById('lbl-blocked-stock-count');

        if (data.success) {
            const resolved = Array.isArray(data.resolved_plates) ? data.resolved_plates : [];
            if (resolved.length > 0) {
                updateResolvedBlockedBanner(resolved);
                notify(`${resolved.length} now on stock: ${resolved.join(', ')}`, 'success');
            } else if (recheckLive && refreshModalIfOpen) {
                notify('Checked ITMS: the rest are still waiting for a transfer.', 'info');
            }

            if (data.docket && data.docket.count > 0) {
                lastNotOnStockData = data.docket;
                if (lbl) lbl.innerText = data.docket.count;
                if (btn) btn.style.display = 'inline-flex';
            } else {
                lastNotOnStockData = data.docket || { count: 0, items: [], plates: [] };
                if (lbl) lbl.innerText = '0';
                if (btn) btn.style.display = 'none';
            }

            const panel = document.getElementById('stock-not-on-stock-modal');
            if (refreshModalIfOpen || (panel && panel.classList.contains('active') && resolved.length > 0)) {
                await openNotOnStockModal(lastNotOnStockData);
            }
            renderStockAddPreview();
        }
    } catch (e) {
        console.debug('checkShiftBlockedPlates notice:', e);
    }
}

// Background polling: continuously re-check blocked ('Not on Stock') plates against ITMS when any exist
if (!window._stockBlockedLivePollTimer) {
    window._stockBlockedLivePollTimer = setInterval(() => {
        const btn = document.getElementById('btn-view-blocked-stock');
        const panel = document.getElementById('stock-not-on-stock-modal');
        const hasBlocked = (btn && btn.style.display !== 'none') || (panel && panel.classList.contains('active'));
        if (hasBlocked) {
            void checkShiftBlockedPlates(true, false);
        }
    }, 45000);
}

function stockNotOnStockRow(plate, cat, isInstalled, reason) {
    const tr = document.createElement('tr');
    tr.innerHTML = `
        <td>${stockPlateChip(plate, cat)}<br><span class="muted stock-small">${escapeHtml(stockCatLabel(cat))}</span></td>
        <td><span class="bad">${isInstalled ? 'Already fitted' : 'Not on stock'}</span><br><span class="muted stock-small">${escapeHtml(stockPlain(reason))}</span></td>`;
    tr.className = 'stock-click';
    tr.onclick = () => inspectPlate(plate);
    return tr;
}

// Shows the "Not on stock" panel beside the Add plates box (it was a dialog).
async function openNotOnStockModal(data) {
    if (!data) {
        try {
            const res = await fetch(`/api/stock/blocked-plates/?date_suffix=${currentStockDateSuffix}&recheck=1`);
            const resData = await res.json();
            if (resData.success) {
                if (Array.isArray(resData.resolved_plates) && resData.resolved_plates.length > 0) {
                    updateResolvedBlockedBanner(resData.resolved_plates);
                }
                if (resData.docket) {
                    data = resData.docket;
                }
            }
        } catch (e) {
            console.error(e);
        }
        if (!data && lastNotOnStockData) {
            data = lastNotOnStockData;
        }
    }

    if (!data && lastResolvedStockPlates.length === 0) {
        notify('No plates set aside for this day.', 'info');
        return;
    }
    data = data || { count: 0, items: [], plates: [] };

    updateResolvedBlockedBanner([]);
    lastNotOnStockData = data;

    let count = 0;
    if (data.count !== undefined) {
        count = data.count;
    } else if (data.blocked_plates) {
        count = data.blocked_plates.length;
    }
    const total = data.total_submitted !== undefined ? data.total_submitted : count;
    const valid = data.verified_plates ? data.verified_plates.length : Math.max(0, total - count);

    setTextSafe('not-on-stock-count-badge', `${count} ${Number(count) === 1 ? 'box' : 'boxes'}`);
    setTextSafe('not-on-stock-stat-total', total);
    setTextSafe('not-on-stock-stat-valid', valid);
    setTextSafe('not-on-stock-stat-blocked', count);

    const btn = document.getElementById('btn-view-blocked-stock');
    const lbl = document.getElementById('lbl-blocked-stock-count');
    if (lbl) lbl.innerText = count;
    if (btn && count > 0) btn.style.display = 'inline-flex';

    const tbody = document.getElementById('not-on-stock-table-body');
    if (tbody) {
        tbody.replaceChildren();
        const items = data.items || [];
        if (items.length > 0) {
            items.forEach(item => {
                tbody.appendChild(stockNotOnStockRow(item.plate || '', item.category || 'PSV',
                    item.status === 'ALREADY_INSTALLED', item.reason || 'Not in this bond on ITMS'));
            });
        } else {
            const rawList = data.blocked_plates || data.plates || data.rejected_not_on_stock || [];
            if (rawList.length > 0) {
                rawList.forEach(p => {
                    tbody.appendChild(stockNotOnStockRow(String(p || ''), 'PSV', false, 'Not found here or on ITMS'));
                });
            } else {
                const tr = document.createElement('tr');
                tr.innerHTML = '<td colspan="2" class="muted">No plates set aside for this day.</td>';
                tbody.appendChild(tr);
            }
        }
    }

    const txtArea = document.getElementById('not-on-stock-text-area');
    if (txtArea) {
        txtArea.value = data.formatted_message || data.docket?.formatted_message || (data.plates ? data.plates.join('\n') : '');
    }

    switchNotOnStockView('table');

    const panel = document.getElementById('stock-not-on-stock-modal');
    if (panel) {
        const wasOpen = panel.classList.contains('active');
        panel.classList.add('active');
        if (!wasOpen && typeof panel.scrollIntoView === 'function') panel.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
    }
    renderStockAddPreview();
}

function closeNotOnStockModal() {
    const panel = document.getElementById('stock-not-on-stock-modal');
    if (panel) panel.classList.remove('active');
}

function switchNotOnStockView(viewMode) {
    const tblView = document.getElementById('not-on-stock-view-table');
    const txtView = document.getElementById('not-on-stock-view-text');
    const btnTbl = document.getElementById('btn-tab-not-on-stock-table');
    const btnTxt = document.getElementById('btn-tab-not-on-stock-text');
    const isText = viewMode === 'text';
    if (tblView) tblView.style.display = isText ? 'none' : 'block';
    if (txtView) txtView.style.display = isText ? 'block' : 'none';
    if (btnTbl) btnTbl.setAttribute('aria-checked', isText ? 'false' : 'true');
    if (btnTxt) btnTxt.setAttribute('aria-checked', isText ? 'true' : 'false');
}

function _fallbackCopyText(text, successMsg) {
    const el = document.createElement('textarea');
    el.value = text;
    document.body.appendChild(el);
    el.select();
    document.execCommand('copy');
    el.remove();
    notify(successMsg, 'success');
}

function copyNotOnStockRawPlates() {
    if (!lastNotOnStockData) return;
    const raw = lastNotOnStockData.raw_plates
        || (lastNotOnStockData.plates ? lastNotOnStockData.plates.join('\n') : '')
        || (lastNotOnStockData.blocked_plates ? lastNotOnStockData.blocked_plates.join('\n') : '');

    if (!raw) {
        notify('No plate numbers to copy.', 'warning');
        return;
    }

    if (navigator.clipboard?.writeText) {
        navigator.clipboard.writeText(raw).then(() => {
            notify('Plates copied. Ready to paste into ITMS.', 'success');
        }).catch(() => {
            _fallbackCopyText(raw, 'Plates copied.');
        });
    } else {
        _fallbackCopyText(raw, 'Plates copied.');
    }
}

function copyNotOnStockMessage() {
    if (!lastNotOnStockData) return;
    const msg = lastNotOnStockData.formatted_message
        || (document.getElementById('not-on-stock-text-area') ? document.getElementById('not-on-stock-text-area').value : '');

    if (!msg) {
        notify('No message text to copy.', 'warning');
        return;
    }

    if (navigator.clipboard?.writeText) {
        navigator.clipboard.writeText(msg).then(() => {
            notify('Message copied. Ready for WhatsApp or email.', 'success');
        }).catch(() => {
            _fallbackCopyText(msg, 'Message copied.');
        });
    } else {
        _fallbackCopyText(msg, 'Message copied.');
    }
}

function downloadNotOnStockDocket() {
    if (!lastNotOnStockData) return;
    const text = lastNotOnStockData.formatted_message
        || (document.getElementById('not-on-stock-text-area') ? document.getElementById('not-on-stock-text-area').value : '');

    if (!text) {
        notify('No docket content to download.', 'warning');
        return;
    }

    const blob = new Blob([text], { type: 'text/plain;charset=utf-8' });
    const link = document.createElement('a');
    link.href = URL.createObjectURL(blob);
    link.download = `ITMS_Stock_Transfer_Request_${currentStockDateSuffix || 'shift'}.txt`;
    document.body.appendChild(link);
    link.click();
    link.remove();
    notify('Transfer request downloaded.', 'success');
}

// -----------------------------------------------------------------------------
// Opening & Target Balance Sheet Modal
// -----------------------------------------------------------------------------

function openLedgerTargetModal() {
    // Consolidated into unified Edit Ledger modal
    openEditLedgerModal();
}

async function autoCarryPreviousClosing() {
    try {
        notify('Fetching the previous day closing stock...', 'info');
        const res = await fetch(`/api/stock/previous-closing/?date_suffix=${currentStockDateSuffix}`);
        const data = await res.json();

        if (data.success && data.data) {
            const d = data.data;
            const psvVal = d.opening_psv || 0;
            const pmoVal = d.opening_pmo || 0;

            const editPsv = document.getElementById('edit-ledger-open-psv');
            const editPmo = document.getElementById('edit-ledger-open-pmo');
            if (editPsv) editPsv.value = psvVal;
            if (editPmo) editPmo.value = pmoVal;

            if (typeof calcEditLedgerTotals === 'function') calcEditLedgerTotals();

            notify(`Opening filled from ${d.from_shift_suffix || 'the previous day'}: PSV ${psvVal}, PMO ${pmoVal}.`, 'success');
        } else {
            notify('No closing stock found for the previous day.', 'warning');
        }
    } catch (e) {
        notify(`Error: ${e.message}`, 'error');
    }
}

// -----------------------------------------------------------------------------
// Unified ITMS Sync & CSV Export
// -----------------------------------------------------------------------------

async function syncStock() {
    if (isSyncingStock) {
        notify('Sync is already running.', 'warning');
        return;
    }

    isSyncingStock = true;
    notify('Syncing kits and orders with ITMS...', 'info');

    try {
        const res = await fetch('/api/stock/kits/sync/', { method: 'POST' });
        const data = await res.json();

        if (data.success) {
            notify('Synced with ITMS.', 'success');
            await refreshStockLedger();
        } else {
            notify(`Sync warning: ${data.error || 'Server error'}`, 'warning');
        }
    } catch (e) {
        notify(`Sync error: ${e.message}`, 'error');
    } finally {
        isSyncingStock = false;
    }
}

// -----------------------------------------------------------------------------
// Stock Export Handlers (Direct Browser Download & Server Archival)
// -----------------------------------------------------------------------------

async function downloadCsvFile(url, fallbackFilename) {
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
            if (typeof notify === 'function') {
                notify(`Export failed: ${errorMsg}`, 'error');
            } else {
                alert(`Export failed: ${errorMsg}`);
            }
            return;
        }

        let filename = fallbackFilename || 'export.csv';
        const disposition = resp.headers.get('Content-Disposition');
        if (disposition && disposition.includes('filename=')) {
            const matches = /filename[^;=\n]*=((['"]).*?\2|[^;\n]*)/.exec(disposition);
            if (matches && matches[1]) {
                filename = matches[1].replace(/['"]/g, '').trim();
            }
        }

        const blob = await resp.blob();
        const blobUrl = window.URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.style.display = 'none';
        a.href = blobUrl;
        a.download = filename;
        document.body.appendChild(a);
        a.click();
        window.URL.revokeObjectURL(blobUrl);
        document.body.removeChild(a);

        if (typeof notify === 'function') {
            notify(`Downloaded ${filename}`, 'success');
        } else if (typeof showToast === 'function') {
            showToast(`Downloaded ${filename}`, 'success');
        }
    } catch (err) {
        console.warn('Direct fetch download failed, falling back to direct navigation:', err);
        window.location.href = url;
    }
}

function setStockExportMenuOpen(open) {
    const menu = document.getElementById('stock-export-dropdown');
    const trigger = document.getElementById('btn-export-stock-menu');
    if (menu) menu.style.display = open ? 'block' : 'none';
    if (trigger) trigger.setAttribute('aria-expanded', open ? 'true' : 'false');
}

function toggleStockExportMenu(event) {
    if (event) {
        event.stopPropagation();
        event.preventDefault();
    }
    const menu = document.getElementById('stock-export-dropdown');
    if (!menu) return;
    const isVisible = menu.style.display === 'block';
    setStockExportMenuOpen(!isVisible);

    if (!isVisible) {
        const closeMenu = (e) => {
            if (!menu.contains(e.target)) {
                setStockExportMenuOpen(false);
                document.removeEventListener('click', closeMenu);
            }
        };
        setTimeout(() => document.addEventListener('click', closeMenu), 10);
    }
}

function exportDispatchCSV() {
    const suf = currentStockDateSuffix || 'today';
    setStockExportMenuOpen(false);
    downloadCsvFile(`/api/stock/export/category/dispatched/?date=${encodeURIComponent(suf)}`, `shift_${suf}_dispatched.csv`);
}

function exportMovementsCSV() {
    const suf = currentStockDateSuffix || 'today';
    setStockExportMenuOpen(false);
    downloadCsvFile(`/api/stock/export/category/movements/?date=${encodeURIComponent(suf)}`, `shift_${suf}_movements.csv`);
}

function exportAuditCSV() {
    const suf = currentStockDateSuffix || 'today';
    setStockExportMenuOpen(false);
    downloadCsvFile(`/api/stock/export/category/audit/?date=${encodeURIComponent(suf)}`, `shift_${suf}_audit.csv`);
}

function exportUnregistered() {
    const suf = currentStockDateSuffix || 'today';
    setStockExportMenuOpen(false);
    downloadCsvFile(`/api/stock/export/unregistered/?date_suffix=${encodeURIComponent(suf)}`, `unregistered_stocktake_${suf}.csv`);
}

function exportStockCSV() {
    const suf = currentStockDateSuffix || 'today';
    setStockExportMenuOpen(false);
    downloadCsvFile(`/api/stock/export/csv/?date_suffix=${encodeURIComponent(suf)}`, `itms_stock_reconciliation_${suf}.csv`);
}

function exportCategoryFromStock(category) {
    const suf = currentStockDateSuffix || 'today';
    setStockExportMenuOpen(false);
    downloadCsvFile(`/api/stock/export/category/${encodeURIComponent(category)}/?date=${encodeURIComponent(suf)}`, `shift_${suf}_${category}.csv`);
}

// -----------------------------------------------------------------------------
// Data Fetching & Rendering
// -----------------------------------------------------------------------------

const STOCK_LIST_TABLES = [['#table-stock-dispatch', 7], ['#table-stock-movements', 7], ['#table-stock-audit', 6]];

// One empty-state row; the table drops its column widths so the message fits a phone.
function stockSetEmpty(selector, cols, html) {
    const table = document.querySelector(selector);
    const tb = table ? table.querySelector('tbody') : null;
    if (!tb) return;
    table.classList.add('is-empty');
    tb.innerHTML = `<tr><td colspan="${cols}" class="stock-empty">${html}</td></tr>`;
}

function stockEmptyHtml(title, detail = '') {
    return `<span class="stock-empty-title">${escapeHtml(title)}</span>${detail ? `<span class="stock-empty-detail">${escapeHtml(detail)}</span>` : ''}`;
}

function stockMarkFilled(selector) {
    const table = document.querySelector(selector);
    if (table) table.classList.remove('is-empty');
}

// The lists could not load: say why in plain words instead of the server's text.
function stockShowListProblem(error) {
    const raw = String(error || '');
    let html;
    if (/connect|credential|log ?in|sign ?in|ITMS account|not connected/i.test(raw)) {
        const canOpenOrders = typeof navTabAllowed === 'function' ? navTabAllowed(2) : true;
        html = canOpenOrders
            ? stockEmptyHtml("ITMS is not connected, so stock can't be checked.", 'Connect the ITMS account in ITMS orders, then come back to this screen.')
                + `<button type="button" class="c-btn sm stock-empty-btn" onclick="switchNavTab(2)">${typeof icon === 'function' ? icon('orders') : ''} Open ITMS orders</button>`
            : stockEmptyHtml("ITMS is not connected, so stock can't be checked.", 'Ask your team leader to connect the ITMS account.');
    } else {
        html = stockEmptyHtml('This list could not be loaded right now.', 'Press Refresh to try again.');
    }
    STOCK_LIST_TABLES.forEach(([sel, cols]) => stockSetEmpty(sel, cols, html));
}

async function refreshStockTab() {
    const btn = document.getElementById('btn-refresh-stock-tab');
    const spinner = document.getElementById('btn-refresh-stock-spinner');
    if (spinner) spinner.classList.add('rotating');
    if (btn) btn.disabled = true;

    notify('Refreshing plate stock...', 'info');
    try {
        await refreshStockLedger();
        if (typeof fetchStockDetails === 'function') {
            await fetchStockDetails();
        }
        if (typeof checkShiftBlockedPlates === 'function') {
            await checkShiftBlockedPlates(true, false);
        }
        notify('Plate stock is up to date.', 'success');
    } catch (e) {
        notify(`Refresh error: ${e.message}`, 'error');
    } finally {
        if (spinner) spinner.classList.remove('rotating');
        if (btn) btn.disabled = false;
    }
}

async function refreshStockLedger() {
    try {
        if (typeof workingDaySuffix === "function" && workingDaySuffix()) currentStockDateSuffix = workingDaySuffix();
        const url = `/api/stock/reconciliation/?date_suffix=${currentStockDateSuffix}`;
        const res = await fetch(url);
        const data = await res.json();

        if (data.success) {
            lastReconData = data.reconciliation;
            updateDashboard(data.reconciliation);
        }

        // Fetch shift details (dispatches, movements, audits)
        await fetchStockDetails();
        await checkShiftBlockedPlates();
    } catch (e) {
        console.error('refreshStockLedger error:', e);
    }
}

async function fetchStockDetails() {
    try {
        const url = `/api/stock/shift/details/?date_suffix=${currentStockDateSuffix}`;
        const res = await fetch(url);
        const data = await res.json();

        if (data.success) {
            cachedDispatchesList = data.dispatches || [];
            cachedMovementsList = data.movements || [];
            cachedAuditsList = data.audits || [];
            renderDispatchesTable(cachedDispatchesList);
            renderMovementsTable(cachedMovementsList);
            renderAuditsTable(cachedAuditsList);
        } else {
            stockShowListProblem(data.error);
        }
    } catch (e) {
        console.error('fetchStockDetails error:', e);
    }
}

function updateDashboard(recon) {
    if (!recon) return;

    currentStockDateSuffix = recon.work_date_suffix || currentStockDateSuffix;

    const tot = recon.total || {};
    const unallocCount = (recon.unallocated_plates || []).length;
    const physCount = tot.physical_count !== undefined ? tot.physical_count : (recon.physical_count || 0);
    const variance = recon.variance !== undefined ? recon.variance : 0;
    const varText = variance > 0 ? `+${variance}` : `${variance}`;

    // 1. Populate Executive Stock KPI Counter Cards
    setTextSafe('kpi-val-opening', (tot.opening || 0).toLocaleString());
    setTextSafe('kpi-val-received', (tot.received || 0).toLocaleString());
    setTextSafe('kpi-val-dispatched', (tot.dispatched || 0).toLocaleString());
    setTextSafe('kpi-val-installed', (tot.installed || 0).toLocaleString());
    setTextSafe('kpi-val-closing', (tot.closing_stock || 0).toLocaleString());
    // A negative book balance means more kits were installed than were ever recorded as received.
    const closingSub = document.getElementById('kpi-sub-closing');
    const closingVal = document.getElementById('kpi-val-closing');
    if ((tot.closing_stock || 0) < 0) {
        if (closingSub) { closingSub.textContent = 'Shortfall: record missing deliveries'; closingSub.classList.add('bad'); }
        if (closingVal) closingVal.classList.add('bad');
    } else {
        if (closingSub) { closingSub.textContent = 'Calculated balance'; closingSub.classList.remove('bad'); }
        if (closingVal) closingVal.classList.remove('bad');
    }
    setTextSafe('kpi-val-physical', physCount.toLocaleString());
    setTextSafe('kpi-sub-physical', `Variance: ${varText}`);
    setTextSafe('kpi-val-unallocated', unallocCount.toLocaleString());

    // Contextual Category Breakdown Subtitles
    const rep = recon.report_table || {};
    const rows = rep.rows || [];
    const openRow = rows.find(r => (r.metric || '').toLowerCase().includes('opening')) || {};
    if (openRow.pmo !== undefined && openRow.psv !== undefined) {
        setTextSafe('kpi-sub-opening', `PMO: ${openRow.pmo} | PSV: ${openRow.psv}`);
    }
    const rcvRow = rows.find(r => (r.metric || '').toLowerCase().includes('received')) || {};
    if (rcvRow.pmo !== undefined && rcvRow.psv !== undefined) {
        setTextSafe('kpi-sub-received', `PMO: ${rcvRow.pmo} | PSV: ${rcvRow.psv}`);
    }
    const instRow = rows.find(r => (r.metric || '').toLowerCase().includes('installed')) || {};
    if (instRow.pmo !== undefined && instRow.psv !== undefined) {
        setTextSafe('kpi-sub-installed', `PMO: ${instRow.pmo} | PSV: ${instRow.psv}`);
    }

    // 2. Mirrored Legacy Strip & Spiked Undispatched Indicator
    const floorOps = recon.floor_operations || {};
    const spikedCount = floorOps.spiked_undispatched_count !== undefined 
        ? floorOps.spiked_undispatched_count 
        : (floorOps.spiked_undispatched || []).length;

    let stripHtml = `
        <span class="badge badge-muted">Opening: ${tot.opening || 0}</span>
        <span class="badge badge-muted">Received: ${tot.received || 0}</span>
        <span class="badge badge-muted">Dispatched: ${tot.dispatched || 0}</span>
        <span class="badge badge-muted">Installed: ${tot.installed || 0}</span>
        <span class="badge badge-cyan">Closing: ${tot.closing_stock || 0}</span>
        <span class="badge badge-yellow">Physical: ${physCount} (${varText})</span>
        <span class="badge ${unallocCount > 0 ? 'badge-red' : 'badge-green'}">Unallocated: ${unallocCount}</span>
    `;
    if (spikedCount > 0) {
        stripHtml += `<span class="badge" onclick="exportCategoryFromStock('spiked')" title="Export spiked plates not dispatched">Spiked, not dispatched: ${spikedCount}</span>`;
    }

    const stripEl = document.getElementById('stock-status-strip');
    if (stripEl) {
        stripEl.innerHTML = stripHtml;
    }

    // Ledger: the key numbers first, then one row per line (stacked on phones).
    const closing = Number(tot.closing_stock || 0);
    setTextSafe('stock-ledger-closing', closing.toLocaleString());
    setTextSafe('stock-ledger-counted', Number(physCount || 0).toLocaleString());
    setTextSafe('stock-ledger-diff', variance > 0 ? `+${variance.toLocaleString()}` : (variance < 0 ? `−${Math.abs(variance).toLocaleString()}` : '0'));
    const closingBox = document.getElementById('stock-ledger-closing-box');
    if (closingBox) closingBox.classList.toggle('is-bad', closing < 0);
    setTextSafe('stock-ledger-closing-note', closing < 0 ? 'Shortfall: record the missing deliveries' : 'What the books say is in the safe room');
    const diffBox = document.getElementById('stock-ledger-diff-box');
    if (diffBox) diffBox.classList.toggle('is-bad', variance !== 0);
    setTextSafe('stock-ledger-diff-note', variance === 0 ? 'Count matches the books' : (variance > 0 ? 'More counted than the books show' : 'Fewer counted than the books show'));

    const tbody = document.querySelector('#table-stock-ledger tbody');
    if (tbody && recon.report_table && recon.report_table.rows) {
        tbody.innerHTML = '';
        recon.report_table.rows.forEach(row => {
            const tr = document.createElement('tr');
            const label = stockLedgerText(row.metric);
            const note = row.note ? stockLedgerText(row.note) : '';
            const isClosing = /closing/i.test(String(row.metric || ''));
            if (isClosing) tr.className = 'stock-ledger-key-row';
            const num = (v, lbl, extra = '') => `<td class="num tnum${extra}${Number(v) < 0 ? ' bad' : ''}" data-label="${lbl}">${escapeHtml(v)}</td>`;
            tr.innerHTML = `
                <td class="stock-ledger-metric"${note ? ` title="${escapeHtml(note)}"` : ''}>${escapeHtml(label)}${note ? `<span class="stock-ledger-note">${escapeHtml(note)}</span>` : ''}</td>
                ${num(row.pmo, 'PMO yellow')}
                ${num(row.psv, 'PSV white')}
                ${num(row.total, 'Total', ' stock-ledger-total')}
            `;
            tbody.appendChild(tr);
        });
    }

    // Dispatch summary counter
    const dispSummary = document.getElementById('dispatch-summary');
    if (dispSummary) {
        dispSummary.innerText = `Taken to the line today: ${tot.dispatched || 0}`;
    }
}

// Ledger wording from the server ("Bond transfer IN", "Kits Received", "perfomance") in plain sentence case.
const STOCK_KEEP_UPPER = new Set(['PMO', 'PSV', 'ITMS', 'GPS', 'CSV']);
function stockLedgerText(text) {
    const t = stockPlain(text).replace(/perfomance/gi, 'performance');
    let first = true;
    return t.replace(/[A-Za-z][A-Za-z']*/g, w => {
        const up = w.toUpperCase();
        let out = STOCK_KEEP_UPPER.has(up) ? up : w.toLowerCase();
        if (first) { out = out.charAt(0).toUpperCase() + out.slice(1); first = false; }
        return out;
    });
}

let cachedDispatchesList = [];
let cachedMovementsList = [];
let cachedAuditsList = [];
let currentDispatchFilter = 'all';
let currentStockSearchQuery = '';
const STOCK_LIST_MATCH_COUNTS = { dispatch: 0, movements: 0, audit: 0 };

function stockMatchesQuery(fields, query) {
    const q = String(query || '').trim().toLowerCase();
    if (!q) return true;
    const qCompact = q.replace(/\s+/g, '');
    const hay = fields
        .filter(v => v !== null && v !== undefined && v !== '')
        .map(v => String(v))
        .join(' ')
        .toLowerCase();
    if (hay.includes(q)) return true;
    return qCompact.length > 0 && hay.replace(/\s+/g, '').includes(qCompact);
}

function updateStockSearchCount() {
    const countEl = document.getElementById('stock-list-search-count');
    if (!countEl) return;
    if (!currentStockSearchQuery || currentStockMode === 'ledger') {
        countEl.hidden = true;
        countEl.textContent = '';
        return;
    }
    const n = STOCK_LIST_MATCH_COUNTS[currentStockMode] || 0;
    countEl.textContent = `${n} ${n === 1 ? 'match' : 'matches'}`;
    countEl.hidden = false;
}

function onStockListSearchInput(val) {
    currentStockSearchQuery = String(val || '').trim();
    const clearBtn = document.getElementById('btn-stock-search-clear');
    if (clearBtn) {
        clearBtn.style.display = currentStockSearchQuery ? 'inline-flex' : 'none';
    }
    applyDispatchFilter();
    applyMovementsFilter();
    applyAuditsFilter();
}

function clearStockListSearch() {
    const input = document.getElementById('stock-list-search');
    if (input) {
        input.value = '';
        input.focus();
    }
    onStockListSearchInput('');
}

function filterDispatchTable(filterType) {
    currentDispatchFilter = filterType || 'all';
    document.querySelectorAll('.stock-table-filter-pill').forEach(btn => {
        btn.classList.remove('active');
        btn.setAttribute('aria-selected', 'false');
    });
    const filterIds = { all: 'all', valid: 'valid', blocked: 'blocked', unallocated: 'unalloc' };
    const activeBtn = document.getElementById(`btn-filter-disp-${filterIds[currentDispatchFilter] || currentDispatchFilter}`);
    if (activeBtn) {
        activeBtn.classList.add('active');
        activeBtn.setAttribute('aria-selected', 'true');
    }
    applyDispatchFilter();
}

function applyDispatchFilter() {
    const tbody = document.querySelector('#table-stock-dispatch tbody');
    if (!tbody) return;
    tbody.innerHTML = '';

    if (!cachedDispatchesList || cachedDispatchesList.length === 0) {
        STOCK_LIST_MATCH_COUNTS.dispatch = 0;
        updateStockSearchCount();
        const canAdd = typeof hasCap === 'function' ? hasCap('stock.scan', 'stock.edit') : true;
        stockSetEmpty('#table-stock-dispatch', 7, stockEmptyHtml('Nothing taken to the line yet on this day.', canAdd ? 'Scan or paste plates above to dispatch them.' : ''));
        return;
    }

    const filtered = cachedDispatchesList.filter(d => {
        const isBlocked = d.status_code === 'NOT_ON_STOCK' || (d.status_label || '').includes('NOT ON STOCK') || (d.badge_class || '').includes('badge-red');
        const isUnalloc = (d.status_label || '').includes('Unresolved') || (d.status || '').includes('Unresolved') || (d.status_label || '').includes('Discrepancy');
        if (currentDispatchFilter === 'blocked' && !isBlocked) return false;
        if (currentDispatchFilter === 'unallocated' && !isUnalloc) return false;
        if (currentDispatchFilter === 'valid' && (isBlocked || isUnalloc)) return false;

        const statusLabel = stockPlain(d.status_label || d.status || (isBlocked ? 'Not on stock' : 'On the line'));
        return stockMatchesQuery([
            d.registration_number,
            d.kit_code || (d.registration_number ? `IK-${d.registration_number}` : ''),
            d.gps_tracker,
            d.plate_category,
            stockCatLabel(d.plate_category),
            d.partner,
            d.ref,
            statusLabel,
            d.status_label,
            d.status,
            d.status_code,
            d.operator_name,
            d.operator_username,
        ], currentStockSearchQuery);
    });

    STOCK_LIST_MATCH_COUNTS.dispatch = filtered.length;
    updateStockSearchCount();

    if (filtered.length === 0) {
        stockSetEmpty('#table-stock-dispatch', 7, stockEmptyHtml(
            currentStockSearchQuery ? 'No matching plates or kits found.' : 'No plates in this group.',
            currentStockSearchQuery ? 'Try a different plate, kit code, GPS, operator, or status.' : ''
        ));
        return;
    }
    stockMarkFilled('#table-stock-dispatch');

    filtered.forEach((d) => {
        const tr = document.createElement('tr');
        const isBlocked = d.status_code === 'NOT_ON_STOCK' || (d.status_label || '').includes('NOT ON STOCK') || (d.badge_class || '').includes('badge-red');
        const badgeClass = isBlocked ? 'badge-red' : (d.badge_class || (d.status_code === 'NOT_ON_STOCK' ? 'badge-red' : 'badge-green'));
        const statusLabel = stockPlain(d.status_label || d.status || (isBlocked ? 'Not on stock' : 'On the line'));
        const statusTone = /red|danger/.test(badgeClass) ? 'bad' : '';
        tr.innerHTML = `
            <td class="muted tnum">${escapeHtml((d.dispatched_at || '').substring(11, 16))}</td>
            <td>${stockPlateChip(d.registration_number, d.plate_category, isBlocked ? 'bad' : '')}</td>
            <td>${escapeHtml(stockCatLabel(d.plate_category))}</td>
            <td class="tnum">${escapeHtml(d.kit_code || `IK-${d.registration_number}`)}</td>
            <td class="tnum">${escapeHtml(d.gps_tracker || '-')}</td>
            <td class="${statusTone}">${escapeHtml(statusLabel)}</td>
            <td class="muted">${escapeHtml(d.operator_name || d.operator_username || '-')}</td>
        `;
        tr.className = 'stock-click';
        tr.onclick = () => inspectPlate(d.registration_number, null, { recordBlocked: false });
        tbody.appendChild(tr);
    });
}

function renderDispatchesTable(dispatches) {
    cachedDispatchesList = dispatches || [];

    // Calculate pill metrics
    const totalCount = cachedDispatchesList.length;
    let blockedCount = 0;
    let unallocCount = 0;

    cachedDispatchesList.forEach(d => {
        const isBlocked = d.status_code === 'NOT_ON_STOCK' || (d.status_label || '').includes('NOT ON STOCK') || (d.badge_class || '').includes('badge-red');
        const isUnalloc = (d.status_label || '').includes('Unresolved') || (d.status || '').includes('Unresolved') || (d.status_label || '').includes('Discrepancy');
        if (isBlocked) blockedCount++;
        else if (isUnalloc) unallocCount++;
    });
    const validCount = Math.max(0, totalCount - blockedCount - unallocCount);

    setTextSafe('count-disp-all', totalCount);
    setTextSafe('count-disp-valid', validCount);
    setTextSafe('count-disp-blocked', blockedCount);
    setTextSafe('count-disp-unalloc', unallocCount);

    applyDispatchFilter();
}

function applyMovementsFilter() {
    const tbody = document.querySelector('#table-stock-movements tbody');
    if (!tbody) return;
    tbody.innerHTML = '';

    if (!cachedMovementsList || cachedMovementsList.length === 0) {
        STOCK_LIST_MATCH_COUNTS.movements = 0;
        updateStockSearchCount();
        stockSetEmpty('#table-stock-movements', 7, stockEmptyHtml('No deliveries, returns or transfers on this day.'));
        return;
    }

    const typeNames = { DELIVERY: 'Delivery in', RETURN: 'Line return', TRANSFER_IN: 'Bond transfer in', TRANSFER_OUT: 'Bond transfer out' };
    const filtered = cachedMovementsList.filter(m => {
        const platesText = Array.isArray(m.plates) ? m.plates.join(' ') : (m.plates || '');
        const sampleText = m.sample_plates || '';
        const kitCodes = [sampleText, platesText]
            .join(',')
            .split(/[,\s]+/)
            .map(p => p.trim())
            .filter(Boolean)
            .map(p => `IK-${p}`)
            .join(' ');
        return stockMatchesQuery([
            sampleText,
            platesText,
            kitCodes,
            m.kit_code,
            m.gps_tracker,
            m.type,
            typeNames[m.type],
            stockPlain(m.type),
            m.category,
            stockCatLabel(m.category),
            m.partner,
            stockPlain(m.partner),
            m.ref,
            m.operator_name,
            m.operator_username,
            m.status,
            m.time,
        ], currentStockSearchQuery);
    });

    STOCK_LIST_MATCH_COUNTS.movements = filtered.length;
    updateStockSearchCount();

    if (filtered.length === 0) {
        stockSetEmpty('#table-stock-movements', 7, stockEmptyHtml(
            'No matching deliveries, returns or transfers found.',
            'Try a different plate, partner, reference, or type.'
        ));
        return;
    }
    stockMarkFilled('#table-stock-movements');

    filtered.forEach((m) => {
        const tr = document.createElement('tr');
        const samples = String(m.sample_plates || '').split(',').map(x => x.trim()).filter(Boolean);
        const sampleHtml = samples.length
            ? samples.slice(0, 3).map(x => stockPlateChip(x, m.category)).join(' ') + (samples.length > 3 ? ` <span class="muted">+${samples.length - 3}</span>` : '')
            : '<span class="muted">-</span>';
        tr.innerHTML = `
            <td class="muted tnum">${escapeHtml(m.time)}</td>
            <td>${escapeHtml(typeNames[m.type] || stockPlain(m.type))}</td>
            <td>${escapeHtml(stockCatLabel(m.category))}</td>
            <td>${escapeHtml(stockPlain(m.partner || '-'))}</td>
            <td class="tnum">${escapeHtml(m.ref || '-')}</td>
            <td class="tnum num">${escapeHtml(m.count)}</td>
            <td class="stock-samples">${sampleHtml}</td>
        `;
        tr.className = 'stock-click';
        if (m.sample_plates) {
            const firstPlate = m.sample_plates.split(',')[0].trim();
            if (firstPlate) tr.onclick = () => inspectPlate(firstPlate);
        }
        tbody.appendChild(tr);
    });
}

function renderMovementsTable(movements) {
    cachedMovementsList = movements || [];
    applyMovementsFilter();
}

function applyAuditsFilter() {
    const tbody = document.querySelector('#table-stock-audit tbody');
    if (!tbody) return;
    tbody.innerHTML = '';

    if (!cachedAuditsList || cachedAuditsList.length === 0) {
        STOCK_LIST_MATCH_COUNTS.audit = 0;
        updateStockSearchCount();
        const canAdd = typeof hasCap === 'function' ? hasCap('stock.scan', 'stock.edit') : true;
        stockSetEmpty('#table-stock-audit', 6, stockEmptyHtml('No plates counted on this day yet.', canAdd ? 'Scan or paste the boxes in the safe room above.' : ''));
        return;
    }

    const filtered = cachedAuditsList.filter(a => stockMatchesQuery([
        a.plate,
        a.kit_code || (a.plate ? `IK-${a.plate}` : ''),
        a.gps_tracker,
        a.front_ble,
        a.rear_ble,
        a.category,
        stockCatLabel(a.category),
        a.partner,
        a.ref,
        a.operator_name,
        a.operator_username,
        a.status,
        a.status_label,
        'Counted',
    ], currentStockSearchQuery));

    STOCK_LIST_MATCH_COUNTS.audit = filtered.length;
    updateStockSearchCount();

    if (filtered.length === 0) {
        stockSetEmpty('#table-stock-audit', 6, stockEmptyHtml(
            'No matching counted kits found.',
            'Try a different plate, kit code, GPS tracker, or beacon.'
        ));
        return;
    }
    stockMarkFilled('#table-stock-audit');

    filtered.forEach((a) => {
        const tr = document.createElement('tr');
        tr.innerHTML = `
            <td>${stockPlateChip(a.plate, a.category)}</td>
            <td>Counted</td>
            <td class="tnum">${escapeHtml(a.kit_code || `IK-${a.plate}`)}</td>
            <td class="tnum">${escapeHtml(a.gps_tracker || '-')}</td>
            <td class="tnum muted">${escapeHtml(a.front_ble || '-')}</td>
            <td class="tnum muted">${escapeHtml(a.rear_ble || '-')}</td>
        `;
        tr.className = 'stock-click';
        tr.onclick = () => inspectPlate(a.plate);
        tbody.appendChild(tr);
    });
}

function renderAuditsTable(audits) {
    cachedAuditsList = audits || [];
    applyAuditsFilter();
}

// -----------------------------------------------------------------------------
// Shift Date Navigation
// -----------------------------------------------------------------------------

function parseDateSuffix(suffix) {
    if (!suffix || suffix.length !== 6) return new Date();
    const dd = Number.parseInt(suffix.substring(0, 2), 10);
    const mm = Number.parseInt(suffix.substring(2, 4), 10) - 1;
    const yy = Number.parseInt(suffix.substring(4, 6), 10);
    return new Date(2000 + yy, mm, dd);
}

function formatDateSuffix(date) {
    const dd = String(date.getDate()).padStart(2, '0');
    const mm = String(date.getMonth() + 1).padStart(2, '0');
    const yy = String(date.getFullYear()).substring(2);
    return `${dd}${mm}${yy}`;
}

async function getShiftDates() {
    if (cachedShiftDates) return cachedShiftDates;
    try {
        const res = await fetch('/api/stock/shift/dates/');
        const data = await res.json();
        if (data.success && data.dates) {
            cachedShiftDates = data.dates;
            return cachedShiftDates;
        }
    } catch (e) {
        console.error('getShiftDates error:', e);
    }
    return [];
}

async function navigateStockDay(direction) {
    const dates = await getShiftDates();
    if (!dates || dates.length === 0) {
        const d = parseDateSuffix(currentStockDateSuffix);
        d.setDate(d.getDate() + (direction === 'prev' ? -1 : 1));
        currentStockDateSuffix = formatDateSuffix(d);
        await refreshStockLedger();
        return;
    }

    const current = currentStockDateSuffix || formatDateSuffix(new Date());
    const idx = dates.indexOf(current);

    if (idx === -1) {
        if (direction === 'prev') {
            currentStockDateSuffix = dates[0] || current;
        }
    } else {
        if (direction === 'prev') {
            if (idx + 1 < dates.length) currentStockDateSuffix = dates[idx + 1];
        } else {
            if (idx - 1 >= 0) currentStockDateSuffix = dates[idx - 1];
            else currentStockDateSuffix = '';
        }
    }
    if (typeof setGlobalShiftDate === 'function' && currentStockDateSuffix) {
        void setGlobalShiftDate(currentStockDateSuffix);
    } else {
        await refreshStockLedger();
    }
}

function stockPrevDay() {
    void navigateStockDay('prev');
}

function stockNextDay() {
    void navigateStockDay('next');
}

function stockToday() {
    if (typeof setGlobalShiftDate === 'function') {
        void setGlobalShiftDate('today');
    } else {
        currentStockDateSuffix = '';
        void refreshStockLedger();
    }
}

/**
 * Opening the Plate stock screen: load the stock for the working day already chosen in the day bar,
 * quietly. (It used to reset the working day to today on every visit.)
 */
async function loadStockForWorkingDay() {
    if (typeof workingDaySuffix === 'function') {
        const sfx = workingDaySuffix();
        if (sfx) currentStockDateSuffix = sfx;
    }
    try {
        await refreshStockLedger();
        if (typeof fetchStockDetails === 'function') await fetchStockDetails();
        if (typeof checkShiftBlockedPlates === 'function') await checkShiftBlockedPlates(true, false);
    } catch (e) {
        console.warn('Plate stock load:', e);
    }
}
window.loadStockForWorkingDay = loadStockForWorkingDay;

function updateStockActiveShiftDisplay(activeShift) {
    if (!activeShift) return;
    const badge = document.getElementById('stock-active-shift-badge');
    if (badge) {
        badge.textContent = activeShift.formatted_date ? `${activeShift.formatted_date} (${activeShift.suffix})` : (activeShift.display || activeShift.suffix || 'Live Shift');
    }
}

// React immediately to global shift date changes
window.addEventListener('shiftDateChanged', (e) => {
    const detail = e.detail;
    if (detail) {
        updateStockActiveShiftDisplay(detail);
        if (detail.suffix && detail.suffix !== currentStockDateSuffix) {
            currentStockDateSuffix = detail.suffix;
            void refreshStockLedger();
        }
    }
});


// -----------------------------------------------------------------------------
// Quick Count Inbound Delivery (Bulk intake by quantity)
// -----------------------------------------------------------------------------

function openQuickDeliveryModal() {
    const qtyInput = document.getElementById('quick-delivery-quantity');
    if (qtyInput) qtyInput.value = '';

    const catSelect = document.getElementById('quick-delivery-category');
    if (catSelect) {
        catSelect.value = (typeof currentStockCategory !== 'undefined' && currentStockCategory) ? currentStockCategory : 'PSV';
    }

    const dateInput = document.getElementById('quick-delivery-date');
    if (dateInput) {
        dateInput.value = currentStockDateSuffix || '';
    }

    const refInput = document.getElementById('quick-delivery-ref');
    if (refInput) refInput.value = '';

    const notesInput = document.getElementById('quick-delivery-notes');
    if (notesInput) notesInput.value = '';

    const autoKitsChk = document.getElementById('quick-delivery-autokits');
    if (autoKitsChk) autoKitsChk.checked = true;

    if (typeof openModal === 'function') {
        openModal('modal-quick-delivery');
    } else {
        const m = document.getElementById('modal-quick-delivery');
        if (m) m.classList.add('active');
    }

    if (qtyInput) {
        setTimeout(() => qtyInput.focus(), 120);
    }
}

function closeQuickDeliveryModal() {
    if (typeof closeModal === 'function') {
        closeModal('modal-quick-delivery');
    } else {
        const m = document.getElementById('modal-quick-delivery');
        if (m) m.classList.remove('active');
    }
}

async function submitQuickDelivery() {
    const qtyInput = document.getElementById('quick-delivery-quantity');
    const catSelect = document.getElementById('quick-delivery-category');
    const supInput = document.getElementById('quick-delivery-supplier');
    const refInput = document.getElementById('quick-delivery-ref');
    const dateInput = document.getElementById('quick-delivery-date');
    const notesInput = document.getElementById('quick-delivery-notes');
    const autoKitsChk = document.getElementById('quick-delivery-autokits');
    const submitBtn = document.getElementById('btn-submit-quick-delivery');

    const quantity = parseInt(qtyInput ? qtyInput.value : '0', 10);
    if (!quantity || quantity <= 0) {
        notify('Please enter a valid quantity of plates to deliver.', 'warning');
        if (qtyInput) qtyInput.focus();
        return;
    }

    const payload = {
        quantity: quantity,
        plate_category: catSelect ? catSelect.value : 'PSV',
        supplier: (supInput && supInput.value.trim()) ? supInput.value.trim() : 'Factory / Central Depot',
        paper_note_reference: refInput ? refInput.value.trim() : '',
        target_date_suffix: (dateInput && dateInput.value.trim()) ? dateInput.value.trim() : (currentStockDateSuffix || ''),
        notes: notesInput ? notesInput.value.trim() : '',
        auto_create_kits: autoKitsChk ? autoKitsChk.checked : true,
    };

    try {
        if (submitBtn) {
            submitBtn.disabled = true;
            submitBtn.innerText = 'Saving...';
        }

        const res = await fetch('/api/stock/delivery/', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload),
        });
        const data = await res.json();

        if (data.success) {
            notify(`Delivery of ${data.plates_count || quantity} ${stockCatLabel(payload.plate_category)} plates recorded.`, 'success');
            setStockFeedback(`Delivery of ${data.plates_count || quantity} ${stockCatLabel(payload.plate_category)} plates recorded under ${data.delivery_number || 'a delivery note'}.`, 'good');
            closeQuickDeliveryModal();
            await refreshStockLedger();
        } else {
            notify(`Delivery recording failed: ${data.error || 'Server error'}`, 'error');
        }
    } catch (e) {
        notify(`Network error: ${e.message}`, 'error');
    } finally {
        if (submitBtn) {
            submitBtn.disabled = false;
            submitBtn.innerHTML = `${typeof icon === 'function' ? icon('add') : ''} Record delivery`;
        }
    }
}

// -----------------------------------------------------------------------------
// Daily Stock Ledger Edit & Overrides (9-Row Full Metric Editor)
// -----------------------------------------------------------------------------

let editLedgerClosingEdited = false;

function onEditLedgerClosingInput(source) {
    editLedgerClosingEdited = true;
    if (source === 'psv' || source === 'pmo') {
        const closePsvEl = document.getElementById('edit-ledger-close-psv');
        const closePmoEl = document.getElementById('edit-ledger-close-pmo');
        const closeTotEl = document.getElementById('edit-ledger-close-total');
        const psvRaw = closePsvEl ? closePsvEl.value.trim() : '';
        const pmoRaw = closePmoEl ? closePmoEl.value.trim() : '';
        if (closeTotEl) {
            if (psvRaw === '' && pmoRaw === '') {
                closeTotEl.value = '';
            } else {
                const psv = parseInt(psvRaw || '0', 10) || 0;
                const pmo = parseInt(pmoRaw || '0', 10) || 0;
                closeTotEl.value = psv + pmo;
            }
        }
    }
    calcEditLedgerTotals();
}

function openEditLedgerModal() {
    editLedgerClosingEdited = false;
    const dateInput = document.getElementById('edit-ledger-date');
    if (dateInput) {
        dateInput.value = currentStockDateSuffix || '';
    }

    prefillEditLedgerFromCurrent();

    if (typeof openModal === 'function') {
        openModal('modal-edit-ledger');
    } else {
        const m = document.getElementById('modal-edit-ledger');
        if (m) m.classList.add('active');
    }
}

function closeEditLedgerModal() {
    if (typeof closeModal === 'function') {
        closeModal('modal-edit-ledger');
    } else {
        const m = document.getElementById('modal-edit-ledger');
        if (m) m.classList.remove('active');
    }
}

function prefillEditLedgerFromCurrent() {
    editLedgerClosingEdited = false;
    if (!lastReconData) {
        calcEditLedgerTotals();
        return;
    }

    const rep = lastReconData.report_table || {};
    const rows = rep.rows || [];

    function findRow(name) {
        return rows.find(r => (r.metric || '').toLowerCase().includes(name.toLowerCase())) || {};
    }

    const openRow = findRow('Opening Balance');
    const rcvRow = findRow('Kits Received') || findRow('Received');
    const schedRow = findRow('Target') || findRow('Scheduled');
    const instRow = findRow('Installed');
    const trinRow = findRow('Transfer In');
    const troutRow = findRow('Transfer Out');
    const physRow = findRow('Physical');

    function setField(id, val) {
        const el = document.getElementById(id);
        if (el) el.value = (val !== undefined && val !== null) ? val : '';
    }

    setField('edit-ledger-open-pmo', openRow.pmo);
    setField('edit-ledger-open-psv', openRow.psv);

    setField('edit-ledger-recv-pmo', rcvRow.pmo);
    setField('edit-ledger-recv-psv', rcvRow.psv);

    setField('edit-ledger-sched-pmo', schedRow.pmo);
    setField('edit-ledger-sched-psv', schedRow.psv);
    setField('edit-ledger-sched-total', schedRow.total);

    setField('edit-ledger-inst-pmo', instRow.pmo);
    setField('edit-ledger-inst-psv', instRow.psv);

    setField('edit-ledger-trin-pmo', trinRow.pmo);
    setField('edit-ledger-trin-psv', trinRow.psv);

    setField('edit-ledger-trout-pmo', troutRow.pmo);
    setField('edit-ledger-trout-psv', troutRow.psv);

    const closeRow = findRow('Closing Balance') || findRow('Closing Stock') || findRow('Closing');
    setField('edit-ledger-close-pmo', closeRow.pmo);
    setField('edit-ledger-close-psv', closeRow.psv);
    setField('edit-ledger-close-total', closeRow.total);

    setField('edit-ledger-returned', lastReconData.returned_count !== undefined ? lastReconData.returned_count : (lastReconData.total ? lastReconData.total.returned : ''));
    setField('edit-ledger-physical', physRow.total !== undefined ? physRow.total : (lastReconData.total ? lastReconData.total.physical_count : ''));

    const notesEl = document.getElementById('edit-ledger-notes');
    if (notesEl && lastReconData.notes) {
        notesEl.value = lastReconData.notes;
    }

    calcEditLedgerTotals();
}

function calcEditLedgerTotals() {
    function getVal(id) {
        const el = document.getElementById(id);
        if (!el || el.value === '') return 0;
        const n = parseInt(el.value, 10);
        return isNaN(n) ? 0 : n;
    }

    function setTotal(id, val) {
        const el = document.getElementById(id);
        if (el) el.innerText = (val || 0).toLocaleString();
    }

    const openPmo = getVal('edit-ledger-open-pmo');
    const openPsv = getVal('edit-ledger-open-psv');
    setTotal('edit-ledger-open-total', openPmo + openPsv);

    const rcvPmo = getVal('edit-ledger-recv-pmo');
    const rcvPsv = getVal('edit-ledger-recv-psv');
    setTotal('edit-ledger-recv-total', rcvPmo + rcvPsv);

    const schedPmo = getVal('edit-ledger-sched-pmo');
    const schedPsv = getVal('edit-ledger-sched-psv');
    const schedTotEl = document.getElementById('edit-ledger-sched-total');
    if (schedTotEl && !schedTotEl.value && (schedPmo > 0 || schedPsv > 0)) {
        schedTotEl.value = schedPmo + schedPsv;
    }

    const instPmo = getVal('edit-ledger-inst-pmo');
    const instPsv = getVal('edit-ledger-inst-psv');
    setTotal('edit-ledger-inst-total', instPmo + instPsv);

    const trinPmo = getVal('edit-ledger-trin-pmo');
    const trinPsv = getVal('edit-ledger-trin-psv');
    setTotal('edit-ledger-trin-total', trinPmo + trinPsv);

    const troutPmo = getVal('edit-ledger-trout-pmo');
    const troutPsv = getVal('edit-ledger-trout-psv');
    setTotal('edit-ledger-trout-total', troutPmo + troutPsv);

    const closePmoEl = document.getElementById('edit-ledger-close-pmo');
    const closePsvEl = document.getElementById('edit-ledger-close-psv');
    const closeTotEl = document.getElementById('edit-ledger-close-total');
    if (!editLedgerClosingEdited) {
        const calcClosePmo = openPmo + rcvPmo + trinPmo - troutPmo - instPmo;
        const calcClosePsv = openPsv + rcvPsv + trinPsv - troutPsv - instPsv;
        if (closePmoEl) closePmoEl.value = calcClosePmo;
        if (closePsvEl) closePsvEl.value = calcClosePsv;
        if (closeTotEl) closeTotEl.value = calcClosePmo + calcClosePsv;
    } else {
        const closePmo = getVal('edit-ledger-close-pmo');
        const closePsv = getVal('edit-ledger-close-psv');
        if (closeTotEl && !closeTotEl.value && (closePmo > 0 || closePsv > 0)) {
            closeTotEl.value = closePmo + closePsv;
        }
    }
}

async function submitEditLedger() {
    const submitBtn = document.getElementById('btn-submit-edit-ledger');
    const dateInput = document.getElementById('edit-ledger-date');
    const bondSelect = document.getElementById('edit-ledger-bond');

    function optInt(id) {
        const el = document.getElementById(id);
        if (!el || el.value.trim() === '') return null;
        const n = parseInt(el.value, 10);
        return isNaN(n) ? null : n;
    }

    const payload = {
        target_date_suffix: (dateInput && dateInput.value.trim()) ? dateInput.value.trim() : (currentStockDateSuffix || ''),
        storage_bond_name: (bondSelect && bondSelect.value) ? bondSelect.value : ((window.activeBond && (window.activeBond.name || window.activeBond.code)) || ''),
        opening_balance_pmo: optInt('edit-ledger-open-pmo'),
        opening_balance_psv: optInt('edit-ledger-open-psv'),
        kits_received_pmo: optInt('edit-ledger-recv-pmo'),
        kits_received_psv: optInt('edit-ledger-recv-psv'),
        scheduled_pmo: optInt('edit-ledger-sched-pmo'),
        scheduled_psv: optInt('edit-ledger-sched-psv'),
        scheduled_total: optInt('edit-ledger-sched-total'),
        kits_installed_pmo: optInt('edit-ledger-inst-pmo'),
        kits_installed_psv: optInt('edit-ledger-inst-psv'),
        bond_transfer_in_pmo: optInt('edit-ledger-trin-pmo'),
        bond_transfer_in_psv: optInt('edit-ledger-trin-psv'),
        bond_transfer_out_pmo: optInt('edit-ledger-trout-pmo'),
        bond_transfer_out_psv: optInt('edit-ledger-trout-psv'),
        closing_balance_pmo: editLedgerClosingEdited ? optInt('edit-ledger-close-pmo') : null,
        closing_balance_psv: editLedgerClosingEdited ? optInt('edit-ledger-close-psv') : null,
        closing_stock: editLedgerClosingEdited ? optInt('edit-ledger-close-total') : null,
        explicit_closing_override: Boolean(editLedgerClosingEdited),
        returned_count: optInt('edit-ledger-returned'),
        physical_count: optInt('edit-ledger-physical'),
        notes: (document.getElementById('edit-ledger-notes') || {}).value || '',
    };

    try {
        if (submitBtn) {
            submitBtn.disabled = true;
            submitBtn.innerText = 'Saving...';
        }

        const res = await fetch('/api/stock/ledger/entry/', {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json',
                'X-CSRFToken': getStockCsrfToken(),
            },
            body: JSON.stringify(payload),
        });
        const data = await res.json();

        if (data.success) {
            notify('Ledger saved.', 'success');
            closeEditLedgerModal();
            await refreshStockLedger();
        } else {
            notify(`Failed to save ledger overrides: ${data.error || 'Server error'}`, 'error');
        }
    } catch (e) {
        notify(`Network error: ${e.message}`, 'error');
    } finally {
        if (submitBtn) {
            submitBtn.disabled = false;
            submitBtn.innerText = 'Save ledger';
        }
    }
}

// -----------------------------------------------------------------------------
// Email Stock Reconciliation Report Modal
// -----------------------------------------------------------------------------

function openEmailStockReportModal() {
    const menu = document.getElementById('stock-export-dropdown');
    if (menu) menu.style.display = 'none';
    const dateInput = document.getElementById('email-stock-date');
    if (dateInput) {
        // Opened from Reports before Plate stock: fall back to the working day.
        dateInput.value = currentStockDateSuffix || (typeof workingDaySuffix === 'function' ? (workingDaySuffix() || '') : '');
    }

    const recipInput = document.getElementById('email-stock-recipients');
    if (recipInput) recipInput.value = '';

    const notesInput = document.getElementById('email-stock-notes');
    if (notesInput) notesInput.value = '';

    const chkOp = document.getElementById('email-stock-chk-operator');
    if (chkOp) chkOp.checked = true;

    const chkItms = document.getElementById('email-stock-chk-itms');
    if (chkItms) chkItms.checked = true;

    if (typeof openModal === 'function') {
        openModal('modal-email-stock-report');
    } else {
        const m = document.getElementById('modal-email-stock-report');
        if (m) m.classList.add('active');
    }
}

function closeEmailStockReportModal() {
    if (typeof closeModal === 'function') {
        closeModal('modal-email-stock-report');
    } else {
        const m = document.getElementById('modal-email-stock-report');
        if (m) m.classList.remove('active');
    }
}

async function submitEmailStockReport() {
    const submitBtn = document.getElementById('btn-submit-email-stock');
    const dateInput = document.getElementById('email-stock-date');
    const recipInput = document.getElementById('email-stock-recipients');
    const notesInput = document.getElementById('email-stock-notes');
    const chkOp = document.getElementById('email-stock-chk-operator');
    const chkItms = document.getElementById('email-stock-chk-itms');

    const rawRecipients = recipInput ? recipInput.value.trim() : '';
    const recipientsList = rawRecipients
        ? rawRecipients.split(/[,;]+/).map(r => r.trim()).filter(r => r.includes('@'))
        : [];

    const payload = {
        target_date_suffix: (dateInput && dateInput.value.trim()) ? dateInput.value.trim() : (currentStockDateSuffix || ''),
        recipients: recipientsList,
        include_operator_email: chkOp ? chkOp.checked : true,
        include_itms_email: chkItms ? chkItms.checked : true,
        notes: notesInput ? notesInput.value.trim() : '',
    };

    try {
        if (submitBtn) {
            submitBtn.disabled = true;
            submitBtn.innerText = 'Sending...';
        }

        const res = await fetch('/api/stock/report/email/', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload),
        });
        const data = await res.json();

        if (data.success) {
            const count = (data.recipients && data.recipients.length) ? data.recipients.length : 1;
            notify(`Stock report emailed to ${count} ${count === 1 ? 'person' : 'people'}.`, 'success');
            closeEmailStockReportModal();
        } else {
            notify(`Failed to send report email: ${data.error || 'Server error'}`, 'error');
        }
    } catch (e) {
        notify(`Network error: ${e.message}`, 'error');
    } finally {
        if (submitBtn) {
            submitBtn.disabled = false;
            submitBtn.innerHTML = `${typeof icon === 'function' ? icon('mail') : ''} Send email`;
        }
    }
}


// -----------------------------------------------------------------------------
// Clipboard & Inspection Helpers
// -----------------------------------------------------------------------------

function copyCurrentInspectorPlate() {
    const el = document.getElementById('ins-plate');
    if (el && el.innerText && el.innerText.trim()) {
        copyTextToClipboard(el.innerText.trim(), 'Plate Number');
    }
}

function copyTextToClipboard(text, label = 'Text') {
    if (!text || text === '-' || text === '---') return;
    if (navigator && navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(text).then(() => {
            if (typeof notify === 'function') notify(`${label} copied.`, 'info');
        }).catch(() => {
            fallbackCopy(text, label);
        });
    } else {
        fallbackCopy(text, label);
    }
}

function fallbackCopy(text, label) {
    try {
        const ta = document.createElement('textarea');
        ta.value = text;
        ta.style.position = 'fixed';
        ta.style.opacity = '0';
        document.body.appendChild(ta);
        ta.select();
        document.execCommand('copy');
        document.body.removeChild(ta);
        if (typeof notify === 'function') notify(`${label} copied.`, 'info');
    } catch (e) {
        console.error('Copy fallback failed:', e);
    }
}

// v1.3.2: the working day bar drives Stock.
window.addEventListener("shiftDateChanged", (e) => {
    if (e && e.detail && e.detail.suffix) {
        currentStockDateSuffix = e.detail.suffix;
        if (typeof refreshStockLedger === "function") void refreshStockLedger();
    }
});

