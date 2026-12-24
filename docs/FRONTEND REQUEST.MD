# Frontend Requests & UI Integration Tasks

This document tracks all frontend tasks, UI component requests, and template/JS specifications requested by the Backend & DevOps team for integration with backend REST endpoints.

---

## 1. Feature: Replace Image & Delete Pair UI Components - [COMPLETED]

The backend endpoints and frontend UI templates, modals, CSS styling, and client-side JavaScript controllers for **Replace Image** and **Delete Pair** are fully implemented and verified:

### 1.1 Queue Tab: Replace Photo & Delete Pair Buttons
- **Files**:
  - `core/templates/core/tabs/tab_queue.html`
  - `core/static/core/js/tab_queue.js`
- **Requirements**:
  1. **Replace Photo Buttons**:
     - Inside the Front and Rear evidence photo cards, add a "Replace" button next to the orientation label:
       `<button type="button" class="btn btn-secondary btn-replace-photo" onclick="openReplaceImageModal('front')">🔁 Replace</button>`
       `<button type="button" class="btn btn-secondary btn-replace-photo" onclick="openReplaceImageModal('rear')">🔁 Replace</button>`
  2. **Delete Pair Button**:
     - In the operator decision bar, add a "Delete Pair" button:
       `<button class="btn-decision btn-danger" id="btn-action-delete" onclick="openDeletePairModal()" title="Delete pair and purge evidence files">🗑️ Delete Pair</button>`
  3. **Queue JS Controller (`tab_queue.js`)**:
     - Implement `openDeletePairModal()` and `confirmDeletePair()`:
       - Sends POST to `/api/pairs/${selectedPairId}/action/` with `action=delete_pair&purge_files=true`.
       - Optimistically removes pair from `pairsData` array, selects next pair in queue, and decrements queue count.
     - Implement `openReplaceImageModal(side)`:
       - Fetches candidates from `/api/batches/${batchId}/candidates/` when opening "Pick from Batch" tab.
       - Sends POST to `/api/pairs/${selectedPairId}/action/` with `action=replace_image&side=${side}&source=upload` (with FormData) or `source=batch&image_id=${id}`.
       - Updates the current pair image in-place upon success.

### 1.2 Batch Tab: Photo Card Replace Button
- **Files**:
  - `core/templates/core/tabs/tab_batches.html`
  - `core/static/core/js/tab_batches.js`
- **Requirements**:
  - In each batch photo card in the expanded photo grid, add a "Replace Photo" action button.
  - Clicking it opens `modal-replace-image` pre-targeted to `POST /api/images/${imageId}/replace/`.
  - Refreshes the photo card and plate badge dynamically upon successful replacement.

### 1.3 Modals: Confirmation & File Picker
- **File**: `core/templates/core/modals.html`
- **Requirements**:
  1. **Delete Pair Confirmation Modal** (`modal-delete-pair`):
     - Displays confirmation message with soft-delete explanation.
     - Includes checkbox: *"Purge heavy image files from vault storage"* (checked by default).
     - Action buttons: *"Confirm Delete & Purge"* (red) and *"Cancel"*.
  2. **Replace Image Modal** (`modal-replace-image`):
     - Dual-tab selector:
       - Tab A: **Upload New File** (drag-and-drop dropzone or file input).
       - Tab B: **Pick from Batch** (grid of candidate thumbnails loaded from `/api/batches/<batch_id>/candidates/`, with orientation and unassigned filter toggles).
     - Checkbox: *"Purge old image file from disk to free storage"* (checked by default).
     - Submit button: *"Replace Photo"*.

---

## 2. Frontend Refactoring & Architecture Requests (Ledger)

| ID | Component / File | Description & Concern | Priority | Status |
| :--- | :--- | :--- | :--- | :--- |
| **FR-01** | `mobile_companion.js` | **IndexedDB Storage Extraction**: Extract raw IndexedDB database transactions (`openOutboxDB`, `savePhotoToOutbox`, `drainOutboxQueue`) into a dedicated `services/outboxStorage.js` service module. | Medium | Identified |
| **FR-02** | `mobile_companion.js` | **Image Compression & Canvas Pipeline**: Separate client-side canvas resizing (`compressImageForUpload`) and Laplacian sharpness estimator into an isolated `services/imageProcessor.js` worker/module. | Low | Identified |
| **FR-03** | `mobile_companion.js` | **Web Audio Synthesizer**: Move Web Audio API tone synthesis (`playScanBeep`) into a reusable sound utility (`utils/audioEffects.js`). | Low | Identified |
| **FR-04** | `mobile_companion.js` | **Stock API Centralization**: Centralize scattered stock endpoints (`/api/stock/dispatch/`, `delivery`, `return`, `audit`) into a dedicated `api/stockClient.js` with structured response envelopes and error types. | Medium | Identified |

---

## Architecture Principles for Frontend Refactoring

1. **Separation of Presentation & Business Logic**:
   - UI templates (`.html`) should contain strictly presentation markup and ARIA accessibility attributes.
   - Event listeners and DOM bindings belong in view controllers (`tab_*.js`, `mobile_companion.js`).
   - Business calculations, validation rules, and offline queue storage belong in dedicated services or client state stores.
2. **Data Layer / API Client Isolation**:
   - Direct `fetch()` calls scattered across UI rendering functions should be centralized into dedicated API client wrappers with uniform error handling and retry mechanisms.
3. **State Management**:
   - Shared client state (e.g. current batch, selected pair, queue filters) should use an observable or deterministic state store rather than relying on DOM element attributes.
---

## 3. Feature: Stock Monitoring Tool - Manual Entry & Report Email UI Integration - [COMPLETED]

The frontend UI templates, modals, CSS styling, and client-side JavaScript controllers for **Quick Count Inbound Delivery**, **Direct Ledger Entry / Overrides (9-Row Full Metric Editor)**, and **Report Email Dispatch** are fully implemented and verified:

### 3.1 Implemented Components & Files
- **Modals (`core/templates/core/modals.html`)**:
  - `#modal-quick-delivery`: Fast safe-room bulk intake by quantity and category (PSV/PMO) with waybill ref and auto-provisioning option.
  - `#modal-edit-ledger`: Full 9-row direct numeric override editor for Opening, Received, Scheduled, Installed, Transfers In/Out, and Physical Count, with auto-fill from current shift and live calculated totals.
  - `#modal-email-stock-report`: Official reconciliation report email dispatch with recipient list, operator/ITMS account inclusion toggles, and shift notes.
- **Stock Tab Navigation & Action Strips (`core/templates/core/tabs/tab_stock.html`)**:
  - Universal Command Bar: Added `[📦 Quick Delivery]` button next to `[📋 Paste]`.
  - Mode 2 (Movements) action bar: Added `[📦 Quick Delivery]` button for fast inbound intake without scanning.
  - Mode 4 (Ledger) action bar: Added `[✏️ Edit Ledger (9-Row Overrides)]` and `[📧 Email Report]` buttons alongside `[✎ Opening & Target]` and `[📊 Export Reconciliation CSV]`.
- **View Controller (`core/static/core/js/tab_stock.js`)**:
  - `openQuickDeliveryModal()`, `closeQuickDeliveryModal()`, `submitQuickDelivery()`: Dispatches to `POST /api/stock/delivery/`, refreshes ledger and movement metrics.
  - `openEditLedgerModal()`, `closeEditLedgerModal()`, `prefillEditLedgerFromCurrent()`, `calcEditLedgerTotals()`, `submitEditLedger()`: Pre-fills metrics from `lastReconData`, computes row totals, and dispatches to `POST /api/stock/ledger/entry/`.
  - `openEmailStockReportModal()`, `closeEmailStockReportModal()`, `submitEmailStockReport()`: Dispatches to `POST /api/stock/report/email/` and notifies recipient count.
- **Cache Busting (`core/templates/core/base.html`)**:
  - Bumpered `tab_stock.js?v=14`.

### 3.2 Endpoint Specifications

#### A. Inbound Count Delivery (`POST /api/stock/delivery/`)
- **Payload (`application/json` or `multipart/form-data`)**:
  ```json
  {
    "quantity": 200,
    "plate_category": "PSV",
    "supplier": "Factory / Central Depot",
    "paper_note_reference": "DN-89211",
    "target_date_suffix": "181026",
    "notes": "Morning bulk delivery"
  }
  ```
- **Response**:
  ```json
  {
    "success": true,
    "delivery_number": "DN-261018-01",
    "plates_count": 200,
    "plate_category": "PSV",
    "reconciliation": { ... }
  }
  ```

#### B. Direct Ledger Entry / Overrides (`POST /api/stock/ledger/entry/`)
- **Payload (`application/json`)**:
  ```json
  {
    "target_date_suffix": "181026",
    "storage_bond_name": "AGM / SPIRO",
    "opening_balance_pmo": 90,
    "opening_balance_psv": 857,
    "kits_received_pmo": 0,
    "kits_received_psv": 200,
    "scheduled_pmo": 0,
    "scheduled_psv": 300,
    "scheduled_total": 300,
    "kits_installed_pmo": 0,
    "kits_installed_psv": 317,
    "bond_transfer_in_pmo": 0,
    "bond_transfer_in_psv": 0,
    "bond_transfer_out_pmo": 90,
    "bond_transfer_out_psv": 0,
    "physical_count": 740,
    "notes": "Shift sign-off"
  }
  ```
- **Response**:
  ```json
  {
    "success": true,
    "message": "Daily stock ledger updated successfully.",
    "reconciliation": { ... }
  }
  ```

#### C. Report Email Dispatch (`POST /api/stock/report/email/`)
- **Payload (`application/json`)**:
  ```json
  {
    "target_date_suffix": "181026",
    "recipients": ["supervisor@example.com", "operations@spiro.ug"],
    "include_operator_email": true,
    "include_itms_email": true,
    "notes": "Daily stock reconciliation report attached"
  }
  ```
- **Response**:
  ```json
  {
    "success": true,
    "message": "Stock reconciliation report sent successfully.",
    "recipients": ["operator@test.com", "supervisor@example.com"],
    "work_date_suffix": "181026"
  }
  ```

## 4. Standardized CSV Export Categories & Spiked Kit Audit UI - [COMPLETED]

The backend now provides standardized, distinct CSV exports and explicit spiked / undispatched kit detection.

### 4.1 New Export Category: Spiked / Undispatched Kits
- **Endpoint**: `GET /api/stock/export/category/spiked/?date=<suffix>` (alias: `/api/stock/export/category/undispatched/?date=<suffix>`)
- **Headers in CSV**: `Row, Plate Number, Plate Category, Order Number, Order Status, System Stage, Safe Room Dispatch Scan, VIN, Operating Facility, Audit Alert`
- **Purpose**: Exports all kits that bypassed the safe-room dispatch scanner but appear in the ITMS installation queue or archive.

### 4.2 Updated Reconciliation & Date-Driven Payload (`GET /api/stock/reconcile/` & `GET /api/reports/totals/`)
- In `reconciliation.floor_operations`:
  ```json
  {
    "spiked_undispatched_count": 2,
    "spiked_installed_count": 1,
    "spiked_pending_count": 1,
    "spiked_undispatched": ["UMA901SP", "UMA902SP"],
    "graduated_scale": {
      "spiked_undispatched": {
        "count": 2,
        "plates": ["UMA901SP", "UMA902SP"],
        "installed_count": 1,
        "pending_count": 1,
        "label": "Undispatched System Plates (Spiked on Line without Safe Room Scan)",
        "badge": "warning"
      }
    }
  }
  ```
- In `reports.date_driven.spiked_undispatched`:
  ```json
  {
    "total_count": 2,
    "installed_count": 1,
    "pending_count": 1,
    "items": [
      {
        "plate": "UMA901SP",
        "display_plate": "UMA 901SP",
        "status": "In ITMS Archive (Installed)",
        "reason": "Kit verified/installed in ITMS without safe room dispatch scan",
        "date": "18.10.2026"
      }
    ]
  }
  ```

### 4.4 Implemented Components & Verification
- **Stock Tab Export Dropdown (`core/templates/core/tabs/tab_stock.html`)**:
  - Added `⚠️ Spiked Undispatched Kits CSV` calling `exportCategoryFromStock('spiked')`.
- **Stock Dashboard Audit Alert (`core/static/core/js/tab_stock.js`)**:
  - Updated `updateDashboard(recon)` to evaluate `recon.floor_operations.spiked_undispatched_count`. When > 0, renders a warning badge (`⚠️ Spiked Undispatched: N`) with click-to-download integration.
- **Reports Tab Category 3 Audit Alert (`core/static/core/js/tab_reports.js`)**:
  - Updated `renderDateDrivenSection(dd)` to detect `dd.spiked_undispatched`. When count > 0, updates `#report-cat3-badge` to `⚠️ N Spiked Undispatched` with amber alert styling and click-to-download action.
- **Reports Shift Dropdown (`core/templates/core/tabs/tab_reports.html`)**:
  - Added `⚠️ Spiked Undispatched Kits CSV` option invoking `downloadCategoryCsv('spiked')` with active shift suffix fallback.

### 4.3 High-Performance Shift Verification Export (`GET /api/export/report/?date=<suffix>`)
- Now streams directly as `text/csv; charset=utf-8` using HTTP chunked transfer encoding.
- Includes UTF-8 BOM (`\xef\xbb\xbf`) and sequential `Row` numbers (1..N).
- Zero blank spacer rows between records for seamless Excel and spreadsheet processing.


## 5. Centralized Shift Date & Shift Selector Migration (Tab Cleanup) - [COMPLETED]

### 5.1 Architecture & Objectives
To streamline operator workflows and eliminate state desynchronization across the platform, all local shift/date selectors in individual tabs (such as the Stock Tab and Reports Tab) are being migrated to the **top centralized header selector** (`#global-shift-select` in `core/templates/core/base.html`). Individual tabs must no longer maintain independent date dropdowns. Instead, they will:
1. Rely on `#global-shift-select` as the single source of truth for the active shift date.
2. Listen for the `shiftDateChanged` window event dispatched by `pipeline.js`.
3. Display the currently active global shift in their status badge/pill rather than an interactive select.
4. Auto-populate modal dates (e.g., Stock Inbound Delivery, Ledger Overrides, Email Dispatch) with the active global shift date.

### 5.2 Actions Required by UI/UX & Frontend Developer

#### 1. Stock Tab (`core/templates/core/tabs/tab_stock.html` & `tab_stock.js`)
- **HTML Cleanup**:
  - In `tab_stock.html`, remove `<select id="stock-shift-select" ...>`.
  - Replace it with a read-only shift indicator pill/badge:
    ```html
    <div class="stock-shift-pill-container d-flex align-items-center gap-2">
      <span class="badge badge-dark d-flex align-items-center gap-1 py-2 px-3 fs-6">
        <i class="fas fa-calendar-alt text-warning"></i>
        <span>Active Shift:</span>
        <strong id="stock-active-shift-badge" class="text-info">Loading...</strong>
      </span>
    </div>
    ```
- **JavaScript Updates (`tab_stock.js`)**:
  - Remove all event listeners and DOM references attached to `#stock-shift-select`.
  - Listen for the global shift change event:
    ```javascript
    window.addEventListener("shiftDateChanged", function(e) {
      const activeShift = e.detail; // { suffix, formatted_date, display, is_today, mode }
      updateStockActiveShiftDisplay(activeShift);
      loadStockReconciliation(); // Automatically reloads stock data for the new global shift
    });
    ```
  - When opening modals (Delivery Intake modal, Ledger Override modal, Email Dispatch modal):
    - Default the date input field to `window.activeShiftDateInfo?.suffix || activeShift.suffix`.
  - In `loadStockReconciliation(shiftSuffix)`:
    - If no `shiftSuffix` is passed, retrieve from `window.activeShiftDateInfo?.suffix` or let the backend use its active shift fallback by omitting `?date=`.

#### 2. Reports Tab (`core/templates/core/tabs/tab_reports.html` & `tab_reports.js`)
- **HTML Cleanup**:
  - In `tab_reports.html`, remove `<select id="report-date-select" ...>`.
  - Replace with an active shift indicator badge matching the Stock tab styling:
    ```html
    <div class="report-shift-pill-container d-flex align-items-center gap-2">
      <span class="badge badge-dark d-flex align-items-center gap-1 py-2 px-3 fs-6">
        <i class="fas fa-calendar-alt text-warning"></i>
        <span>Active Shift:</span>
        <strong id="report-active-shift-badge" class="text-info">Loading...</strong>
      </span>
    </div>
    ```
- **JavaScript Updates (`tab_reports.js`)**:
  - Remove event listeners on `#report-date-select`.
  - Hook into `shiftDateChanged`:
    ```javascript
    window.addEventListener("shiftDateChanged", function(e) {
      const activeShift = e.detail;
      updateReportActiveShiftDisplay(activeShift);
      loadReportTotals(); // Reload report totals and breakdown for the active shift
    });
    ```
  - When triggering exports (`/api/export/report/`, `/api/stock/export/category/...`):
    - Omit the `?date=` parameter or pass `window.activeShiftDateInfo?.suffix`. When omitted, the backend automatically uses the centralized shift.

#### 3. Global Pipeline Controller (`core/static/core/js/pipeline.js`)
- In `populateAllShiftDropdowns(availableDates, activeShift)`:
  - Populate `#global-shift-select` in the header bar.
  - Ensure the options include an "All Dates (Aggregate)" option (`<option value="ALL">All Dates (Aggregate)</option>`) alongside available shift dates.
  - Remove DOM population logic for removed IDs (`stock-shift-select`, `report-date-select`).
  - Cache active shift details on `window.activeShiftDateInfo = activeShift;`.

### 5.3 Implementation Status & Component References - [COMPLETED]
All local shift selectors on Stock and Reports tabs have been dismantled and migrated to the centralized header selector:
1. **Global Pipeline Controller (`core/static/core/js/pipeline.js`)**:
   - `populateAllShiftDropdowns(dates, activeShift)`: Exclusively populates `#global-shift-select` in the header bar with `ALL` (Aggregate) and daily shift options. Removed obsolete DOM population for removed local dropdowns.
   - `syncAllDateSelectorsUI(shiftInfo)`: Synchronizes header selector, updates read-only badges (`#stock-active-shift-badge` and `#report-active-shift-badge`), and caches active shift data in `window.activeShiftDateInfo`.
2. **Stock Tab (`core/templates/core/tabs/tab_stock.html` & `core/static/core/js/tab_stock.js`)**:
   - Replaced interactive `<select id="stock-shift-select">` with read-only badge container `#stock-active-shift-badge`.
   - Added `updateStockActiveShiftDisplay(activeShift)` and bound window `shiftDateChanged` listener to trigger auto-reload of stock reconciliation ledger.
3. **Reports Tab (`core/templates/core/tabs/tab_reports.html` & `core/static/core/js/tab_reports.js`)**:
   - Replaced interactive `<select id="report-date-select">` with read-only badge container `#report-active-shift-badge`.
   - Added `updateReportActiveShiftDisplay(activeShift)` and bound window `shiftDateChanged` listener to re-fetch report totals and category breakdowns.
4. **Cache Busting (`core/templates/core/base.html`)**:
   - Bumped version parameters: `pipeline.js?v=13`, `tab_stock.js?v=17`, `tab_reports.js?v=15`, `tab_stock.css?v=13`, `tab_reports.css?v=15`.


## 6. History Page Audit Enhancements for Email & Ledger Events

### 6.1 Backend Enhancements
- Email dispatches (`STOCK_REPORT_EMAILED`) and ledger updates (`STOCK_LEDGER_UPDATED`) now write complete `SubmissionAuditLog` records with explicit `ResultStatus.SUCCESS` or `ResultStatus.FAILURE`.
- When an email dispatch succeeds:
  - `result`: `"SUCCESS"` (badge green).
  - `plate`: `"SHIFT_<work_suffix>"` (e.g. `SHIFT_181026`).
  - `order_number`: `"EMAIL_DISPATCH"`.
  - `message`: Lists recipients and delivery confirmation message.
- When an email dispatch fails:
  - `result`: `"FAILURE"` (badge red).
  - `plate`: `"SHIFT_<work_suffix>"`.
  - `order_number`: `"EMAIL_DISPATCH"`.
  - `message`: Specific error diagnosis (e.g. `FAILED emailing stock report for shift 181026 to ...: Resend API error: Rate limit exceeded`).
- `GET /api/history/?filter=FAILED` now captures both failed pair submissions and failed email dispatches.
- `GET /api/history/?filter=EMAIL` filters directly to email dispatches.

### 6.2 UI/UX & Frontend Developer Specifications
1. **Filter Chips in `core/templates/core/tabs/tab_history.html`**:
   - Add an optional filter chip for email dispatches:
     ```html
     <button class="history-chip" data-hfilter="EMAIL" onclick="setHistoryFilter('EMAIL')">Emails</button>
     ```
2. **Detail Modal in `core/templates/core/modals.html` (`#modal-history-detail`)**:
   - When inspecting an email dispatch log, the modal cleanly displays the shift suffix in the plate field, the action as `STOCK_REPORT_EMAILED`, the result as `SUCCESS` or `FAILURE`, and the full recipient and error information in the execution trace box.


## 7. Bug Fix: `confirmDeletePair` Uncaught ReferenceError (`renderQueueList`)

### 7.1 Defect Description
When an operator deletes a pair in the Queue tab via `confirmDeletePair()`, the backend API call `POST /api/pairs/<pair_id>/action/` (with `action=delete_pair`) succeeds and soft-deletes the pair.
However, immediately after removing the pair from `pairsData`, line 807 of `core/static/core/js/tab_queue.js` calls:
```javascript
renderQueueList();
```
Because no function named `renderQueueList` exists (the rendering function defined and used across `tab_queue.js` is `renderQueueCards()`), JavaScript throws:
```
Uncaught ReferenceError: renderQueueList is not defined
```
This unhandled error aborts execution of the remaining logic:
- Metric refresh `fetchStats()` is skipped.
- Selection of the adjacent pair (`selectPair(...)`) or clearing the inspector is aborted.
- The `catch` block catches the ReferenceError and displays a false failure toast to the operator: `Error deleting pair: ReferenceError: renderQueueList is not defined`.

### 7.2 Required Frontend Fix
In `core/static/core/js/tab_queue.js` at line 807:
```javascript
// Replace line 807:
renderQueueList();

// With:
renderQueueCards();
```


## 8. Brand Transition to "CLOSE Copilot" (Phase 1: Surface & Frontend Rebranding) - [COMPLETED]

### 8.1 Context & Strategic Objectives
The platform is transitioning its user-facing brand identity from *"ITMS Verification Copilot"* to **`CLOSE Copilot`** with the official tagline:
> **"Focus on plate audit, inspection, and inventory"**

This transition aligns with our domain `close.kirex.online`, insulates operational workflows, and eliminates misrepresentation risks prior to formal central procurement.

**Strict Boundaries for Phase 1**:
- **Scope**: Frontend templates, headers, page titles, meta tags, and footers only.
- **Unchanged**: All backend logic, REST APIs, internal database models, and the **ITMS Registry Tab (`tab_itms.html`)** remain untouched and fully functional.

---

### 8.2 Checklist of Required Template Updates

#### 1. Global Shell & Navigation (`core/templates/core/base.html`)
- **Page `<title>`**:
  ```html
  <title>{% block title %}CLOSE Copilot | Plate Audit & Inspection Platform{% endblock %}</title>
  ```
- **Social & Open Graph Metadata**:
  - `meta[property="og:site_name"]`: `content="CLOSE Copilot"`
  - `meta[property="og:title"]`: `content="CLOSE Copilot - Plate Audit, Inspection & Inventory"`
  - `meta[property="og:description"]`: `content="Depot plate audit, vehicle evidence inspection, and hardware inventory management."`
  - `meta[name="twitter:title"]`: `content="CLOSE Copilot - Plate Audit, Inspection & Inventory"`
  - `meta[name="twitter:description"]`: `content="Depot plate audit, vehicle evidence inspection, and hardware inventory management."`
- **Header Brand Section (`.brand-section .brand-titles`)**:
  ```html
  <div class="brand-titles">
      <span class="brand-name">CLOSE <span class="accent">COPILOT</span></span>
      <span class="brand-sub">Focus on plate audit, inspection, and inventory</span>
  </div>
  ```
- **Application Footer (`.app-footer`)**:
  - Replace:
    ```html
    <span>Uganda National ITMS Verification Copilot • v2.6</span>
    ```
  - With:
    ```html
    <span>CLOSE Copilot • Depot Verification & Inventory Platform • v2.6</span>
    ```

---

#### 2. Operator Authentication Suite

##### A. Sign In (`core/templates/core/login.html`)
- **Page `<title>`**:
  ```html
  <title>Sign In - CLOSE Copilot</title>
  ```
- **Metadata**:
  - `meta[property="og:site_name"]`: `content="CLOSE Copilot"`
  - `meta[property="og:title"]`: `content="Sign In - CLOSE Copilot"`
  - `meta[property="og:description"]`: `content="Depot plate audit, vehicle evidence inspection, and hardware inventory management."`
- **Header Branding (`.auth-card-head`)**:
  ```html
  <h1 style="font-size:1.35rem; font-weight:800; color:#ffffff; letter-spacing:0.5px;">
      CLOSE <span style="color:var(--ug-yellow);">COPILOT</span>
  </h1>
  <p style="font-size:0.75rem; color:var(--ug-text-muted); margin-top:2px;">
      Focus on plate audit, inspection, and inventory • Operator Sign In
  </p>
  ```

##### B. Sign Up (`core/templates/core/signup.html`)
- **Page `<title>`**:
  ```html
  <title>Create Operator Account - CLOSE Copilot</title>
  ```
- **Metadata**:
  - `meta[property="og:site_name"]`: `content="CLOSE Copilot"`
  - `meta[property="og:title"]`: `content="Create Operator Account - CLOSE Copilot"`
- **Header Branding (`.auth-card-head`)**:
  ```html
  <h1 style="font-size:1.35rem; font-weight:800; color:#ffffff; letter-spacing:0.5px; margin:0;">
      CLOSE <span style="color:var(--ug-yellow);">COPILOT</span>
  </h1>
  <p style="font-size:0.75rem; color:var(--ug-text-muted); margin-top:4px;">
      Focus on plate audit, inspection, and inventory • Create Account
  </p>
  ```

##### C. 2FA Security Code Verification (`core/templates/core/signup_verify.html`)
- **Page `<title>`**:
  ```html
  <title>Verify Security Code - CLOSE Copilot</title>
  ```
- **Metadata**:
  - `meta[property="og:site_name"]`: `content="CLOSE Copilot"`
  - `meta[property="og:title"]`: `content="Verify Security Code - CLOSE Copilot"`
- **Header Branding (`.auth-card-head`)**:
  ```html
  <h1 style="font-size:1.35rem; font-weight:800; color:#ffffff; letter-spacing:0.5px; margin:0;">
      CLOSE <span style="color:var(--ug-yellow);">COPILOT</span>
  </h1>
  <p style="font-size:0.75rem; color:var(--ug-text-muted); margin-top:4px;">
      Two-Factor Authentication • Security Code Verification
  </p>
  ```

---

#### 3. Mobile Companion Scanner (`core/templates/core/mobile_companion.html`)
- **Page `<title>`**:
  ```html
  <title>CLOSE Mobile Scanner - Rapid Plate & Barcode Capture</title>
  ```
- **Metadata**:
  - `meta[property="og:site_name"]`: `content="CLOSE Mobile Scanner"`
  - `meta[property="og:title"]`: `content="CLOSE Mobile Companion - Rapid Evidence & Barcode Capture"`
  - `meta[property="og:description"]`: `content="Mobile evidence capture, barcode validation, and depot inspection assistant."`
- **Mobile Header (`.header-branding`)**:
  ```html
  <div>
      <h1 class="brand-title">CLOSE MOBILE SCANNER</h1>
      <div class="brand-subtitle">
          PLATE AUDIT & INSPECTION COMPANION
          {% if is_cloud_sync %}<span style="color:#10b981; font-weight:800; font-size:0.68rem; margin-left:4px;">• ☁️ CLOUD SYNCED</span>{% endif %}
      </div>
  </div>
  ```

---

#### 4. Settings View & System Banner (`core/templates/core/tabs/tab_settings.html`)
- In the System Diagnostics / About card (around line 265):
  - Replace:
    ```html
    Running ITMS Verification Copilot v{{ app_version|default:"1.0.2" }}. Updates are distributed via GitHub Releases.
    ```
  - With:
    ```html
    Running CLOSE Copilot v{{ app_version|default:"1.0.8" }}. Updates are distributed via GitHub Releases.
    ```

---

#### 5. Web App Manifest (`core/static/core/logos/site.webmanifest`)
- Update application display names:
  ```json
  {
    "name": "CLOSE Copilot - Plate Audit & Inspection",
    "short_name": "CLOSE Copilot"
  }
  ```

---

#### 6. Preservation of ITMS Registry Tab (`core/templates/core/tabs/tab_itms.html`)
- **DO NOT MODIFY** the title, layout, or functional sync controls of `tab_itms.html`.
- The Registry tab continues to represent the external ITMS order synchronization interface as requested.

---

### 8.4 Implementation & Verification Status - [COMPLETED]
- **Verification Status**: Fully verified on local and remote EC2 production environment (`https://close.kirex.online/`).
- **Commit Reference**: `39385bb` (*feat(ui): transition surface branding to CLOSE Copilot with plate audit & inspection tagline*).
- **Deliverables Completed**:
  - `index.html`: Header logo, page `<title>`, OpenGraph/Twitter social meta tags, and footer badge updated to CLOSE Copilot.
  - `login.html`: Branded head section and `<title>` updated to CLOSE Copilot.
  - `signup.html`: Branded head section and `<title>` updated to CLOSE Copilot.
  - `auth_2fa.html`: Security code header and `<title>` updated to CLOSE Copilot.
  - `mobile_companion.html`: Header title updated to `CLOSE MOBILE SCANNER` with `PLATE AUDIT & INSPECTION COMPANION` subtitle.
  - `tab_settings.html`: System diagnostics card displays `CLOSE Copilot v1.0.8`.
  - `site.webmanifest`: Progressive Web App (PWA) manifest names updated.
  - `tab_itms.html`: Preserved without modification as required.


## 9. Bugfix: History Tab Filter Handlers & Variable Scope Resolution - [COMPLETED]
- **Context & Error Encountered**:
  - When operators toggled history filter pills in `tab_history.html`, the browser console reported `Uncaught ReferenceError: setHistoryFilter is not defined`.
  - Concurrently, loading `tab_history.js` caused `Uncaught SyntaxError: Identifier 'currentHistoryFilter' has already been declared`.
- **Resolution Implemented**:
  1. **Global Handler Definition**: Defined `window.setHistoryFilter = function(filter)` in `tab_history.js` to ensure the onclick attribute in `tab_history.html` invokes the filter controller without reference scoping issues.
  2. **Deduplication**: Removed duplicate `let currentHistoryFilter` declaration, standardizing on a single module-scoped state variable with default value `"ALL"`.
- **Verification**: Toggling All, Approved, Rejected, Live Writes, and Email Dispatches works seamlessly with zero console errors.


## 10. Feature Specification: Direct Single-Order Installation & 1-Click Submission UI
- **Status**: Completed & Verified
- **Target Surfaces**:
  - Orders UI & Modal: `core/templates/core/tabs/tab_orders.html`, `core/templates/core/modals.html`, `core/templates/core/tabs/tab_itms.html`
  - Controllers: `core/static/core/js/tab_orders.js`, `core/static/core/js/tab_itms.js`
  - Mobile Companion: `core/templates/core/mobile_companion.html`, `core/static/core/js/mobile_companion.js`
- **Background & Workflow Objectives**:
  - For operators handling individual walk-in bikes or single orders, enable a direct "search -> save & proceed -> capture/attach photos -> 1-click submit" workflow without needing the bulk batch photo ingestion pipeline or leaving the dashboard.
- **Implemented Components**:
  1. **Order Row "⚡ Quick Install" Action**:
     - Added an Action column with `⚡ Quick Install` button to active orders table rows (`tab_itms.html` & `tab_itms.js`).
     - Added a prominent `⚡ Quick Install Order` button to the Live Inspector panel when selecting an order.
  2. **Stage-Aware Inspector Modal (`#order-install-modal`)**:
     - Created `core/templates/core/tabs/tab_orders.html` included in `modals.html`.
     - Displays live stage detection badge (`STAGE_1_INSTALLATION`, `STAGE_2_EVIDENCE`, `STAGE_3_CONFIRMATION`, `STAGE_ARCHIVED`).
     - Prepopulated hardware fitment inputs with Step 1 save action (`POST action=save_step1`).
     - Dual photo dropzones with camera capture (`<input type="file" accept="image/*" capture="environment">`), instant thumbnails, and OCR detection badges.
     - 1-Click final submission button (`POST action=submit`) with dry-run toggle, step-by-step progress feedback, toast dispatch, and real-time row status badge update to `INSTALLED`.
  3. **Mobile Companion Mode 4: Quick Walk-in Scanner**:
     - Added `⚡ Quick Install` mode switch in `mobile_companion.html`.
     - Built dedicated container (`#container-order`) with order lookup, stage badge, hardware serials, dual camera capture, and 1-tap final submission.
     - Handled in `mobile_companion.js` with `lookupMobileOrder()`, `saveMobileStep1()`, `triggerMobileOrderPhoto()`, and `submitMobileOrderInstall()`.


## 11. Mobile Responsiveness & Filter Funnel Architecture (Universal Implementation)
- **Status**: Completed & Verified
- **Target Surfaces**:
  - Global Shell & Header: `core/templates/core/base.html`, `core/static/core/css/app_layout.css`
  - JavaScript Controllers: `core/static/core/js/navigation.js`, `core/static/core/js/pipeline.js`
  - Tab Interfaces:
    - Queue Tab: `core/templates/core/tabs/tab_queue.html`
    - History Tab: `core/templates/core/tabs/tab_history.html`
    - ITMS Tab: `core/templates/core/tabs/tab_itms.html`
    - Stock Tab: `core/templates/core/tabs/tab_stock.html`
    - Batches Tab: `core/templates/core/tabs/tab_batches.html`
    - Reports Tab: `core/templates/core/tabs/tab_reports.html`

### 11.1 Problem Statement & Objectives
1. **Missing Shift Date Tool on Mobile**:
   - The desktop shift selector was hidden on mobile devices because `.desktop-badges` was hidden (`display: none !important`), leaving operators on phones unable to view or switch operating shifts from the persistent layout.
2. **Filter & Action Ribbon Screen Congestion**:
   - Complex tabs (Queue, History, ITMS, Stock, Batches, Reports) contained heavy search bars, multi-select dropdowns, bulk utility buttons, and export menus that stacked vertically on small viewports ($\le 768\text{px}$), pushing actionable records off-screen.
3. **Core Requirement**:
   - Provide a persistent, dedicated mobile shift date selector tool matching desktop capabilities.
   - Introduce a tactile mobile filter funnel toggle (`.mobile-filter-funnel-btn`) that collapses dense filters and utility ribbons into a smooth animated drawer (`.collapsible-filter-drawer`).
   - Keep primary subnavigations (status pills, source toggles, operational modes, and scope selectors) 100% visible for immediate 1-tap switching without requiring drawer interaction.
   - Maintain 100% visual and functional parity on desktop viewports ($> 768\text{px}$) with zero regressions.

### 11.2 Architecture & Implementation Details
1. **Mobile Operating Shift Date Selector Tool**:
   - Added `.mobile-shift-strip#mobile-shift-strip` pinned directly under `.header-main-row` in `core/templates/core/base.html` featuring `<select id="mobile-global-shift-select">` and a "Today" reset button.
   - Added duplicate `<select id="drawer-global-shift-select">` in the off-canvas hamburger navigation drawer for quick drawer access.
   - Extended `populateAllShiftDropdowns` and `syncAllDateSelectorsUI` in `core/static/core/js/pipeline.js` to synchronously bind and dispatch `shiftDateChanged` events across all 4 selectors (`#global-shift-select`, `#mobile-global-shift-select`, `#drawer-global-shift-select`, and `select.header-shift-select`).
2. **Universal Filter Funnel & Collapsible Drawer Engine**:
   - **Global Controller** (`navigation.js`):
     ```javascript
     window.toggleMobileFilterPanel = function(drawerId, btnElem) { ... }
     ```
     Toggles the `.is-open` CSS class, manages `aria-expanded="true/false"`, and updates active button state styles.
   - **CSS System** (`app_layout.css`):
     - **Desktop ($> 768\text{px}$)**: `.mobile-filter-funnel-btn` has `display: none !important;`. `.collapsible-filter-drawer` has `display: flex;` with zero extra background or border, preserving original desktop inline ribbon layouts.
     - **Mobile ($\le 768\text{px}$)**: `.mobile-filter-funnel-btn` displays as a 32px tactile pill button (`background: #141722`, border, icon, label). `.collapsible-filter-drawer` collapses by default (`display: none !important;`) and slides down smoothly (`@keyframes mobileFilterSlideDown`) when toggled open.
3. **Tab Migrations**:
   - **Queue (`tab_queue.html`)**: Filter pills (`All`, `Review`, `Approved`, `Issues`, `Done`) remain horizontally visible; search input, ingestion batch dropdown, and scope pills collapse into `#queue-filter-drawer`.
   - **History (`tab_history.html`)**: Filter chips (`All`, `Submitted`, `Failed`, `Issues`, `Stock`, `Emails`) remain visible as a horizontal scroll strip; live search and scope actions collapse into `#history-filter-drawer`.
   - **ITMS (`tab_itms.html`)**: Subview tabs (`Connect`, `Orders`, `Archive`, `Kits`) and live/local source toggle stay visible; sync actions collapse into `#itms-filter-drawer`.
   - **Stock (`tab_stock.html`)**: 4-mode operational buttons (`1. Dispatch`, `2. Movements`, `3. Safe Audit`, `4. Ledger`) remain horizontally scrollable; category select, universal barcode/plate scanner, quick delivery, paste, sync, and export CSVs collapse into `#stock-filter-drawer`.
   - **Batches (`tab_batches.html`)**: Batch scope pills (`Today's Batches`, `Active Batch`, `Prior Carryover`, `All Batches`) remain visible; search field, density switcher, expand/collapse utilities, and upload/camera buttons collapse into `#batches-filter-drawer`.
   - **Reports (`tab_reports.html`)**: Active shift badge and Scope toggle (`📅 Scope [D]`) remain visible; Refresh, Sync Shift Orders, Shift Reconciliation, Stock Kit Sync, and categorized CSV exports collapse into `#reports-filter-drawer`.



---

## 12. Senior Developer Code Review & Rectification Request (Shift Date Selectors & Desktop Toolbar Regressions)

### 12.1 Code Review Verdict & Architectural Findings
- **Status**: ⚠️ **Changes Required (Design & Layout Regressions Identified)**
- **Review Date**: Mon Oct 19, 2026
- **Auditor**: Senior Backend & Systems Architect

#### 1. Shift Date Selector Proliferation & Clutter
- **Finding**: The implementation created 3 separate `<select>` dropdowns for the operating shift date:
  1. Desktop header: `#global-shift-select` in `base.html` (inside `.header-controls.desktop-badges`, hidden on mobile $\le 992\text{px}$).
  2. Mobile header strip: `#mobile-global-shift-select` pinned beneath the header via `.mobile-shift-strip` on viewports $\le 992\text{px}$.
  3. Drawer: `#drawer-global-shift-select` in the off-canvas hamburger drawer.
- **Defects & Anti-Patterns**:
  - **Screen Real Estate Violation on Mobile**: The persistent `.mobile-shift-strip` takes up 44px of vertical height permanently pinned beneath the header on every single tab. On mobile screens (where viewport height is already constrained to 667–844px), consuming nearly 100px for headers pushes operational table rows off-screen, directly canceling out the benefits of collapsing secondary filters!
  - **Triplication of DOM & Synchronization**: Managing 3 DOM dropdowns and keeping their state in sync across `pipeline.js` (`populateAllShiftDropdowns`, `syncAllDateSelectorsUI`) introduces unnecessary fragility.
- **Architectural Decision**:
  - Remove the pinned `.mobile-shift-strip` from `base.html` and `app_layout.css`.
  - Place the primary shift date selector on the **Executive Dashboard** (`tab_dashboard.html`) at the top inside `.dash-shift-banner`, where shift telemetry and daily KPIs are managed.
  - On the desktop header, keep the single canonical `#global-shift-select`.
  - On the mobile hamburger drawer, retain `#drawer-global-shift-select` as a clean secondary access point without cluttering the main viewport.

#### 2. Filter Funnel Desktop Toolbar Regressions
- **Finding**: While `.mobile-filter-funnel-btn` is hidden on viewports $> 768\text{px}$ via `display: none !important;`, wrapping secondary tools inside `<div class="collapsible-filter-drawer" style="width:100%;">` caused desktop toolbars to split into **two stacked vertical rows**:
  - **History Tab (`tab_history.html`)**: Filter chips are on row 1; the search box was pushed into row 2. (Originally sat side-by-side on 1 row).
  - **Reports Tab (`tab_reports.html`)**: Active shift badge is on row 1; all 5 action buttons (Refresh, Sync, Reconcile, Kits, CSVs) were pushed into row 2.
  - **ITMS Tab (`tab_itms.html`)**: Source toggle is on row 1; sync actions were pushed into row 2.
  - **Queue Tab (`tab_queue.html`)**: Status pills are on row 1; search, batch, and scope pills were pushed into row 2.
  - **Stock Tab (`tab_stock.html`)**: Mode 1-4 buttons are on row 1; universal command bar was pushed into row 2.
- **Defects & Anti-Patterns**:
  - On desktop displays (1920×1080), horizontal screen space is abundant. Forcing toolbars into two stacked rows consumes extra vertical room and pushes data tables down on desktop.
  - In `app_layout.css:380`, `.collapsible-filter-drawer` on desktop only defines `display: flex;` with no flex direction or inline layout integration, resulting in layout breakage.
- **Architectural Decision**:
  - On desktop ($> 768\text{px}$), `.collapsible-filter-drawer` must render transparently / inline (`display: contents;` or inline flex flow) so all controls remain on **one single horizontal toolbar row** matching the original desktop design.
  - The collapsible drawer and funnel button behavior must be **strictly isolated to mobile viewports ($\le 768\text{px}$)**.

---

### 12.2 Action Items for Frontend Developer
1. **Remove `.mobile-shift-strip`**:
   - Delete `.mobile-shift-strip` from `core/templates/core/base.html`.
   - Remove its CSS rules from `core/static/core/css/app_layout.css`.
2. **Move Mobile Shift Selector to Dashboard Top Banner**:
   - Embed the shift selector control into `core/templates/core/tabs/tab_dashboard.html` inside `.dash-shift-banner` for mobile viewports.
   - Ensure the hamburger drawer selector (`#drawer-global-shift-select`) remains functional for off-canvas access.
3. **Restore Single-Row Desktop Toolbars**:
   - In `app_layout.css`, style `.collapsible-filter-drawer` for desktop ($> 768\text{px}$) with `display: contents;` (or flex inline) so child inputs, buttons, and badges flow seamlessly on the same row as the subnav pills without taking up two rows.
   - Verify all 6 tabs (Queue, History, ITMS, Stock, Batches, Reports) on desktop: toolbars must fit on 1 row with maximum vertical height reserved for tables.
4. **Preserve Valid Features**:
   - Keep Quick Install Modal (`tab_orders.html`, `tab_orders.js`) and Mobile Companion Mode 4 (`mobile_companion.html`, `mobile_companion.js`) intact—these components are verified and operational.

### 12.3 Resolution & Verification Summary
- **Status**: ✅ **RESOLVED & VERIFIED**
- **Date**: Mon Oct 19, 2026
- **Changes Applied**:
  1. **Shift Date Selector Architecture Rectified**:
     - Removed `.mobile-shift-strip` from `core/templates/core/base.html` and deleted its CSS rules from `core/static/core/css/app_layout.css`. Mobile viewports reclaim 44px of vertical screen real estate for operational data tables.
     - Added `#dash-global-shift-select` into `.dash-shift-banner` in `core/templates/core/tabs/tab_dashboard.html` alongside a "Today" quick-reset button. Operating shift date is cleanly controlled directly from the Executive Dashboard.
     - Retained canonical `#global-shift-select` on the desktop header and `#drawer-global-shift-select` in the off-canvas hamburger drawer.
     - Updated `pipeline.js` (`populateAllShiftDropdowns`, `syncAllDateSelectorsUI`) to synchronize all shift selectors seamlessly.
  2. **Desktop 1-Row Toolbars Restored**:
     - Configured `@media (min-width: 769px) { .collapsible-filter-drawer { display: contents !important; } ... }` in `app_layout.css`.
     - Removed inline `width:100%` overrides from `tab_history.html`, `tab_reports.html`, `tab_itms.html`, `tab_batches.html`, `tab_stock.html`, and `tab_queue.html`.
     - All 6 tabs now render on **1 single compact horizontal row** on desktop screens (> 768px), maximizing vertical table space while strictly isolating the collapsible drawer and funnel icon to mobile screens (≤ 768px).
  3. **Preserved Features**:
     - Quick Install Modal (`tab_orders.html`, `tab_orders.js`) and Mobile Companion Mode 4 (`mobile_companion.html`, `mobile_companion.js`) remain 100% operational.
  4. **Verification**:
     - Django check: `System check identified no issues (0 silenced)`.
     - Static collection: `6 static files copied to 'staticfiles', 163 unmodified`.
     - Automated test suite: `Ran 55 tests in 84.029s, OK (skipped=1)`.


---

## 13. Mobile Companion Blocked ("Not on Stock") Tray Sync & Persistence

- **Date**: Mon Oct 19, 2026
- **Status**: ✅ **RESOLVED & VERIFIED**

### 13.1 Backend Capabilities Delivered
1. **Two-Tier Live ITMS Lookup on Every Scan (`GET /api/stock/inspect/`)**:
   - Tier 1 checks local synced `InstallationKit` records.
   - Tier 2 automatically looks up missing plates on the live ITMS app (`/installation-kits/index`) and syncs them into the local DB if found (`synced_from_itms: true`, `is_blocked: false`).
   - If the kit does not exist on the ITMS app either, it marks `status_code: "NOT_ON_STOCK"`, `is_blocked: true` ("Set physical box aside!") **and automatically persists the plate on the server** in the `StockBlockedScan` database table + shift docket.
   - Response now includes `"blocked_plates": [...]`, `"blocked_count": N`, `"date_suffix": "..."`, and `"synced_from_itms": bool`.
2. **Two-Way Blocked Plates Endpoint (`GET / POST /api/stock/blocked-plates/`)**:
   - `GET /api/stock/blocked-plates/?date_suffix=<suffix>` returns `{"success": true, "date_suffix": "...", "blocked_plates": [...], "count": N, "docket": {...}}`.
   - `POST /api/stock/blocked-plates/` accepts `{"plates": [...], "date_suffix": "...", "operator_name": "...", "action": "add" | "clear"}` to merge or clear blocked plates across devices.

### 13.2 Frontend Integration Completed (`mobile_companion.js`, `tab_stock.js`, `mobile_companion.html`)
1. **Two-Way Blocked Plates Hydration & `localStorage` Persistence (`mobile_companion.js`)**:
   - `handleStockBarcodeDetected` merges `inspectData.blocked_plates` directly into `MobileState.stock.blockedPlates`, saves to `localStorage` (`itms_mobile_blocked_plates` + `itms_mobile_blocked_shift`), and renders the tray immediately.
   - Added `syncBlockedPlatesWithServer()` which pushes any existing phone-only blocked plates to `POST /api/stock/blocked-plates/` (or pulls via `GET /api/stock/blocked-plates/?date_suffix=...`), merges the server list, persists to `localStorage`, and refreshes `renderBlockedPlatesTray()`.
   - Enabled `check_itms_live: true` in `syncStockScansToServer()` so queued batch dispatches also execute the 2-tier lookup.
2. **Web Dashboard Fresh Sync (`tab_stock.js`)**:
   - Updated `openNotOnStockModal()` to always fetch fresh `/api/stock/blocked-plates/?date_suffix=${currentStockDateSuffix}` when opened so blocked kits scanned on the phone appear immediately on the web dashboard (`close.kirex.online`).


---

## 14. High-Speed 100% Reliable Stock Dispatch Scanning & Running Total Counter

- **Date**: Thu Oct 22, 2026
- **Status**: 🔄 **Backend Completed & Deployed / Companion Frontend Enhancements Specified**

### 14.1 Root Causes Resolved in Backend (`kit_provisioning_service.py`, `stock_monitoring_service.py`, `bond.py`)
1. **Spaced ITMS Registration Number Mismatch (`"UMA 970PY"` vs `"UMA970PY"`)**:
   - In the database, 99.9% of `InstallationKit` rows synced from ITMS store `registration_number` with a space (`"UMA 970PY"`). Previously, `verify_scanned_kits_stock`, `record_dispatch_scans`, `enrich_physical_plates_with_itms`, and `api_stock_shift_details` queried `registration_number__in=clean_plates` (canonical `"UMA970PY"` without space).
   - **Fix**: Added `get_kits_matching_plates_q()` and `build_kit_lookup_map()` matching canonical (`"UMA970PY"`), spaced display (`"UMA 970PY"`), and kit codes (`"IK-UMA970PY"`) across all Tier 1 lookups, status updates, and shift detail tables.
2. **Symmetric Immediate Persistence on `GET /api/stock/inspect/` for Mobile Companion**:
   - Previously, `GET /api/stock/inspect/` immediately persisted `NOT_ON_STOCK` scans into `StockBlockedScan`, but did NOT persist `ON_STOCK` scans into `StockDispatchScan`—relying on a secondary `POST /api/stock/dispatch/` 80ms later that could be dropped when `MobileState.stock.isSyncing` was true.
   - **Fix**: When `GET /api/stock/inspect/` verifies an `ON_STOCK` kit from Mobile Companion (`HTTP_REFERER` containing `/mobile` with `sub_mode=DISPATCH`, or `auto_dispatch=1`), it immediately stages the `StockDispatchScan` row (`notes="[AUTO_INSPECT_STAGED]"`) and updates `InstallationKit.status = "Dispatched"`. When `POST /api/stock/dispatch/` arrives 80ms later, `record_dispatch_scans` promotes the staged row and still counts it in `newly_dispatched`.
3. **Removed 3-Plate Live ITMS Cap for Dispatch & Batch Verification (`max_live_itms_queries=500`)**:
   - `record_dispatch_scans` and `api_stock_verify_batch` now pass `max_live_itms_queries=500` to `verify_scanned_kits_stock`, which uses a 6-worker `ThreadPoolExecutor` for parallel ITMS lookups and single-thread DB upserts.
4. **SQLite Lock Contention & Transaction Slimming**:
   - Moved `compute_daily_reconciliation(suffix)` outside the `StockDispatchScan.objects.bulk_create` atomic write transaction, added a 4-attempt SQLite `OperationalError` retry loop, and serialized background telematics enrichment with `_ENRICH_LOCK`.
5. **Live `dispatch_summary` Returned on Both `/api/stock/inspect/` and `/api/stock/dispatch/`**:
   - Both endpoints now return `"dispatch_summary": {"total": N, "psv": X, "pmo": Y}` and `"blocked_count": B` on every scan.

### 14.2 Companion Frontend Specifications for UI/UX Developer (`mobile_companion.js` & `tab_stock.js`)
1. **Re-Trigger Queue Sync in `finally` Block (`core/static/core/js/mobile_companion.js:1515`)**:
   - In `syncStockScansToServer()`, if new plates were scanned while `MobileState.stock.isSyncing` was `true`, they remain in `MobileState.stock.queue`.
   - In the `finally` block of `syncStockScansToServer()`, add:
     ```javascript
     if (MobileState.stock.autoSync && MobileState.stock.queue.length > 0) {
         setTimeout(() => { void syncStockScansToServer(); }, 60);
     }
     ```
2. **Pass `sub_mode` Parameter on Mobile Inspect (`core/static/core/js/mobile_companion.js:1112`)**:
   - Include `&sub_mode=${encodeURIComponent(MobileState.stock.subMode)}` in the `fetch('/api/stock/inspect/?...')` URL so `GET /api/stock/inspect/` knows whether the phone is in `DISPATCH`, `DELIVERY`, `RETURN`, or `AUDIT` mode.
3. **Display Live Server Dispatched Total Counter (`mobile_companion.js` & `tab_stock.js`)**:
   - Bind `data.dispatch_summary.total` (returned by both `/api/stock/inspect/` and `/api/stock/dispatch/`) to the Dispatched counter badge so operators see the exact database-confirmed count of kits dispatched to the line (`300 Dispatched • 10 Set Aside`) in real time after every scan.


---

## 15. Feature: Mobile Companion Off-Conveyor (Mode 2: U-Turn Yard Walk) Session Resilience & Recovery - [COMPLETED]

- **Date**: Thu Oct 22, 2026
- **Status**: 🟢 **Completed & Verified**

### 15.1 Summary of Changes Implemented in Companion (`mobile_companion.js` & `mobile_companion.html`)
1. **Persistent Session State (`localStorage['itms_uturn_session_state']`)**:
   - `saveUturnSessionState()` records the active walk state on every capture, undo, or phase switch:
     - `walkSessionId`: Dedicated session UUID ensuring consistent batch affinity across reloads.
     - `batchIndex`: Current yard walk batch sequence index.
     - `phase`: Active walk leg (`"REAR"` vs `"FRONT"`).
     - `rearCount`, `frontCount`, `totalPhotos`: Accurate real-time photo counts.
     - `recentTiles`: Metadata list of recent photos for inspection and undo.
2. **Seamless Session Restoration on Page Reload (`loadUturnSessionFromStorage`)**:
   - Automatically executed on `DOMContentLoaded`.
   - Restores the active `walkSessionId`, counters, and active phase (`FRONT` or `REAR`).
   - Automatically re-activates the correct shutter button color and label (`Capture FRONT` vs `Capture REAR`), guidance bar, road steps, return match progress bar, and recent capture tiles.
   - Re-checks and verifies photo counts against the backend via `/api/mobile/uturn/session_status/?session_id=...`.
3. **Explicit Walk Discard / Abort Action (`abortUturnBatch`)**:
   - Added `[ ✕ Abort Walk ]` red action button (`btn-abort-uturn`) alongside Complete Batch.
   - Prompts confirmation: *"Discard this U-Turn walk (Batch #N with X photos)?"*.
   - Sends `POST /api/mobile/uturn/abort_session/` to server to delete unsubmitted photos, clears outbox queue in IndexedDB, removes local session state, and cleanly resets UI without generating incomplete pairs.
4. **Outbox Synchronization & Completion Guard (`finishUturnBatch`)**:
   - Checks if any photos for the session are still uploading in IndexedDB; drains outbox queue before attempting batch completion.
   - **Blocks Single-Orientation Completion**: If only REAR photos (0 FRONTS) were captured, completion is blocked with a clear warning instructing the operator to turn around and capture fronts.
   - **Count Asymmetry Confirmation**: If `rears != fronts`, prompts explicit confirmation detailing how many pairs will match and how many surplus will remain.
   - **Safe State Clearance**: Only advances `batchIndex` and resets counters AFTER the server returns `{"success": true}` from `POST /api/mobile/uturn/finish_batch/`.


---

## 16. Feature: Truthful Batch Submission, Archive Verification UI & Concurrency Lock Handling - [COMPLETED]

- **Date**: Sun Oct 25, 2026
- **Status**: 🟢 **Completed & Verified**
- **Priority**: High (Eliminates the ~3% Silent Upload Drop & Concurrent Session Collisions)

### 16.1 Problem Statement
1. **The "Silent 3% Drop"**: When a batch of 25 pairs has 1 pair with an OCR discrepancy (in `CONFLICT`) or network drop, line 429 of `pipeline.js` displays:
   `"All pairs processed! 24 succeeded, 0 failed. Batch Complete (24 / 24)"`.
   Operators believe 100% of the physical batch was pushed to ITMS, while the unapproved or failed pair is silently skipped or moved into `OFFLINE_OUTBOX`.
2. **Concurrent Submissions**: If two operators or tabs click "Submit Approved", overlapping requests fire against the ITMS PHP upload buffer, causing timeouts and corrupted multipart streams.
3. **Missing Archive Feedback**: The UI currently considers an HTTP 302 as success without reflecting Step 4 Post-Submission Archive confirmation.

---

### 16.2 Backend REST Contracts Implemented & Available

#### 1. Concurrency Lock Status (`GET /api/stats/` & `GET /api/pipeline/status/`)
- In `api_stats`, the backend now returns real-time lock metadata:
  ```json
  {
    "submission_locked": true,
    "submission_lock_info": {
      "pid": 1420,
      "pair_id": 3206,
      "order_number": "PO-UMA391QL-231026",
      "registration_number": "UMA 391QL",
      "operator": "john_doe",
      "started_at": 1792879500.0,
      "elapsed_seconds": 4.2
    }
  }
  ```
- When `submission_locked == true`, another submission is currently in progress.

#### 2. Mutual Exclusion Conflict Response (`HTTP 409 Conflict`)
- Both `POST /api/pairs/batch-submit/` and `POST /api/pairs/<id>/action/` (action=`submit`) return `409 Conflict` if a submission is already active:
  ```json
  {
    "success": false,
    "code": "SUBMISSION_IN_PROGRESS",
    "message": "Another submission is currently in progress (UMA 391QL by john_doe). Please wait for it to complete.",
    "lock_info": { ... }
  }
  ```

#### 3. Enhanced Batch Submit Response (`POST /api/pairs/batch-submit/`)
- The response now provides a truthful breakdown:
  ```json
  {
    "success": true,
    "total": 24,
    "succeeded": 23,
    "failed": 1,
    "outbox_queued": 1,
    "failures": [
      {
        "pair_id": 3105,
        "plate": "UMA 654QJ",
        "order_number": "PO-UMA654QJ-231026",
        "error": "Step 3 submitted, but order was not confirmed in ITMS Archive within 6.0s.",
        "queued_outbox": false
      }
    ],
    "message": "Batch submission complete (TODAY): 23 succeeded, 1 failed (Outbox: 1)."
  }
  ```

---

### 16.3 Frontend Requirements & UI Integration Specifications

#### A. Batch Submit Button & Active Lock State (`pipeline.js` & `tab_batches.js`)
1. **Poll Lock State**: In `fetchStats()` (`app.js`), if `data.submission_locked === true`:
   - Disable all batch submit buttons: `#btn-submit-batch`, `#btn-submit-approved`.
   - Show an active lock badge / pulse indicator in the header ribbon or queue bar:
     `"🔒 Submitting UMA 391QL (4s)..."`
   - Prevent operators from double-clicking or triggering simultaneous submissions.
2. **Handle HTTP 409**:
   - If `POST /api/pairs/batch-submit/` or `POST /api/pairs/<id>/action/` returns HTTP 409:
   - Display a non-blocking toast warning using the returned `data.message`.
   - Do NOT mark the pair as failed; simply restore the button state.

#### B. Pre-Submission Physical Discrepancy Banner (`pipeline.js:triggerBatchSubmit`)
1. **Pre-Flight Count Inspection**:
   - Before firing batch submit, compare total pairs in the active batch vs. approved pairs:
     - `total_in_batch = pairsData.length`
     - `approved_in_batch = pairsData.filter(p => p.verification_status === "APPROVED").length`
     - `unapproved_count = total_in_batch - approved_in_batch`
2. **Warning Confirmation**:
   - If `unapproved_count > 0`:
     Display an explicit confirmation modal or banner:
     ```html
     <div class="alert alert-warning mb-3">
       <strong>⚠️ Partial Batch Submission:</strong> 
       Only <strong>${approved_in_batch}</strong> of <strong>${total_in_batch}</strong> pairs in this batch are APPROVED.
       <br>
       <strong>${unapproved_count}</strong> pair(s) in CONFLICT / PENDING REVIEW will NOT be sent to ITMS until reviewed.
     </div>
     ```
   - Give the operator two buttons: `[ Review Conflicts First ]` and `[ Submit Approved Only (${approved_in_batch}) ]`.

#### C. Truthful Batch Completion Modal (`pipeline.js:updateBatchModal`)
1. **Replace the misleading line 429**:
   - Instead of blindly reporting `"All pairs processed! X succeeded, 0 failed. Batch Complete"`:
   - Read the server response `data.succeeded`, `data.failed`, `data.outbox_queued`, and `data.failures`.
2. **Display Color-Coded Breakdown**:
   - If `failed > 0` or `outbox_queued > 0`:
     - Show **amber/red** header: `"⚠️ Batch Completed with Exceptions: ${succeeded} Succeeded, ${failed} Failed"`.
     - List each failed plate with its exact error reason (e.g., *"Not confirmed in ITMS Archive"*, *"Offline Outbox"*).
     - Add a direct button: `[ 🔍 Jump to Failed Pairs in Queue ]` to immediately filter the queue to those specific pair IDs.
   - Only show green `"100% Batch Complete"` when `failed === 0` AND all pairs in the batch were approved and archived.


---

## 17. Feature: Robust Quick Install, Serial-to-UUID Resolution, Fresh Form CSRF & Hardware Carry-Through - [COMPLETED]

- **Date**: Sun Oct 25, 2026
- **Status**: 🟢 **Completed & Verified (Backend Services, REST APIs, Desktop & Mobile UI)**
- **Priority**: High (Eliminates Quick Install Validation Drops & Form Submission Rejections)

### 17.1 Problem Statement & Root Cause Resolution
1. **Serial String vs. ActiveForm UUID Mismatch**:
   - In the ITMS Yii2 web application, hardware selection dropdowns expect a 36-character inventory UUID (e.g., `a90e3bf1-5176-422e-9e3f-ac8235e2d243`).
   - When operators input human-readable serials (`001182812`, `8BAE470808CF`), the ITMS server returned:
     `Form validation rejected by ITMS: {'installationorderform-front_license_plate_id': ['Front License Plate is not a valid UUID']}`.
   - **Resolution**: Implemented `ITMSWebClient.resolve_option_uuid()` which automatically matches serial numbers, plate numbers, and leading-zero variations against the parsed ITMS dropdown options, resolving to valid UUIDs automatically.
2. **Missing Fresh Form CSRF Token**:
   - Calling `submit_installation_step1` previously relied on stale login session CSRF cookies instead of the fresh page token rendered on `/installation-orders/installation?id=<uuid>`.
   - **Resolution**: Backend now automatically fetches Step 1 form HTML, extracts fresh `_csrf-frontend` tokens, and passes them to ActiveForm validation and POST submissions.
3. **Hardware Serials Discarded on 1-Click Direct Submit (`action="submit"`)**:
   - When operators clicked "1-Tap Finalize & Submit", `orders.py` attached photos and immediately dispatched to `submit_pair`, discarding the hardware serial inputs and leaving Step 1 blank on ITMS.
   - **Resolution**: The backend now persists hardware inputs to the `InstallationOrder` record, passes `front_plate_id`, `rear_plate_id`, and `tracker_id` into `submission_worker.submit_pair()`, which forwards them into `execute_installation_order_workflow()` to complete Step 1 before uploading Step 2 photos.
4. **Empty Hardware Pre-fill on New Orders**:
   - **Resolution**: `GET /api/itms/orders/<ident>/install/` now automatically resolves provisioned kit inventory from `InstallationKit` and ITMS Step 1 dropdown selections to pre-populate blank serials.

---

### 17.2 Backend REST Contracts Implemented & Available

#### 1. Hardware Inspection & Step 1 Form Data (`GET /api/itms/orders/<ident>/install/`)
The endpoint now returns pre-filled order serials and the complete `step1_form` dropdown structure:
```json
{
  "success": true,
  "order": {
    "order_number": "PO-UMA300P-100926",
    "registration_number": "UMA 300P",
    "status": "PENDING",
    "vin": "VIN1234567890",
    "warehouse_name": "AGM Bond",
    "itms_uuid": "a90e3bf1-5176-422e-9e3f-ac8235e2d243",
    "front_plate_serial": "001182812",
    "rear_plate_serial": "001182813",
    "gps_tracker_id": "8BAE470808CF"
  },
  "stage": "STAGE_1_INSTALLATION",
  "stage_info": { "stage": "STAGE_1_INSTALLATION", "order_uuid": "a90e3bf1-5176-422e-9e3f-ac8235e2d243" },
  "step1_form": {
    "csrf_token": "fresh-token-xyz-789",
    "front_plate": {
      "selected_id": "a90e3bf1-5176-422e-9e3f-ac8235e2d243",
      "selected_text": "001182812 (UMA 300P)",
      "options": [
        {
          "value": "a90e3bf1-5176-422e-9e3f-ac8235e2d243",
          "text": "001182812 (UMA 300P)",
          "serial": "001182812",
          "selected": true
        }
      ]
    },
    "rear_plate": {
      "selected_id": "bbbbbbbb-2222-3333-4444-555555555555",
      "selected_text": "001182813 (UMA 300P)",
      "options": [
        {
          "value": "bbbbbbbb-2222-3333-4444-555555555555",
          "text": "001182813 (UMA 300P)",
          "serial": "001182813",
          "selected": true
        }
      ]
    },
    "tracker": {
      "selected_id": "cccccccc-3333-4444-5555-666666666666",
      "selected_text": "8BAE470808CF",
      "options": [
        {
          "value": "cccccccc-3333-4444-5555-666666666666",
          "text": "8BAE470808CF",
          "serial": "8BAE470808CF",
          "selected": true
        }
      ]
    }
  },
  "existing_pair": null
}
```

#### 2. Save Step 1 (`POST /api/itms/orders/<ident>/install/`)
Payload:
- `action`: `"save_step1"` (or `"save_continue"`)
- `front_plate_id`: Human-readable serial `001182812` OR option UUID
- `rear_plate_id`: Human-readable serial `001182813` OR option UUID
- `tracker_id`: IMEI/tracker serial `8BAE470808CF` OR option UUID
- `dry_run`: `"true"` or `"false"` (default: config setting)

Response:
```json
{
  "success": true,
  "stage": "STAGE_2_EVIDENCE",
  "message": "Step 1 saved successfully. Order is ready for photo upload.",
  "details": { "success": true, "step": 1, "status_code": 302, "redirect_url": "..." }
}
```

#### 3. 1-Tap Finalize & Submit (`POST /api/itms/orders/<ident>/install/`)
Payload:
- `action`: `"submit"`
- `front_photo`: File
- `rear_photo`: File
- `front_plate_id`: Serial or option UUID (optional override)
- `rear_plate_id`: Serial or option UUID (optional override)
- `tracker_id`: Tracker serial or option UUID (optional override)
- `dry_run`: `"true"` or `"false"`

Response:
```json
{
  "success": true,
  "message": "Order #PO-UMA300P-100926 (UMA 300P) submitted successfully to ITMS!",
  "is_finalized": true,
  "dry_run": false,
  "order_number": "PO-UMA300P-100926",
  "registration_number": "UMA 300P",
  "pair_id": 3412,
  "token": "a90e3bf1-5176-422e-9e3f-ac8235e2d243"
}
```

---

### 17.3 Frontend UI Integration Guidance (`tab_orders.js` & `mobile_companion.js`)

1. **Auto-Populate Input Fields on Load**:
   - In `openOrderInstallModal()` (`tab_orders.js`) and `lookupMobileOrder()` (`mobile_companion.js`):
     - Check `data.order.front_plate_serial`, `data.order.rear_plate_serial`, and `data.order.gps_tracker_id`.
     - If non-empty, auto-populate the respective input values:
       ```javascript
       if (data.order?.front_plate_serial) {
           frontSerialInput.value = data.order.front_plate_serial;
       }
       if (data.order?.rear_plate_serial) {
           rearSerialInput.value = data.order.rear_plate_serial;
       }
       if (data.order?.gps_tracker_id) {
           gpsIdInput.value = data.order.gps_tracker_id;
       }
       ```
2. **Support Native `<datalist>` Auto-Suggest / Dropdown Selection**:
   - If `data.step1_form` is provided and contains `options` arrays:
     - Populate `<datalist id="order-install-front-options">` and `<datalist id="order-install-rear-options">` so operators can select matching kits directly or view provisioned hardware without typing.
3. **Zero Breaking Changes for Operators**:
   - Operators can continue typing serial numbers or scanning barcodes directly; the backend handles UUID resolution and fresh CSRF verification transparently.

---

### 17.4 Summary of Frontend Changes Implemented

1. **Desktop Native Datalists & Auto-Population (`tab_orders.js` & `tabs/tab_orders.html`)**:
   - Added native `<datalist id="order-install-front-options">`, `<datalist id="order-install-rear-options">`, and `<datalist id="order-install-gps-options">` linked to hardware inputs via `list` attributes.
   - Implemented `populateHardwareDatalist()` in `tab_orders.js` to dynamically inject matching serial numbers, UUIDs, and plate labels parsed from ITMS ActiveForm dropdowns.
   - Auto-populates inputs from `data.order` serials with fallback to `data.step1_form` selected hardware.

2. **Mobile Companion Datalists & Auto-Population (`mobile_companion.js` & `mobile_companion.html`)**:
   - Added native `<datalist id="m-order-front-options">`, `<datalist id="m-order-rear-options">`, and `<datalist id="m-order-gps-options">` to the mobile companion order fitment view.
   - Implemented `populateMobileHardwareDatalist()` in `mobile_companion.js` to inject ITMS inventory suggestions on order lookup.
   - Updated `lookupMobileOrder()` to pre-fill front plate, rear plate, and GPS tracker IDs with fallback to `step1_form.selected_text`.

3. **Cache Invalidation**:
   - Bumped asset cache versions to `?v=22` in `core/templates/core/base.html` and `core/templates/core/mobile_companion.html`.


---

## 18. Feature: Heartbeat Cadence Optimization & Upstream Reachability Caching - [COMPLETED]

- **Date**: Sun Oct 25, 2026
- **Status**: 🟢 **Completed & Verified (Backend Services, REST APIs & Desktop Frontend)**
- **Priority**: Medium / Performance (Eliminates 96% of Periodic Upstream ITMS Pings)

### 18.1 Problem Statement
- Previously, every 25 seconds, open browser tabs (`app.js:17` via `setInterval(fetchItmsStatus, 25000)`) called `/api/itms/status/`.
- On the backend, `auth_service.get_itms_status()` called `client.test_connection()`, which fired an un-cached HTTP GET request directly to `https://stock.itms.ug/site/login`.
- If 5 technicians had the web application open on laptops and mobile scanners simultaneously, the system sent **12 requests every minute** directly to the ITMS server just for the idle heartbeat badge.

---

### 18.2 Backend REST Contracts & Caching Architecture Implemented

#### 1. In-Memory Reachability Cache (`ITMSWebClient._connection_cache`)
- Reachability checks to `stock.itms.ug` are now cached across all requests and tabs with a **120-second (2-minute) cooldown window**.
- Multiple browser tabs and mobile scanners polling `/api/itms/status/` are served instantly (< 1ms response time) from local process memory without firing upstream HTTP requests.
- **Traffic Reduction**: Upstream heartbeat traffic dropped from 12+ requests/minute down to **0.5 requests/minute** (at most 1 request every 2 minutes across the entire fleet of operators).
- When the **ITMS Master Switch is PAUSED**, `test_connection()` returns immediately with `paused: true, cached: true`, firing 0 upstream network calls.

#### 2. Enhanced Heartbeat Response (`GET /api/itms/status/`)
```json
{
  "success": true,
  "status": {
    "url": "https://stock.itms.ug",
    "online": true,
    "online_error": "",
    "authenticated": true,
    "user_email": "operator@kirex.ug",
    "user_uuid": "c3f8709e-7bd1-4f11-9f6b-76fca55490bf",
    "expires_in_days": 28.5,
    "last_status_message": "Session active and authenticated.",
    "cached": true,
    "cache_age_seconds": 18.4,
    "latency_ms": 145.2
  },
  "active_bond": { "code": "AGM", "name": "AGM Bond Warehouse" }
}
```

#### 3. Forced Live Probe Parameter (`GET /api/itms/status/?force=1`)
- When an operator explicitly clicks **"Test Connection"** or **"Sign In"**, the frontend can pass `?force=1` to immediately bypass the 120s cache and probe upstream reachability in real time.

---

### 18.3 Frontend UI Integration Guidance (`app.js`, `tab_itms.js`)

1. **Adjust Polling Interval in `app.js:17`**:
   - Change:
     ```javascript
     setInterval(fetchItmsStatus, 25000); // 25s
     ```
   - To:
     ```javascript
     setInterval(fetchItmsStatus, 60000); // 60s
     ```
2. **Page Visibility Awareness (Battery & Network Friendly)**:
   - When an operator switches to another tab or locks their phone screen, avoid running heartbeat timers while hidden:
     ```javascript
     let itmsHeartbeatTimer = null;

     function startItmsHeartbeat() {
         if (!itmsHeartbeatTimer) {
             itmsHeartbeatTimer = setInterval(fetchItmsStatus, 60000);
         }
     }

     function stopItmsHeartbeat() {
         if (itmsHeartbeatTimer) {
             clearInterval(itmsHeartbeatTimer);
             itmsHeartbeatTimer = null;
         }
     }

     document.addEventListener("visibilitychange", () => {
         if (document.visibilityState === "visible") {
             fetchItmsStatus();
             startItmsHeartbeat();
         } else {
             stopItmsHeartbeat();
         }
     });

     startItmsHeartbeat();
     ```
3. **Manual Probe Bypass in Modals**:
   - In `tab_itms.js` or `tab_settings.js` when triggering a manual "Test Connection" button click:
     ```javascript
     const res = await fetch("/api/itms/status/?force=1");
     ```

---

### 18.4 Summary of Frontend Implementation

1. **Adjusted Cadence to 60s (`app.js`)**:
   - Replaced aggressive 25-second `setInterval(fetchItmsStatus, 25000)` with a 60-second heartbeat interval.
2. **Page Visibility Awareness (`app.js`)**:
   - Added `visibilitychange` listener that stops the heartbeat timer when the operator minimizes or navigates away from the browser tab, preventing background battery and network drain.
   - Automatically executes an immediate refresh and resumes the 60s timer when the tab returns to `visible`.
3. **Manual Probe Bypass Support (`tab_itms.js` & `tab_itms.html`)**:
   - Updated `fetchItmsStatus(force = false)` to support `?force=1` for manual actions.
   - Wired `loadOperatingBonds(true)` to pass `force=1` when clicking the "Test Connection" button.
   - Ensured account connect and disconnect actions bypass the reachability cache with immediate live verification.
4. **Cache Invalidation**:
   - Bumped assets to `?v=23` in `core/templates/core/base.html` and `core/templates/core/mobile_companion.html`.

     ```


## 19. Settings Cleanup, Desktop Navigation Header Simplification & Order Sync Cadence (27 October 2026) - [COMPLETED]

### 19.1 Context & User Specifications
Operators requested three specific interface improvements:
1. **Settings Page Cleanup**: Under the settings page where controls reside, remove the warning/card telling operators to "refer to TUI" and listing CLI commands (`itms --tui`).
2. **Desktop Navigation Header**: Remove the date selector from the top desktop navigation header to maintain clean, unencumbered top-level branding, while preserving the mobile off-canvas drawer and dashboard date selectors.
3. **ITMS Order Sync Cadence**: Expose the background active installation orders synchronization cadence directly in the Web UI Settings tab under Synchronization.

### 19.2 Implemented Changes
1. **Server Administration TUI Exclusive Card Removal (`core/templates/core/tabs/tab_settings.html`)**:
   - Removed the `Server Administration Exclusive Card` that displayed `TUI Console Exclusive` and instructed operators to run `itms --tui`.
   - Updated the Evidence Storage & Retention row badge from `Managed via TUI Console` to `● Automated`.
2. **Desktop Navigation Date Selector Removal (`core/templates/core/base.html`)**:
   - Removed `<div class="header-shift-control">` and `#global-shift-select` from the desktop header ribbon.
   - Retained the mobile off-canvas drawer shift selector (`#drawer-global-shift-select`) and Dashboard shift selectors, ensuring JavaScript `querySelectorAll` gracefully adapts without errors.
3. **ITMS Order Sync Cadence Input (`core/templates/core/tabs/tab_settings.html`)**:
   - Added an interactive input `#settings-order-sync-interval-input` under the Synchronization card.
   - Wired with `onchange="updateSetting('sync.order_sync_interval_seconds', parseInt(this.value, 10))"`, supporting intervals from 30s to 86400s (default: 600s).


## 20. Queue Review Studio & Replace Image Modal UI Refinements (02 November 2026) - [COMPLETED]

### 20.1 Overview & Requirements
Operators identified usability bottlenecks during queue review and photo batch candidate replacement:
1. **Replace Image Candidate Grid**:
   - In `#modal-replace-image` ("Pick from Batch" tab), candidate thumbnails are too small (previously 5–6 items crammed per row with 95px height), making it difficult to discern subtle plate details.
   - **Requirement**: Display a **maximum of three (3) images per row** with increased container height (160px–180px) and proper aspect ratio preservation (`object-fit: contain`).
2. **Queue Review / Inspection Studio Sticky Header**:
   - When inspecting high-resolution evidence in `.inspection-studio-pane` (especially on mobile/tablets or vertical scrolling on laptops), operators have to scroll extensively to reach the "◀ Back to Queue" or modal close buttons.
   - **Requirement**: A **fixed/sticky top header** (`position: sticky; top: 0; z-index: 100`) so the navigation and Back action remain visible at all times.
3. **Hardware & Order Details Card at Top of Inspection Studio**:
   - Add a prominent, structured telematics & hardware specification card at the top of the Queue inspection pane (directly below the sticky banner) showing:
     - **Order Details**: Service Type (`First Time Registration`), Vehicle VIN/Chassis No., Old Plate Number (`—`).
     - **Plate Details**: Registration Number, Front Plate Serial, Rear Plate Serial.
     - **Tracker Details**: GPS Tracker ID, Front Beacon ID/MAC, Rear Beacon ID/MAC.

---

### 20.2 Backend Implementation Summary (Completed)
The backend REST APIs `/api/pairs/<pair_id>/` and `/api/pairs/` have been updated in `core/views/pairs.py` to supply full hardware and telematics context:
- Enriched `data.pair.order` with `service_type`, `vin`, `old_registration_number`, `front_plate_serial`, `rear_plate_serial`, `gps_tracker_id`, `front_beacon_id`, and `rear_beacon_id`.
- Added `data.pair.hardware` convenience block returning normalized string values with fallback to `InstallationKit` if order hardware fields are blank or unlinked.
- Added `data.pair.kit` convenience block returning associated kit telematics (`front_plate`, `rear_plate`, `gps_tracker`, `front_tracker`, `rear_tracker`, `warehouse`, `status`).

**Example API Response (`GET /api/pairs/<pair_id>/`)**:
```json
{
  "success": true,
  "pair": {
    "id": 142,
    "registration_number_detected": "UMA 959GH",
    "hardware": {
      "service_type": "First Time Registration",
      "vin": "LB5DJ3R23SZ835915",
      "old_registration_number": "—",
      "registration_number": "UMA 959GH",
      "front_plate": "000389975",
      "rear_plate": "000389976",
      "gps_tracker": "8BAE470304CC",
      "front_beacon": "8ADC470655DF",
      "rear_beacon": "8ADC4706645F"
    },
    "kit": {
      "id": 84,
      "kit_code": "IK-UMA959GH",
      "front_plate": "000389975",
      "rear_plate": "000389976",
      "gps_tracker": "8BAE470304CC",
      "front_tracker": "8ADC470655DF",
      "rear_tracker": "8ADC4706645F",
      "warehouse": "AGM Bonded Warehouse",
      "status": "Assigned"
    }
  }
}
```

---

### 20.3 Frontend UI Integration Specifications

#### 1. Replace Image Candidate Grid (`core/templates/core/modals.html` & `core/static/core/css/tab_queue.css`)
- **Target Container**: `#replace-candidates-grid`
- **Target Styles**:
```css
/* Ensure maximum 3 cards per row with readable thumbnail height */
#replace-candidates-grid {
  display: grid !important;
  grid-template-columns: repeat(3, minmax(0, 1fr)) !important;
  gap: 14px !important;
  max-height: 480px;
  overflow-y: auto;
  padding: 8px 4px;
}

@media (max-width: 768px) {
  #replace-candidates-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr)) !important;
  }
}

.replace-candidate-card {
  border: 1px solid rgba(255, 255, 255, 0.12);
  border-radius: 8px;
  background: #0a0d14;
  overflow: hidden;
  cursor: pointer;
  transition: border-color 0.18s ease, transform 0.15s ease, box-shadow 0.18s ease;
}

.replace-candidate-card:hover {
  border-color: var(--ug-yellow, #f59e0b);
  transform: translateY(-2px);
}

.replace-candidate-card.selected {
  border-color: var(--ug-yellow, #f59e0b);
  box-shadow: 0 0 0 2px rgba(245, 158, 11, 0.4);
}

.replace-candidate-img {
  width: 100%;
  height: 160px;
  object-fit: contain;
  background: #05070a;
  display: block;
}

.replace-candidate-meta {
  padding: 6px 10px;
  font-size: 11px;
  color: var(--ug-text-secondary, #94a3b8);
  display: flex;
  justify-content: space-between;
  border-top: 1px solid rgba(255, 255, 255, 0.06);
}
```

#### 2. Fixed Sticky Top Header in Queue Inspection Studio (`core/static/core/css/tab_queue.css`)
- **Target Selector**: `.inspection-studio-pane .detail-banner-card`
- **Target Styles**:
```css
/* Sticky top bar keeps Back/Close and pair summary permanently pinned */
.inspection-studio-pane .detail-banner-card {
  position: sticky !important;
  top: 0 !important;
  z-index: 120 !important;
  background: var(--ug-black-card, #10141d) !important;
  border-bottom: 2px solid var(--ug-yellow, #f59e0b) !important;
  box-shadow: 0 4px 16px rgba(0, 0, 0, 0.5) !important;
  margin-bottom: 16px !important;
  padding: 12px 18px !important;
}

/* Ensure studio scrollable viewport allows sticky children */
.inspection-studio-pane {
  overflow-y: auto;
  position: relative;
}
```

#### 3. Top Hardware & Telematics Details Card (`core/templates/core/tabs/tab_queue.html` & `core/static/core/js/tab_queue.js`)
- **HTML Template Structure** (Insert directly below `.detail-banner-card` inside `.inspection-studio-pane`):
```html
<div class="card hardware-telematics-card mb-3" id="queue-hardware-card" style="display: none; background: #0c1017; border: 1px solid rgba(255,255,255,0.1); border-radius: 8px;">
  <div class="card-body p-3">
    <div class="row g-3">
      <!-- Column 1: Order Details -->
      <div class="col-md-4 border-end border-secondary border-opacity-25">
        <h6 class="text-uppercase text-muted fw-bold mb-2" style="font-size: 11px; letter-spacing: 0.5px; color: var(--ug-yellow, #f59e0b) !important;">
          📋 Order Details
        </h6>
        <div class="mb-1 d-flex justify-content-between">
          <span class="text-muted small">Service Type:</span>
          <span class="fw-semibold small text-light" id="hw-service-type">First Time Registration</span>
        </div>
        <div class="mb-1 d-flex justify-content-between">
          <span class="text-muted small">Vehicle VIN/Chassis:</span>
          <span class="fw-semibold small font-monospace text-light" id="hw-vin">—</span>
        </div>
        <div class="d-flex justify-content-between">
          <span class="text-muted small">Old Plate Number:</span>
          <span class="fw-semibold small text-light" id="hw-old-plate">—</span>
        </div>
      </div>

      <!-- Column 2: Plate Details -->
      <div class="col-md-4 border-end border-secondary border-opacity-25">
        <h6 class="text-uppercase text-muted fw-bold mb-2" style="font-size: 11px; letter-spacing: 0.5px; color: var(--ug-yellow, #f59e0b) !important;">
          🏷️ Plate Details
        </h6>
        <div class="mb-1 d-flex justify-content-between">
          <span class="text-muted small">Registration Number:</span>
          <span class="fw-bold small text-warning" id="hw-reg-num">—</span>
        </div>
        <div class="mb-1 d-flex justify-content-between">
          <span class="text-muted small">Front Plate:</span>
          <span class="fw-semibold small font-monospace text-light" id="hw-front-plate">—</span>
        </div>
        <div class="d-flex justify-content-between">
          <span class="text-muted small">Rear Plate:</span>
          <span class="fw-semibold small font-monospace text-light" id="hw-rear-plate">—</span>
        </div>
      </div>

      <!-- Column 3: Tracker Details -->
      <div class="col-md-4">
        <h6 class="text-uppercase text-muted fw-bold mb-2" style="font-size: 11px; letter-spacing: 0.5px; color: var(--ug-yellow, #f59e0b) !important;">
          📡 Tracker Details
        </h6>
        <div class="mb-1 d-flex justify-content-between">
          <span class="text-muted small">GPS Tracker:</span>
          <span class="fw-semibold small font-monospace text-light" id="hw-gps-tracker">—</span>
        </div>
        <div class="mb-1 d-flex justify-content-between">
          <span class="text-muted small">Front Beacon:</span>
          <span class="fw-semibold small font-monospace text-light" id="hw-front-beacon">—</span>
        </div>
        <div class="d-flex justify-content-between">
          <span class="text-muted small">Rear Beacon:</span>
          <span class="fw-semibold small font-monospace text-light" id="hw-rear-beacon">—</span>
        </div>
      </div>
    </div>
  </div>
</div>
```

- **JavaScript Data Binding (`core/static/core/js/tab_queue.js`)**:
In `renderPairDetail(pair)` / `loadPairDetail(pairId)`:
```javascript
const hwCard = document.getElementById('queue-hardware-card');
if (hwCard) {
  const hw = pair.hardware || (pair.order ? {
    service_type: pair.order.service_type,
    vin: pair.order.vin,
    old_registration_number: pair.order.old_registration_number,
    registration_number: pair.order.registration_number,
    front_plate: pair.order.front_plate_serial,
    rear_plate: pair.order.rear_plate_serial,
    gps_tracker: pair.order.gps_tracker_id,
    front_beacon: pair.order.front_beacon_id,
    rear_beacon: pair.order.rear_beacon_id,
  } : {});

  document.getElementById('hw-service-type').textContent = hw.service_type || 'First Time Registration';
  document.getElementById('hw-vin').textContent = hw.vin || '—';
  document.getElementById('hw-old-plate').textContent = hw.old_registration_number || '—';
  document.getElementById('hw-reg-num').textContent = hw.registration_number || pair.registration_number_detected || '—';
  document.getElementById('hw-front-plate').textContent = hw.front_plate || (pair.kit && pair.kit.front_plate) || '—';
  document.getElementById('hw-rear-plate').textContent = hw.rear_plate || (pair.kit && pair.kit.rear_plate) || '—';
  document.getElementById('hw-gps-tracker').textContent = hw.gps_tracker || (pair.kit && pair.kit.gps_tracker) || '—';
  document.getElementById('hw-front-beacon').textContent = hw.front_beacon || (pair.kit && pair.kit.front_tracker) || '—';
  document.getElementById('hw-rear-beacon').textContent = hw.rear_beacon || (pair.kit && pair.kit.rear_tracker) || '—';

  hwCard.style.display = 'block';
}
```


### 20.4 Implementation & Verification Summary (Completed)
- **Queue Studio Sticky Header**: Configured \.detail-banner-card\ in \core/static/core/css/tab_queue.css\ with \position: sticky; top: 0; z-index: 120; border-bottom: 2px solid var(--ug-yellow); box-shadow: 0 4px 14px rgba(0,0,0,0.45);\ across desktop and mobile viewports.
- **Hardware Telematics Top Card**: Integrated \#queue-hardware-card\ directly below \.detail-banner-card\ in \core/templates/core/tabs/tab_queue.html\ with 3 columns (Order Details, Plate Details, Tracker Details). Wired in \core/static/core/js/tab_queue.js\ to bind \p.hardware\ or \p.order\ dynamically.
- **Candidate Grid 3-in-Row**: Updated \#modal-replace-image\ container in \core/templates/core/modals.html\ and grid styling to \grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 14px; max-height: 480px;\. Increased image candidate height to ppx\ with \object-fit: contain\ in \core/static/core/js/tab_queue.js\.
- **Mobile Off-Conveyor (U-Turn) In-Place Replacement**:
  - \core/views_mobile.py\: Added \is_replacement\ and eplace_sequence_number\ handling in \pi_mobile_upload\. Purges old unsubmitted image in vault before ingesting new photo to preserve exact counts and trajectory alignment.
  - \core/views_mobile.py\: Added \pi_mobile_uturn_undo_snap\ endpoint for 'Retake Last'.
  - \core/static/core/js/mobile_companion.js\: Added \MobileState.inspectedContext\ and \MobileState.uturn.replacingTile\. Retaking from photo inspector replaces tile in-place without incrementing photo counts or shifting trajectory index.
- **Automated Tests**: Unit tests \test_uturn_replace_photo_in_place\ and \test_uturn_undo_snap\ in \core/tests/test_mobile_companion.py\ passed with 100% success.

---

## 21. Stock Tab UI/UX Enhancements: Centralized Refresh, Unified Ledger Modal & Contextual Excel Paste (Completed)

### 21.1 Unified 9-Row Daily Stock Ledger Modal
- **Container**: `#modal-edit-ledger` in `core/templates/core/tabs/tab_stock.html`.
- **Button**: Replaced competing `#btn-open-edit-ledger` and `openLedgerTargetModal` with single `✏️ Edit Ledger (O)`.
- **Sections**:
  1. *Opening Balances*: PSV White, PMO Yellow, Total with "⚡ Auto-Carry Previous Closing" helper button.
  2. *Scheduled Targets*: Scheduled Total, PSV Target, PMO Target.
  3. *Shift Overrides*: Deliveries, Installed, Transfers (In/Out), Closing Overrides, and Physical Count.
  4. *Shift Remarks*: Textarea for shift handover notes.
- **Save Action**: Calls `POST /api/stock/ledger/entry/` atomically.

### 21.2 Centralized One-Tap Refresh (`#btn-refresh-stock-tab`)
- **Location**: `#pane-stock .pane-header .header-actions` next to the shift date selector.
- **Behavior**: Triggered by button click or hotkey `R`. Animates rotating icon, fetches reconciliation, shift details, and blocked plate status, and updates dashboard KPIs.

### 21.3 High-Visibility Display of Kits Not On Stock
- **Filter Pills**: Added `.stock-filter-pills-bar` above `#table-stock-dispatch`:
  - `All Dispatched (N)`
  - `✓ In Stock (N)`
  - `⚠️ Not On Stock (N)` (highlighted in red/amber)
  - `❌ Unallocated Floor (N)`
- **Behavior**: Clicking `⚠️ Not On Stock` filters the table immediately in-memory to show kits requiring warehouse stock transfer.

### 21.4 Context-Aware "Paste from Excel" Modal
- **Container**: `#stock-paste-modal`.
- **Dynamic Configuration**:
  - *Dispatch Mode*: "Paste Dispatched Kits from Excel", with "Check Stock Only" and "Dispatch Plates" buttons.
  - *Movements Mode*: "Paste Stock Movements from Excel", featuring explicit radio buttons:
    - 📦 Inbound Delivery (Add Delivered Kits)
    - ↩️ Line Return (Add Returned Kits)
    - ⇄ Bond Transfer In
    With partner and reference fields.
  - *Safe Audit Mode*: "Paste Safe Room Physical Audit from Excel", recording direct physical inventory counts.



---

## 22. Feature: Reports Tab Operational Stages, Scanned vs Skipped Discrepancy UI, and Centralized CSV Export Hub - [COMPLETED]

### 22.1 Dynamic Order Stages Pill Breakdown
- **Location**: `#pane-reports` inside Category 2 card.
- **Container**: `#report-cat2-stages-pills`.
- **Behavior**: Renders dynamic, real-time stage badges (`Ready for installation`, `Under installation`, `Ready for approve`, etc.) with exact order counts populated from `/api/reports/totals/` without any 100-record query limitations.

### 22.2 Scanned vs Skipped Problem Identifier KPI & Table
- **Location**: `#pane-reports` Category 4 card and dedicated discrepancy section below the unallocated floor table.
- **KPI Card**: `#report-scanned-vs-skipped-ratio`, `#report-skipped-count`, `#report-scanned-vs-skipped-desc`, `#report-skipped-breakdown`.
- **Discrepancy Table**: `#report-skipped-tbody` displaying:
  - Plate with high-visibility problem badges (`⚠️ Skipped Safe Room`, `📷 Missing Photos`).
  - ITMS Order Number & current stage.
  - Audit Reason & Root Cause explanation.
  - VIN & Facility code.
  - Actionable resolution guidance.
- **Actions**:
  - `copySkippedRawPlates()`: Quick one-click copy of all problem plates for floor supervisors and MVR officers.
  - `downloadReportCsv('scanned_vs_skipped')`: Instant CSV download.
  - `#report-skipped-search`: Real-time instant text search filter.

### 22.3 Centralized Reports Export Center
- **Menu**: `#shift-csv-dropdown` in Reports Tab header.
- **Endpoints & Types**: All operational exports unified under `downloadReportCsv(type)` calling `/api/export/report/?type=<type>&date=<suffix>`:
  - 📑 Master Verification Pairs CSV (`master`)
  - 📊 Order Stages Breakdown CSV (`stages`)
  - ⚠️ Scanned vs Skipped Discrepancy CSV (`scanned_vs_skipped`)
  - 🔴 Floor Unallocated Kits CSV (`unallocated`)
  - 🔵 Completed Archive Orders CSV (`archived`)
  - 🟡 Active Pending Orders CSV (`pending`)

### 22.4 Scoped Safe-Room Stock Tab Exports
- **Menu**: `#stock-export-dropdown` in Stock Tab header.
- **Scope**: Exclusively exports safe-room warehouse inventory:
  - Daily Reconciliation Ledger CSV
  - Safe Room Dispatches CSV
  - Inbound Deliveries & Movements CSV
  - Safe Room Physical Audit Scans CSV
  - Safe Room Unregistered Plates CSV
  - Blocked / Not On Stock CSV
- Eliminated cross-cutting order and verification exports from the Stock Tab.


### Frontend & UI/UX Update: History Tab Distinct Filter Chips, Dual Photo Thumbnails & Lightbox View (09 November 2026)
- **Status:** COMPLETED & TESTED
- **Key Enhancements Implemented:**
  1. **6 Distinct Subnavigation Filter Chips in `#pane-history`:**
     - `All Events` (`data-hfilter="ALL"`)
     - `Submissions` (`data-hfilter="SUBMISSIONS"`)
     - `Approvals` (`data-hfilter="APPROVALS"`)
     - `Overrides` (`data-hfilter="OVERRIDES"`)
     - `Issues & Fails` (`data-hfilter="ISSUES"`)
     - `Stock & Audits` (`data-hfilter="STOCK"`)
     - Full tooltips, active amber accent styling (`#f59e0b`), backward compatibility with legacy filter strings (`SUBMITTED`, `FAILED`).
  2. **Dedicated Evidence Photos Column in Desktop Grid Table (`.itms-grid-table`):**
     - Dual thumbnail previews (Front and Rear, 44x32px) positioned between Plate and Matched Order #.
     - Single-tap/click triggers full-resolution image zoom in modal lightbox (`openLightbox`).
     - Error fallback gracefully hides failed thumbnails without broken image boxes.
  3. **Touch-Optimized Photo Strips on Mobile Touch Cards (`.history-card-item`):**
     - Side-by-side front and rear cards (height: 74px) with high-contrast `FRONT` and `REAR` tags.
     - Tapping a photo opens full image in lightbox with `event.stopPropagation()`, preserving tap-to-inspect detail on the rest of the card.
  4. **Multi-Angle Audit Detail Modal Enhancements (`#modal-history-detail`):**
     - Front and rear photo preview boxes dynamically show or hide based on available angles.
     - Click handler loads full uncompressed vault photo into lightbox.

---

## 23. Feature: Sibling Series Collision Confirmation Modal & Dual-Category Unallocated Kits UI - [BACKEND READY]

The Backend & DevOps team has completed and verified the core backend services, endpoints, and validation protocols for:
1. **Sibling Plate Collision Detection (`UMA496QV` vs `UMA496QW`)**
2. **Dual-Category Unallocated Kit Tracking (`NOT_ON_STOCK` vs `SKIPPED_BY_MVR`)**
3. **Instant Stock Modal Ingress & Auto-Pruning of Installed Kits**

### 23.1 Sibling Series Collision Confirmation Modal (`tab_queue.js` & `QuickPlateTypeModal`)
- **Trigger**: An operator attempts to link an order or manually override a plate (e.g. `UMA496QV`) when active sibling plates sharing the exact same numeric sequence (e.g. `UMA496QW`) exist in active orders, dispatches, or review queue.
- **Backend Response**:
  `POST /api/pairs/<pair_id>/action/` returns HTTP 200 with JSON:
  ```json
  {
    "success": false,
    "requires_confirmation": true,
    "confirmation_type": "SIBLING_PLATE_COLLISION",
    "error": "Sibling series collision detected! The numeric sequence '496' is shared by sibling plate(s): UMA496QW. Please verify that the vehicle photo and physical plate strictly match 'UMA496QV' before confirming.",
    "target_plate": "UMA496QV",
    "numeric_digits": "496",
    "sibling_plates": ["UMA496QW"],
    "sibling_orders": [
      {
        "order_id": 1045,
        "order_number": "PO-UMA496QW-01",
        "registration_number": "UMA496QW",
        "status": "Pending",
        "chassis": "MD2A..."
      }
    ],
    "code": "SIBLING_PLATE_COLLISION"
  }
  ```
- **Frontend Action Required**:
  1. Catch `res.requires_confirmation === true && res.confirmation_type === 'SIBLING_PLATE_COLLISION'`.
  2. Display a high-visibility warning modal / confirmation dialog `#modal-sibling-collision`:
     - Header: `⚠️ Sibling Plate Series Alert` (amber background).
     - Body: Explains that plate `UMA496QV` shares digits `496` with sibling series `UMA496QW`. Prompts the operator to inspect the front/rear photos to ensure they are not confusing sibling bikes.
     - Buttons: `[Cancel]` and `[Confirm & Link Anyway]` (primary).
  3. When the operator clicks `[Confirm & Link Anyway]`, re-send the POST payload with `confirm_sibling: true`:
     ```javascript
     fetch(`/api/pairs/${pairId}/action/`, {
       method: 'POST',
       headers: { 'Content-Type': 'application/json' },
       body: JSON.stringify({
         action: 'link_order',
         order_id: targetOrderId,
         confirm_sibling: true
       })
     });
     ```
  4. The backend will proceed with the link and tag the audit log / operator note with `[SIBLING_OVERRIDE_CONFIRMED: UMA496QW]`.

---

### 23.2 Dual-Category Unallocated Kits Tables (`tab_stock.html` / `tab_reports.html`)
- **Endpoints**:
  - `GET /api/stock/unallocated/?date_suffix=<suffix>` (JSON)
  - `GET /api/stock/unallocated/?date_suffix=<suffix>&format=csv` (Direct CSV download)
- **JSON Structure**:
  ```json
  {
    "success": true,
    "work_date_suffix": "10.11.2026",
    "warehouse_code": "AGM",
    "total_unallocated": 12,
    "not_on_stock": {
      "count": 4,
      "plates": ["UMA496QV", "UMA502B"],
      "items": [
        {
          "plate": "UMA496QV",
          "category": "NOT_ON_STOCK",
          "reason": "Not on ITMS Stock (Awaiting Central Depot Inbound - MVR cannot access)",
          "action": "Request Inbound from ITMS Central Depot / Transfer Manager",
          "has_camera_evidence": true,
          "dispatched_by": "Operator Jane",
          "dispatched_at": "2026-11-10 14:22:10"
        }
      ]
    },
    "skipped_by_mvr": {
      "count": 8,
      "plates": ["UMA501A"],
      "items": [
        {
          "plate": "UMA501A",
          "category": "SKIPPED_BY_MVR",
          "reason": "On Stock in warehouse, but skipped by MVR during order allocation",
          "action": "Notify MVR Officer to allocate order in ITMS",
          "has_camera_evidence": false,
          "dispatched_by": "Operator Jane",
          "dispatched_at": "2026-11-10 08:15:00"
        }
      ]
    }
  }
  ```
- **Frontend Action Required**:
  1. In the Stock & Reports discrepancy views, render two distinct sub-tabs or side-by-side tables:
     - **Table 1: Category A — NOT ON STOCK (Awaiting Inbound)**:
       - Plate badge: Red pill `🔴 Not on ITMS Stock`.
       - Explains: Kit was physically scanned/pasted by operator, but is absent from ITMS database. MVR cannot allocate it until central depot processes inbound!
       - Action: "Request Inbound from Central Depot".
     - **Table 2: Category B — SKIPPED BY MVR (Pending Allocation)**:
       - Plate badge: Amber pill `🟡 Skipped by MVR`.
       - Explains: Kit exists in safe-room stock, but MVR officer skipped creating an order.
       - Action: "Notify MVR Officer to allocate order".
  2. Add `[📥 Export Unallocated CSV]` button linking to `/api/stock/unallocated/?date_suffix=${currentSuffix}&format=csv`.

---

### 23.3 Stock Modal Performance (<50ms Open Time) & Dynamic Pruning
- **Enhancement**:
  - `GET /api/stock/blocked-plates/` no longer executes synchronous external HTTP scraping against ITMS on modal open.
  - Returns local database records in < 50ms.
  - Background thread asynchronously refreshes live ITMS stock without freezing the UI.
  - If a plate was previously in `StockBlockedScan` ("Set Aside / Not on stock") but now appears in an installed/archived order or submitted vehicle pair:
    - Backend automatically prunes the record from the database.
    - Status dynamically displays as `Pruned (Installed / Closed)` rather than `Set Box Aside`.

---

## 24. Feature: Edit Ledger Modal Overrides & Returned Count Support

### 24.1 Endpoint Contract: `POST /api/stock/ledger/entry/`
- **Decorator Update**:
  - Endpoint now allows expired or unlinked authenticated Copilot operators to save overrides without 412 or 401 error blocks (`allow_expired=True, allow_unlinked=True`).
- **Supported Payload Fields**:
  ```json
  {
    "target_date_suffix": "101126",
    "storage_bond_name": "AGM / SPIRO",
    "opening_balance_psv": 175,
    "opening_balance_pmo": 0,
    "kits_received_psv": 200,
    "kits_received_pmo": 0,
    "scheduled_psv": 320,
    "scheduled_pmo": 0,
    "scheduled_total": 320,
    "kits_installed_psv": 319,
    "kits_installed_pmo": 0,
    "bond_transfer_in_psv": 0,
    "bond_transfer_in_pmo": 0,
    "bond_transfer_out_psv": 0,
    "bond_transfer_out_pmo": 0,
    "returned_count": 3,
    "dispatched_count": 322,
    "closing_balance_psv": 56,
    "closing_balance_pmo": 0,
    "closing_stock": 56,
    "physical_count": 56,
    "notes": "Reconciled daily shift: Opening 175, Received 200, Scheduled 320, Installed 319, Returned 03, Closing 56"
  }
  ```

### 24.2 UI Recommendations for `modal-edit-ledger` (`core/templates/core/modals.html` & `tab_stock.js`)
1. **Optional "Returned Kits" Row in Modal Table**:
   - In `modal-edit-ledger`, add an input row for `Returned Kits`:
     ```html
     <tr>
         <td style="font-weight:700; color:#ffffff !important;">Returned to Safe Room</td>
         <td colspan="2"><input type="number" id="edit-ledger-returned" class="form-control" style="width:100%; text-align:center; font-family:var(--font-mono); font-weight:700; background:#0c1017; color:#ffffff; border:1px solid rgba(255,255,255,0.2);" placeholder="e.g. 3"></td>
         <td id="edit-ledger-returned-total" style="text-align:center; font-family:var(--font-mono); font-weight:800; color:#ffffff !important;">0</td>
     </tr>
     ```
2. **`tab_stock.js` Updates**:
   - In `prefillEditLedgerFromCurrent()`:
     - Read `lastReconData.returned_count` or `lastReconData.total.returned` and populate `edit-ledger-returned`.
   - In `submitEditLedger()`:
     - Include `returned_count: optInt('edit-ledger-returned')` in the JSON payload sent to `/api/stock/ledger/entry/`.

---

## 25. Feature: Mobile Companion Stability (IndexedDB), Shutter Auto-Switch, Calendar Date Selector & Quick Install UI - [COMPLETED]

### 25.1 Mobile Companion: Off-Conveyor Camera Shutter Auto-Switch
- **Files**:
  - `core/templates/core/mobile_companion.html`
  - `core/static/core/js/mobile_companion.js`
- **Identified Issue**:
  - When starting off-conveyor walks with FRONT first (`startLeg === "FRONT"`), the camera shutter button does not switch to REAR, and tapping the road steps uses blocking browser `confirm()` calls that mobile browsers often suppress.
- **Frontend Action Items**:
  1. In `safeSwitchLeg(targetLeg)` and `confirmTurnaround()`:
     - Remove blocking native `confirm(...)` modal dialogs which mobile Chrome suppresses.
     - Replace with instant switch + vibrating haptic feedback (`navigator.vibrate([60])`) and toast notification (`showMobileToast("Switched to snapping REARS")`).
  2. In `applyUturnPhaseUI(phase)`:
     - Ensure the primary shutter button (`#btn-big-shutter`) updates its title and styling dynamically to `Snap Rear #...` immediately upon switching phase from FRONT.

### 25.2 Mobile Companion: Low-Memory Crash Prevention (Persistent IndexedDB)
- **Files**:
  - `core/static/core/js/mobile_companion.js`
- **Identified Issue**:
  - Snapping 40–80 high-resolution photos in memory fills JavaScript heap and crashes low-RAM mobile browsers when receiving push notifications or backgrounding.
- **Frontend Action Items**:
  1. **Zero-In-Memory-Blobs Architecture**:
     - Do NOT hold full `File` or `Blob` objects or large Base64 DataURLs in global arrays (`MobileState.uturn.recentTiles`, `MobileOrderState`).
     - Immediately save captured Blobs to IndexedDB store (`STORE_NAME = "outbox_queue"`).
     - Store only lightweight metadata in memory: `{ id, orientation, seqNum, timestamp }`.
  2. **On-Demand Inspection**:
     - When an operator taps a preview tile to open `photo-lightbox-modal`, load the photo Blob on-demand from IndexedDB by `id` using `URL.createObjectURL(blob)`.
     - Call `URL.revokeObjectURL()` upon closing the inspector.
  3. **Auto-Purge on Server Confirmation**:
     - When the background sync worker drains the outbox and receives HTTP 200 `{ success: true, ... }` from `/api/mobile/upload/`, delete the item from IndexedDB immediately to free device storage.

### 25.3 Global Shift Date Selector: Modern Calendar Module
- **Files**:
  - `core/templates/core/base.html`
  - `core/static/core/js/pipeline.js`
- **Identified Issue**:
  - The legacy `<select>` dropdown feels dated and does not allow selecting arbitrary dates easily.
- **Frontend Action Items**:
  1. In `core/templates/core/base.html` (`.drawer-shift-box` and header):
     - Replace or supplement the `<select>` dropdown with an interactive `<input type="date" class="header-shift-datepicker">` matching the design in Settings under Shift Data (`#settings-manual-date-picker`).
  2. In `core/static/core/js/pipeline.js`:
     - Bind date picker `onchange` to `window.setGlobalShiftDate(this.value)`.
     - Ensure all components update when `shiftDateChanged` event fires.

### 25.4 Batches Tab: Global Shift Date Scoping
- **Files**:
  - `core/static/core/js/tab_batches.js`
  - `core/static/core/js/pipeline.js`
- **Identified Issue**:
  - The Batches tab ignores the active operating shift date and only loads today's batches.
- **Backend Contract Added**:
  - `GET /api/batches/?date=<suffix>` or `GET /api/batches/?date=<YYYY-MM-DD>` strictly filters batches for that selected shift date and returns `{ success: true, batches: [...], target_date: "...", date_suffix: "..." }`.
- **Frontend Action Items**:
  1. In `tab_batches.js:loadBatchesList()`:
     - Pass the active shift date: `fetch('/api/batches/?date=' + encodeURIComponent(currentShiftDate))`.
  2. In `pipeline.js:setGlobalShiftDate()`:
     - Trigger batch reload: `if (typeof loadBatchesList === "function") { loadBatchesList(); }`.

### 25.5 Quick Install: Instant Search & Submission Flow
- **Files**:
  - `core/templates/core/mobile_companion.html`
  - `core/static/core/js/mobile_companion.js`
- **Backend Endpoints Verified**:
  - `GET /api/orders/?search=<query>&limit=10` (instant search by Order #, Registration Plate, or VIN).
  - `POST /api/orders/<order_ident>/install/` (FormData: `action=submit`, `front_photo`, `rear_photo`, `front_plate_id`, `rear_plate_id`, `tracker_id`, `dry_run`).
- **Frontend Action Items**:
  1. In `mobile_companion.html`:
     - Replace the bulky `<select id="m-order-picker-select">` with a fast search input `<input type="text" id="m-order-search-input" placeholder="Search Order # or Number Plate...">` with a debounced autocomplete list.
     - Reduce repetitive instructions and card padding for a clean, single-screen layout.
  2. In `mobile_companion.js`:
     - Verify `submitMobileOrderInstall()` reads the selected order, attaches `front_photo` and `rear_photo` from the dropzone files, and submits via `POST /api/orders/${orderNumber}/install/`.
     - On HTTP 200, update status badge to `INSTALLED`, show a confirmation toast, and reset form for the next order.

---

## 26. SonarQube Code Quality & Security Gate Remediation [COMPLETED]

### 26.1 Blocker: Undeclared Global Variables (`javascript:S2703`) [RESOLVED]
- **Files**:
  - `core/static/core/js/tab_itms.js` (lines 223–229, 283, 335)
  - `core/static/core/js/navigation.js` (lines 15, 56)
  - `core/static/core/js/pipeline.js` (lines 1040, 1048)
- **Remediation**:
  - In `tab_itms.js`: Added explicit module-scoped `let` declarations (`itmsCurrentSubview`, `itmsExplorerSource`, `itmsExplorerOrders`, `itmsExplorerPage`, `itmsExplorerSearch`, `selectedItmsOrder`).
  - In `navigation.js`: Declared `let activeNavTab = typeof window.activeNavTab !== "undefined" ? window.activeNavTab : 1; window.activeNavTab = activeNavTab;` and synchronized `window.activeNavTab` in `switchNavTab`.
  - In `pipeline.js`: Declared `let reportCurrentDate = data.active_shift.suffix;` and `let currentStockDateSuffix = data.active_shift.suffix;` with safe `window` property synchronization.

### 26.2 Blocker: DOM XSS via Unsanitized User Input (`jssecurity:S5696`) [RESOLVED]
- **Files**:
  - `core/static/core/js/mobile_companion.js` (lines 33, 1646, 2709, 2721, 3441)
  - `core/static/core/js/tab_stock.js` (lines 14, 1090)
- **Remediation**:
  - In `mobile_companion.js`:
    - Added standard `escapeHtml(str)` utility.
    - Converted `renderBlockedPlatesTray()` to safe DOM element creation (`document.createElement` / `replaceChildren` / `.textContent`) and attached discrete event listeners, eliminating inline string interpolation.
    - Refactored `btnFinish.innerHTML` in off-conveyor walk mode to `btnFinish.textContent`.
    - Sanitized order autocomplete dropdown generation using programmatic DOM node generation (`replaceChildren`, `.textContent`, `addEventListener`).
    - Refactored `m-order-picker-select` option generation using `replaceChildren()` and `document.createElement("option")`.
  - In `tab_stock.js`:
    - Added `escapeHtml(str)` utility.
    - Sanitized all dynamic user / plate / category / reason variables before inserting into `not-on-stock-table-body` innerHTML.

### 26.3 Major: Accessibility - Form Inputs Without Labels (`Web:InputWithoutLabelCheck`) [RESOLVED]
- **Files**:
  - `core/templates/core/base.html` (lines 122, 123, 179, 183)
  - `core/templates/core/mobile_companion.html` (lines 408, 458, 468, 508, 513, 519, 525, 529, 550, 570, 581, 622, 623, 624)
- **Remediation**:
  - Added descriptive `aria-label` attributes to desktop and drawer shift calendar datepickers (`#header-global-shift-date`, `#drawer-global-shift-date`) and shift selects (`#header-global-shift-select`, `#drawer-global-shift-select`).
  - Added descriptive `aria-label` and `for="..."` pairings across all input and select fields in `mobile_companion.html` (order search, hardware serial inputs, file upload camera inputs, and dry-run checkbox).

---

## 27. Feature: Shift Date Selector Consolidation, Laptop Calendar Picker & High-Res Replace Evidence Photo Modal [COMPLETED]

### 27.1 Consolidated Single Shift Date Selector (Header Bar Only) [COMPLETED]
- **User Request & Rationale**:
  - Screenshot `Screenshot 2026-11-11 072757.png` showed multiple redundant shift date selection areas on the desktop view. The user specified: *"one shows many shift date selection areas; yet we need one; we keep the one very top; i have also noted the date picker calender works on phones not laptops"*.
- **Target Files**:
  - `core/templates/core/base.html`
  - `core/templates/core/tabs/tab_dashboard.html`
  - `core/templates/core/tabs/tab_stock.html`
  - `core/static/core/css/app_layout.css`
  - `core/static/core/js/pipeline.js`
- **Frontend Action Items Completed**:
  1. **Hide Mobile Drawer Shift Box on Desktop (`core/static/core/css/app_layout.css`)**:
     - Added `.drawer-shift-box { display: none; }` to desktop scope and `.drawer-shift-box { display: block; }` inside `@media (max-width: 991px)`, eliminating desktop drawer leakage into navigation tabs.
  2. **Remove Redundant Selectors on Dashboard & Stock Tabs**:
     - In `core/templates/core/tabs/tab_dashboard.html`: Removed redundant `.dash-shift-selector-wrap` (`#dash-global-shift-select` and Today button). Retained informative status badge and shift date text.
     - In `core/templates/core/tabs/tab_stock.html`: Removed `#stock-date-display` which duplicated `#stock-active-shift-badge`.
  3. **Laptop Calendar Picker Support (`.showPicker()`)**:
     - In `core/templates/core/base.html`: Added `onclick="try{if(typeof this.showPicker==='function'){this.showPicker();}}catch(e){}"` directly to `#header-global-shift-date` and `#drawer-global-shift-date`.
     - In `core/static/core/js/pipeline.js`: Added `attachLaptopCalendarPicker` to register click handlers invoking `.showPicker()` across all `.header-shift-datepicker` inputs on DOM ready and dynamically during shift sync.
     - In `core/static/core/css/app_layout.css`: Styled `.header-shift-datepicker` and `::-webkit-calendar-picker-indicator` with pointer cursor and bright cyan inverted calendar icon filter.

### 27.2 Crisp High-Resolution Replace Evidence Photo Modal [COMPLETED]
- **User Request & Rationale**:
  - Screenshot `Screenshot 2026-11-10 201742.png` showed blurred, pixelated thumbnail images in the "Pick from Batch" grid inside `#modal-replace-image`.
  - Backend now generates high-fidelity WebP previews (960x720, Lanczos) and returns `preview_url` and full `url`.
- **Target Files**:
  - `core/static/core/js/tab_queue.js`
  - `core/templates/core/modals.html`
- **Frontend Action Items Completed**:
  1. In `core/static/core/js/tab_queue.js`:
     - Updated candidate image source from `thumb_url` to `c.preview_url || c.url || c.thumb_url`.
     - Added `loading="lazy"` and `image-rendering: -webkit-optimize-contrast; object-fit: contain; width: 100%; height: 100%;`.
     - Placed preview inside a clean dark canvas container (`#070a10`) with `height: 165px;`.
  2. In `core/templates/core/modals.html` & `core/static/core/css/modals.css`:
     - Ensured `.candidate-tile` styling provides crisp dark background (`#111622`), subtle 2px border, clean hover lifts, and high-visibility `#ffd100` 2px selected border.

---

## 28. Feature: Conflict Tab Order Linking Fix, Batches Scope Consolidation & Quick Photo-to-Order Link Workflow [COMPLETED]

### 28.1 Queue Tab: Fix Order Linking from Conflict Tab [COMPLETED]
- **Identified Issue**:
  - Operators were unable to link orders to pairs in the Conflict filter.
  - Sibling series collision checks on the backend returned `requires_confirmation: True`, but `tab_queue.js` had zero handling for `requires_confirmation` / `confirm_sibling`, treating it as a fatal error and showing a red toast.
  - Additionally, if `search` was empty or plate was unrecognized, `api_orders_list` threw HTTP 412 if the operator's ITMS web session was unlinked/expired.
- **Backend Fix Landed**:
  - `core/views/pairs.py`: Explicit operator order selection (`order_id` passed) or `confirm_sibling=1` now bypasses blocking and links the order cleanly. If claimed by another unsubmitted pair, it safely reassigns.
  - `core/views/orders.py`: `api_orders_list` now has `allow_unlinked=True, allow_expired=True` so browsing orders for linking never 412s.
- **Target Files**:
  - `core/static/core/js/tab_queue.js`
  - `core/templates/core/tabs/tab_queue.html`
- **Frontend Action Items Completed**:
  1. In `core/static/core/js/tab_queue.js`:
     - In `linkOrderToPair(orderId, confirmSibling=false)`:
       - Sends `confirm_sibling=1` when `confirmSibling` is true.
       - Intercepts `data.requires_confirmation`: Prompts the operator with warning confirmation dialog and, if confirmed, re-calls `linkOrderToPair(orderId, true)`.
     - In `submitUnifiedLinkOrder(confirmSibling=false)`:
       - Intercepts `data.requires_confirmation`: Prompts the operator and re-sends with `confirm_sibling=1`.
     - In `searchOrdersForLinking(q)`:
       - When `q` is empty, "UNKNOWN", or yields no exact match, falls back to fetching all active unlinked orders from `/api/orders/?limit=50`.
       - Renders a clean notice *"Select an active order below to link & close:"* with 1-click `Link ➜` buttons on every row.
     - In `openUnifiedLinkModal(pairId, defaultPlate)`:
       - Pre-populates the modal and queries orders on demand, exported on `window.openUnifiedLinkModal`.

### 28.2 Batches Tab: Scope Filter Consolidation [COMPLETED]
- **Identified Issue**:
  - The Batches tab had multiple competing date scope buttons (`Today's Batches`, `Active Batch`, `Prior Carryover`, `All Batches` on desktop and mobile) which conflicted with the top header shift date selector.
  - Selecting a date from the top header caused the Batches tab to fail or show contradictory labels.
- **Backend Fix Landed**:
  - `core/views/upload.py` (`api_batches_list`): Fully supports `scope=ALL` (all historical batches) and `scope=SHIFT` / `date=<date>` (Kampala timezone range filtering + `batch_id` date matching). Removed restrictive operator filtering so batches are never hidden between facility operators.
- **Target Files**:
  - `core/templates/core/tabs/tab_batches.html`
  - `core/static/core/js/tab_batches.js`
- **Frontend Action Items Completed**:
  1. In `core/templates/core/tabs/tab_batches.html`:
     - Replaced the 4 scope buttons on both desktop and mobile with a consolidated 2-way toggle:
       - `[📅 Shift Batches]` (`id="btn-bscope-shift"`, active by default)
       - `[🌐 All Batches]` (`id="btn-bscope-all"`)
     - Updated `#batches-scope-summary-tag` to show clear status: `Shift: <label> • X batch(es)` or `All Batches • Y total`.
  2. In `core/static/core/js/tab_batches.js`:
     - Implemented `setBatchesScopeMode(mode)` ("SHIFT" vs "ALL").
     - In `fetchBatchesList(shiftDate)`:
       - Queries `/api/batches/?scope=ALL` when in "ALL" mode.
       - Queries `/api/batches/?scope=SHIFT&date=${encodeURIComponent(currentShiftDate)}` when in "SHIFT" mode.
     - Listens for `shiftDateChanged` events from the global header date selector and automatically re-fetches batches in shift mode.

### 28.3 Fast Photo-to-Order Linking ("pictures i need quickly and any order to close") [COMPLETED]
- **Backend Fix Landed**:
  - Created `POST /api/pairs/create/` (accepts `image_id`, creates a new `VehicleInstallationPair` on the fly, and returns `pair_id`).
- **Target Files**:
  - `core/static/core/js/tab_batches.js`
- **Frontend Action Items Completed**:
  1. In `renderFullScaleBatchPhotos(batchId, images)`:
     - For paired photos: Added direct `⚡ Quick Link Order` action button invoking `quickLinkFromBatch(img.pair.pair_id, img.pair.detected_plate)`.
     - For unassigned photos: Added direct `⚡ Pair & Link Order` action button invoking `quickPairAndLinkUnassignedPhoto(img.id, img.orientation, img.detected_plate)`.
  2. Implemented `quickPairAndLinkUnassignedPhoto(imageId, orientation, detectedPlate)`:
     - Posts to `/api/pairs/create/` with `image_id=${imageId}`.
     - Upon receiving `data.pair_id`, automatically invokes `quickLinkFromBatch(data.pair_id, detectedPlate)`.
  3. Implemented `quickLinkFromBatch(pairId, detectedPlate)`:
     - Sets target pair context, opens `modal-edit-plate`, pre-fills plate search, and immediately lists active ITMS orders for 1-click linking.
  4. In `core/templates/core/base.html`:
     - Bumped script query versions: `tab_batches.js?v=28` and `tab_queue.js?v=31`.

---

## 29. Bugfix: Resolve `currentBatchesDateScope` Duplicate Declaration & `initDropzones` ReferenceError [COMPLETED]

### 29.1 Context & Errors Encountered
- Browser console errors reported:
  1. `tab_batches.js?v=28:1 Uncaught SyntaxError: Identifier 'currentBatchesDateScope' has already been declared`
  2. `app.js?v=27:12 Uncaught ReferenceError: initDropzones is not defined at HTMLDocument.<anonymous> (app.js?v=27:12:5)`
- **Root Cause**:
  - `core/static/core/js/state.js` (line 25) declares `var currentBatchesDateScope = "TODAY";` in global scope.
  - `core/static/core/js/tab_batches.js` (line 60) redeclared `let currentBatchesDateScope = "SHIFT";` in the same global scope, causing a fatal `SyntaxError` that aborted parsing of `tab_batches.js` before `initDropzones` could be registered.

### 29.2 Implemented Fixes [COMPLETED]
1. **`core/static/core/js/state.js`**:
   - Updated line 25 to `var currentBatchesDateScope = "SHIFT"; // "SHIFT" | "ALL"`.
2. **`core/static/core/js/tab_batches.js`**:
   - Removed `let` keyword, using `currentBatchesDateScope = "SHIFT";` assignment to reuse the declaration from `state.js`.
   - Explicitly exported `window.initDropzones = initDropzones;` immediately after the `initDropzones` definition.
   - Verified that no other top-level `let`/`const` variables in `tab_batches.js` collide with `state.js`.
3. **`core/templates/core/base.html`**:
   - Bumped cache-busting query versions: `state.js?v=29` and `tab_batches.js?v=29`.

---

## 30. Feature: Scope Review Queue by Selected Shift Date [COMPLETED]

### 30.1 Context & Requirement
- **User Request**: *"we need to improve the queue page to also scope based on seleceted date; to show all pairs worked on that date selected"*
- **Backend Fix Landed**:
  - `core/views/pairs.py` (`api_pairs_list` & `api_batch_submit`):
    - Accepts `?date=<YYYY-MM-DD or DDMMYY or ALL>` and resolves against `date_service.get_active_shift_info()` when omitted.
    - Filters pairs by Kampala timezone day range across `created_at`, `updated_at`, `front_image__captured_at`, `rear_image__captured_at`, `front_image__batch__created_at`, `rear_image__batch__created_at`, `batch_id` date tokens, and `order__order_number__endswith=suffix_str`.
    - Returns `"shift_date"`, `"shift_suffix"`, and `"shift_display"` in `/api/pairs/` JSON response.

### 30.2 Implemented Frontend Changes [COMPLETED]
1. **`core/static/core/js/tab_queue.js`**:
   - Updated `fetchPairs(shiftDate = null)`:
     - Resolves `currentShiftDate` from `shiftDate || (window.activeShiftDateInfo && (window.activeShiftDateInfo.date || window.activeShiftDateInfo.suffix)) || ""`
     - Appends `&date=${encodeURIComponent(currentShiftDate)}` when `activeScope !== "ALL"`.
     - In `#queue-batch-select` dropdown options:
       - Displays `📅 Selected Shift (${escapeHtml(data.shift_display || 'Active Shift')})` on the primary shift option.
     - Updates `#queue-approved-count-text` to display `${pairsData.length} pairs (${data.shift_display || activeScope}) • ${approvedCount} ready`.
     - Exports `window.fetchPairs = fetchPairs`.
   - Added global `shiftDateChanged` event listener:
     - Resets `currentQueueBatchFilter = "ALL"`.
     - Automatically adapts `currentQueueDateScope` between `"ALL"` and `"TODAY"`.
     - Re-fetches pairs for the newly selected shift date: `void fetchPairs(d)`.
   - Wired `approvedBtn.onclick = () => triggerBatchSubmit(activeScope, currentShiftDate);` to pass shift date context.
2. **`core/static/core/js/pipeline.js`**:
   - In `window.setGlobalShiftDate`:
     - Added automatic Queue refresh: `if (typeof fetchPairs === "function") { void fetchPairs(data.active_shift.date || data.active_shift.suffix); }`.
   - In `triggerBatchSubmit(requestedScope, shiftDate = null)`:
     - Passes `&date=${encodeURIComponent(currentShiftDate)}` when loading approved pairs for submission.
3. **`core/templates/core/tabs/tab_queue.html`**:
   - Updated initial `<option value="SCOPE:TODAY" selected>` text to `📅 Selected Shift`.
4. **`core/templates/core/base.html`**:
   - Bumped cache-busting query versions: `tab_queue.js?v=32` and `pipeline.js?v=30`.

---

## 31. Feature: Multi-Layer Queue Filtering Hierarchy (Date -> Batch -> Status) [COMPLETED]

### 31.1 Problem Statement & User Request
- **User Request**:
  *"for the queue tab we need to improve the filturing logic and layers; so first we start with date; these are batches created on that day; two we move the batches; ACTIVE BACTCH; and other batches selected; then once a batch is selected the we move to pairs and show ALL, REVIEW, ISSUEE; DONE; currently i am seeing old batch photos under conflicts"*
- **Defects Identified**:
  - Previously, the queue dropdown mixed scopes (`SCOPE:TODAY`, `SCOPE:ACTIVE_BATCH`, `SCOPE:CARRYOVER`, `SCOPE:ALL`) with individual batch IDs.
  - Selecting `SCOPE:CARRYOVER` or `SCOPE:ALL` (or clicking the empty-state button) dumped all historical conflicts from prior dates (e.g., 207 conflicts from October 25) into the current operator's work queue.
  - When filtering by `ISSUES`, pairs from unrelated old batches were leaking into view because the query was not strictly constrained by the selected batch.

### 31.2 Backend API Capabilities Landed (`core/views/pairs.py`)
1. **Layer 1 (Shift Date)**:
   - `api_pairs_list` accepts `?date=<YYYY-MM-DD | DDMMYY | ALL>`.
   - Strictly scopes to batches created on that target date: `IngestionBatch.objects.filter(Q(created_at__range=(start_dt, end_dt)) | Q(batch_id__icontains=ymd_str) | Q(batch_id__icontains=suffix_str))`.
   - Never leaks old pairs based on transient `updated_at` timestamps.
2. **Layer 2 (Batch Scoping)**:
   - Accepts `?batch=ACTIVE` (or `ACTIVE_BATCH`): strictly filters pairs to the active/latest batch created on that date.
   - Accepts `?batch=ALL` (or `ALL_BATCHES`): filters pairs to all batches created on that date.
   - Accepts specific `?batch=<batch_id>`: strictly filters pairs to that specific batch.
3. **Layer 3 (Status Filtering)**:
   - Accepts `?status=ALL`, `?status=PENDING` / `REVIEW`, `?status=ISSUES` / `CONFLICT`, `?status=APPROVED`, `?status=SUBMITTED`, `?status=DONE`.
   - Returns real-time counts for the selected batch scope in `data.counts`:
     ```json
     "counts": {
       "all": 35,
       "review": 0,
       "approved": 0,
       "submitted": 0,
       "done": 0,
       "issues": 35
     }
     ```
   - Returns `data.active_batch_id`, `data.active_batch_label`, and `data.batches` list for that shift date.

### 31.3 Implemented Frontend Changes [COMPLETED]

#### 1. `core/templates/core/tabs/tab_queue.html`
- Updated `#queue-batch-select` dropdown:
  - Replaced mixed `Date Scope` optgroup with clean batch-focused options (`⚡ Active Batch` as `ACTIVE`, `📁 All Shift Batches` as `ALL`, and dynamic `Individual Batches` optgroup).
- Updated status filter pills:
  - Added count badges: `#qcount-all`, `#qcount-review`, `#qcount-approved`, `#qcount-issues`, `#qcount-done`.
  - Added scoped CSS for `.queue-filter-pill .pill-count`.

#### 2. `core/static/core/js/tab_queue.js`
- Set initial batch state: `let currentQueueBatchFilter = "ACTIVE";`.
- Updated `onQueueScopeSelectChanged(val)`: sets `currentQueueBatchFilter = val || "ACTIVE";` and calls `fetchPairs()`.
- Updated `setWorkQueueFilter(filter)`: activates selected pill and calls `fetchPairs()`.
- Updated `fetchPairs(shiftDate = null)`:
  - Queries `/api/pairs/?batch=${currentQueueBatchFilter}&status=${currentQueueFilter}&date=${currentShiftDate}`.
  - Dynamically populates `#queue-batch-select` with `ACTIVE`, `ALL`, and all shift batches.
  - Dynamically updates pill counters (`#qcount-all`, `#qcount-review`, `#qcount-approved`, `#qcount-issues`, `#qcount-done`) using `data.counts`.
  - Replaced legacy empty-state buttons ("Check Carryover", "View All") with a clean message: *"No pairs in selected batch for this shift date. Upload photos or switch batch."*
- Updated `shiftDateChanged` event listener:
  - Resets `currentQueueBatchFilter = "ACTIVE"`.
  - Re-queries queue pairs for the new shift date: `fetchPairs(d)`.

#### 3. `core/templates/core/base.html`
- Bumped query version to `tab_queue.js?v=33`.

---

## 32. Feature: Fix Batch Submission Button & Scope to All Shift Batches - [COMPLETED]

### 32.1 Problem Statement & Background
1. After the 3-tier filtering hierarchy update in Section 31, the `🚀 Submit Approved` batch submission button stopped working:
   - When the queue defaulted to `currentQueueBatchFilter = "ACTIVE"`, `triggerBatchSubmit` in `pipeline.js` attempted to filter `allScopePairs.filter(p => p.batch_id === currentQueueBatchFilter)`. Since pair batch IDs are concrete strings (e.g. `BATCH-20261112-...`), comparing `p.batch_id === "ACTIVE"` filtered out 100% of pairs, immediately popping up a toast *"No approved pairs ready for submission in ACTIVE"* and preventing the submission confirmation modal from ever opening.
   - The queue toolbar button count was only reading `data.counts.approved` for the active batch. If the active batch had 0 approved pairs while earlier batches on the same shift date had approved pairs, the button remained disabled (`disabled = true`, `opacity: 0.6`) and operators could not submit.
2. The operational requirement is that the batch submission button (`#btn-queue-batch-submit`) must submit **ALL approved pairs for ALL batches** within the selected shift to ITMS.

### 32.2 Backend API Enhancements Landed (`core/views/pairs.py`)
1. `GET /api/pairs/`:
   - Calculates `shift_approved_count`: total approved pairs across **all batches** for the target shift date.
   - Returns `data.shift_approved_count` and `data.counts.shift_approved` in the JSON response alongside per-batch counts.
2. `POST /api/pairs/batch-submit/`:
   - Supports `clean_batch_param in ("ALL", "ALL_BATCHES", "SHIFT")` and `scope="ALL"` or `date="ALL"` to submit approved pairs across all batches in the shift.

### 32.3 Implemented Frontend Changes [COMPLETED]

#### 1. `core/static/core/js/pipeline.js` (`triggerBatchSubmit`)
- In `triggerBatchSubmit(requestedScope, shiftDate = null)`:
  - Removed the broken filter `allScopePairs.filter(p => p.batch_id === currentQueueBatchFilter)`.
  - Queries all approved pairs across all shift batches using `/api/pairs/?batch=ALL&status=APPROVED&limit=500` (scoped by `date=${currentShiftDate}`).
  - Sets target label dynamically: `Shift Batches (${data.shift_display || currentShiftDate})`.
  - Populates modal with `approvedPairs` and sequential execution queue.

#### 2. `core/static/core/js/tab_queue.js`
- In `fetchPairs`:
  - Bound `#btn-queue-batch-submit` and `#queue-approved-count-text` to `shift_approved_count` (`data.shift_approved_count || data.counts.shift_approved`).
  - Wired `approvedBtn.onclick = () => triggerBatchSubmit("ALL", currentShiftDate);`.
- In optimistic approval handler (`approvePairQuick` / `onApprovePair`):
  - Preserved `approvedBtn.onclick = () => triggerBatchSubmit("ALL", currentShiftDate);` and updated approved counters.
- In `renderQueueCards()`:
  - Updated empty-state button to `onclick="triggerBatchSubmit('ALL')"`.

#### 3. `core/templates/core/tabs/tab_queue.html`
- Updated line 116 `#btn-queue-batch-submit` inline onclick to `onclick="triggerBatchSubmit('ALL')"`.

#### 4. `core/templates/core/base.html`
- Bumped cache-busting version to `tab_queue.js?v=34` and `pipeline.js?v=30`.









---

## 33. Redesign Frontend Parity & Missing Elements Audit - [OPEN]

Audit of `itms_redesign` templates and client-side JavaScript against the baseline split app (`itms_verification`) identified missing in-page logos, dropped UI elements in `mobile_companion.html` and `tab_dashboard.html`, and stale `getElementById` / `#id` selectors in `core/static/core/js/`.

### 33.1 Restore In-Page Brand Logos & Auth Head Icons
- **Files**:
  - `core/templates/core/base.html`
  - `governance/templates/governance/_auth_brand.html`
  - `governance/templates/governance/_auth_head.html`
  - `core/templates/core/mobile_companion.html`
- **Requirements**:
  1. **`base.html` (`.side-brand`)**: Replace `<span class="mark" aria-hidden="true"></span>` with `<img src="{% static 'core/logos/favicon-32x32.png' %}" alt="CLOSE Copilot Logo" class="brand-logo-img">` (or render the logo image alongside `.mark`).
  2. **`governance/_auth_brand.html` (`.a-brand`)**: Replace `<span class="a-mark" aria-hidden="true"></span>` with `<img src="{% static 'core/logos/android-chrome-192x192.png' %}" alt="CLOSE Copilot Logo" class="a-logo-img">` so `login.html`, `signup.html`, `signup_verify.html`, and `access_request.html` display the brand logo.
  3. **`governance/_auth_head.html`**: Add missing `<link rel="shortcut icon">`, `favicon-32x32.png`, `favicon-16x16.png`, `apple-touch-icon.png`, `site.webmanifest`, and Open Graph / Twitter image meta tags (`android-chrome-512x512.png`) so `access_request.html` and governance auth pages have full icon/share metadata.
  4. **`mobile_companion.html` (`.mc-head-title`)**: Restore the `favicon-32x32.png` brand logo in the mobile capture header.

### 33.2 Restore Missing Mobile Companion Elements (`mobile_companion.html` / `mobile_companion.js`)
- **Files**:
  - `core/templates/core/mobile_companion.html`
  - `core/static/core/js/mobile_companion.js`
- **Requirements**:
  1. `mobile_companion.js` queries 14 DOM IDs that are currently absent from `mobile_companion.html`. Either restore the corresponding UI elements in `mobile_companion.html` or update `mobile_companion.js` to bind to the redesigned markup:
     - Conveyor/capture status & batch limits: `#conveyor-smart-sub`, `#badge-pair-progress`, `#batch-capacity-bar`, `#batch-rollover-banner`, `#shutter-counter`
     - Network, signal & toast feedback: `#network-alert-banner`, `#signal-pill`, `#signal-text`, `#mobile-toast`
     - Stock live inspector card: `#stock-live-inspector-card`, `#mobile-ins-plate`, `#mobile-ins-cat`, `#mobile-ins-status`, `#mobile-ins-desc`
  2. Verify whether `#device-limit-active-box` (present in `itms_verification/core/templates/core/mobile_companion.html`) is still needed for mobile slot-limit feedback.

### 33.3 Reconcile Stale JS-to-DOM ID References Across Tabs & Modals
- **Files & Missing DOM IDs**:
  1. **`core/static/core/js/tab_queue.js` & `core/templates/core/modals.html`**:
     - `tab_queue.js` references `#btn-modal-unlink` and `#linker-current-order-text`, which are missing from `modals.html`. Restore the unlink button and current-order display in the order-linker modal or update `tab_queue.js` to match the redesigned modal IDs.
  2. **`core/static/core/js/tab_stock.js` & `core/templates/core/tabs/tab_stock.html`**:
     - `modal-edit-ledger` was inlined into `tab_stock.html` using `edit-ledger-*` IDs, but `tab_stock.js` still references `#ledger-opening-pmo`, `#ledger-opening-psv`, `#ledger-opening-total`, `#ledger-remarks`, `#ledger-target-total`, and `#stock-date-display`. Align `tab_stock.js` to use the `edit-ledger-*` IDs and `_day_bar.html`.
  3. **`core/static/core/js/pipeline.js`**:
     - References `#activity-drawer`, `#activity-stream`, `#settings-active-shift-badge`, `#settings-manual-date-input`, `#settings-shift-mode-select`, and `#stock-date-display`, none of which exist in `itms_redesign` templates. Wire pipeline activity feedback to the redesigned UI and `_day_bar.html`.
  4. **`core/static/core/js/tab_dashboard.js` & `core/static/core/js/utils.js` & `core/templates/core/tabs/tab_dashboard.html`**:
     - `tab_dashboard.html` removed the inline Mobile QR/IP selector card (`#dash-mobile-qr-section`, `#dash-qr-canvas`, `#dash-mobile-ip-select`, `#dash-mobile-direct-url`), device pills (`#dash-mobile-devices-pill`, `#dash-mobile-device-names`, `#dash-mobile-photos-counter`), and `#dash-itms-status` / `#dash-vault-status`.
     - `utils.js` still references `#dash-mobile-device-names`, `#dash-mobile-devices-pill`, `#dash-mobile-photos-counter`, and `tab_itms.js` still references `#dash-itms-status`. Either restore a compact device/status summary on Today or clean up those selectors.
  5. **`navigation.js`, `tab_batches.js`, `tab_history.js`, `tab_reports.js`, `tab_settings.js`**:
     - Remove or migrate legacy per-tab date/shift scope selectors superseded by `partials/_day_bar.html` (`#drawer-global-shift-select`, `#batches-scope-summary-tag`, `#btn-bscope-*`, `#btn-hscope-*`, `#btn-toggle-report-scope`, `#report-date-select`, `#report-scope-badge`, `#settings-manual-date-input`, `#settings-shift-mode-select`).

---

## 34. Feature: Backoffice Server Control, Health, Log Tail & Logo - [OPEN]

Backend support for host service control, server health metrics, and whitelisted log tailing has been implemented in `backoffice/server_ops.py`, `backoffice/views.py`, and `backoffice/urls.py`. Additionally, `MaintenanceModeMiddleware` now keeps `/backoffice/` and `Platform Admin` users accessible during maintenance mode.

### 34.1 Backoffice Brand Logo (`backoffice/templates/backoffice/base.html`)
- **File**: `backoffice/templates/backoffice/base.html`
- **Requirements**:
  - Replace `<span class="mark" aria-hidden="true"></span>` in `.bo-brand` with `<img src="{% static 'core/logos/favicon-32x32.png' %}" alt="CLOSE Backoffice Logo" class="brand-logo-img">` so the backoffice sidebar displays the official brand logo.

### 34.2 Technical Screen: Host Service Controls, Health & Log Viewer (`backoffice/templates/backoffice/technical.html`)
- **File**: `backoffice/templates/backoffice/technical.html`
- **Available Context & Endpoints**:
  - `server_health`: `{ platform, pid, disk: { total_gb, used_gb, free_gb, percent_used }, memory: { total_mb, available_mb, percent_used }, load_avg, units: [{ unit, label, state, ok, detail }] }`
  - `host_actions`: `[{ key, label, requires_maintenance }]` (`restart_web`, `reload_nginx`, `stop_web`)
  - `log_sources`: `[{ key, label, path }]` (`web`, `app`, `nginx_error`, `deploy`)
  - `selected_log` & `log_tail`: `{ key, label, path, exists, lines }`
  - `POST /backoffice/technical/` with `action=host_action`, `host_action=<key>`, `reason=<text>`, and step-up password confirmation (`_confirm.html` with `reason_required=1`)
  - JSON polling endpoints:
    - `GET /backoffice/api/server/health/`
    - `GET /backoffice/api/server/logs/?log=<key>&lines=120`
- **Requirements**:
  1. **Server Health & Systemd Units Card**: Display `server_health.disk`, `server_health.memory`, `server_health.load_avg`, and status pills for `server_health.units` (`itms.service`, `nginx.service`, `postgresql.service`), with an optional refresh button polling `/backoffice/api/server/health/`.
  2. **Host Service Control Card**: Render step-up-confirmed forms (`{% include "backoffice/_confirm.html" %}`) for `host_actions` (`restart_web`, `reload_nginx`, `stop_web` with a note that `stop_web` requires maintenance mode to be ON first).
  3. **Server Log Tail Card**: Render a log-source selector (`log_sources`) and `<pre>` log viewer showing `log_tail.lines`, with a refresh button calling `/backoffice/api/server/logs/?log=<key>&lines=120`.

---

## 35. Feature: Remove Hardcoded AGM/SPIRO Bond Names & Support Multi-Bond Switching - [OPEN]

Backend multi-bond isolation has been updated so `GET /api/itms/status/`, `GET/POST /api/itms/warehouses/`, `GET /api/pairs/`, and `GET /api/itms/orders/explorer/` scope to the logged-in user's authorized bond(s) (e.g., `EAGLE` / `EAGLES` vs `AGM`), and `fetch_warehouses_from_itms` no longer maps any warehouse containing `"INSTALLATION"` to `"AGM"`.

To complete multi-bond support (including when an Eagles Team Leader is temporarily granted access to assist AGM and switches bonds via the ITMS Connect warehouse dropdown), remove all hardcoded `"AGM"` / `"SPIRO"` fallback strings in the frontend templates and JS:

### 35.1 Templates (`core/templates/core/`)
1. **`tabs/tab_itms.html`**:
   - Line 36 (`#itms-bond-select`): Remove hardcoded `<option value="AGM">AGM Bonded Warehouse (AGM)</option>` fallback or populate dynamically from `GET /api/itms/warehouses/` (showing a neutral `"Loading bonds..."` option until loaded).
   - Line 52 (`#itms-active-bond-badge`): Replace `"AGM Bonded Warehouse (AGM)"` with `{{ active_bond.name|default:active_bond.code|default:"No bond selected" }}`.
2. **`tabs/tab_stock.html`**:
   - Lines 350–351: Replace hardcoded `<option value="AGM / SPIRO">` and `<option value="SPIRO MAIN">` with dynamic options populated from `warehouses` returned by `/api/itms/warehouses/` (plus the active bond).
3. **`tabs/tab_settings.html`**:
   - Line 98 (`#settings-bond-badge`): Replace `{{ active_bond.code|default:"AGM" }}` with `{{ active_bond.code|default:"—" }}`.
4. **`modals.html`**:
   - Line 418 (`#shift-modal-bond-badge`): Replace `"AGM Bond"` with `{{ active_bond.code|default:"—" }}` and update dynamically when the user switches bonds.
   - Line 507 (`#sync-kits-wh-name`): Replace `"AGM SPIRO"` with `{{ active_bond.name|default:active_bond.code|default:"—" }}` and update dynamically.
5. **`mobile_companion.html`**:
   - Line 350 (`#m-order-warehouse-badge`): Replace `"AGM Bond"` with `"—"` until populated from the order/bond response.

### 35.2 Client-Side JavaScript (`core/static/core/js/`)
1. **`tab_itms.js`**:
   - Line 213: Remove `"AGM"` fallback (`let bondCode = selBond ? selBond.value : "";`).
   - When the user selects a bond in the ITMS Connect warehouse dropdown (`POST /api/itms/warehouses/`), refresh **all** bond-scoped views (`fetchPairs()`, `fetchOrders()`, `refreshStockTab()`, `fetchDashboardStats()`, and update `#itms-active-bond-badge`, `#settings-bond-badge`, `#shift-modal-bond-badge`, `#sync-kits-wh-name`) so switching between `EAGLES` and `AGM` (when assisting) immediately updates every screen.
2. **`tab_stock.js`**:
   - Line 501: Replace `'AGM Bonded Warehouse'` fallback with `kit.warehouse || activeBondName || '—'`.
   - Line 2177: Replace `'AGM / SPIRO'` fallback with the active bond's name/code.
3. **`mobile_companion.js`**:
   - Line 1686: Replace hardcoded `` `Facility: AGM SPIRO` `` with the active bond/warehouse name from mobile status.
   - Line 3623: Replace `"AGM Bond"` fallback with `o.warehouse_name || "—"`.

---

## 36. Feature: Monthly Summary Query & Comprehensive Monthly CSV Export UI - [OPEN]

Backend services and REST/Backoffice endpoints for monthly operational & stock reporting are implemented and verified in `core/services/monthly_report_service.py`, `core/views/monthly_reports.py`, `core/urls.py`, `governance/enforcement.py`, and `backoffice/views.py`.

### 36.1 Available Backend Endpoints
1. **`GET /api/reports/monthly/?month=YYYY-MM[&bond=CODE]`** (Capability: `reports.view` or `dashboard.view`)
   - Scopes automatically to the logged-in user's authorized bond(s) (or `ALL` / chosen bond for Platform Admins & multi-bond Team Leaders).
   - Returns:
     ```json
     {
       "success": true,
       "month": "2026-12",
       "month_label": "December 2026",
       "bond_code": "EAGLES",
       "active_days_count": 8,
       "available_months": ["2026-12", "2026-11"],
       "orders": { "total": 420, "installed": 395, "pending": 25, "install_rate_pct": 94.0, "by_service_type": {}, "by_officer": {} },
       "pairs": { "total": 410, "submitted": 395, "approved": 10, "pending_review": 2, "issues": 3, "manual_overrides": 14 },
       "ingestion": { "batches": 24, "photos_total": 820, "front_photos": 410, "rear_photos": 410 },
       "stock": {
         "opening": { "total": 500, "psv": 400, "pmo": 100 },
         "received": { "total": 600, "psv": 500, "pmo": 100, "deliveries_count": 4 },
         "transfer_in": { "total": 20, "psv": 20, "pmo": 0 },
         "transfer_out": { "total": 10, "psv": 10, "pmo": 0 },
         "dispatched": { "total": 415, "psv": 340, "pmo": 75 },
         "returned": { "total": 20, "psv": 18, "pmo": 2 },
         "safe_audit_scans": 715,
         "blocked_scans": 3,
         "closing": { "total": 715, "psv": 592, "pmo": 123 }
       },
       "daily_rows": [
         {
           "date": "2026-12-08", "suffix": "081226",
           "orders_total": 55, "orders_installed": 52, "orders_pending": 3,
           "pairs_total": 53, "pairs_submitted": 52, "pairs_approved": 1, "pairs_issues": 0,
           "photos_ingested": 106,
           "stock_opening": 500, "stock_received": 150, "stock_transfer_in": 0, "stock_transfer_out": 0,
           "stock_dispatched": 54, "stock_returned": 2, "stock_installed": 52, "stock_closing": 598,
           "stock_physical": 598, "stock_variance": 0
         }
       ]
     }
     ```
2. **`GET /api/reports/monthly/export/?month=YYYY-MM[&bond=CODE][&section=all|daily|orders|pairs|stock]`** (Capability: `reports.export`)
   - Downloads `CLOSE_Monthly_Report_<BOND>_<YYYY-MM>.csv` containing:
     - `section=all` (default): All 5 sections in one CSV (Executive Monthly Totals, Daily Shift Breakdown, Installation Orders, Verification Pairs & Submissions, and Stock Movements).
     - `section=daily|orders|pairs|stock`: Individual flat CSV table for direct Excel pivot/import.
3. **Backoffice Cross-Bond Monthly View & Export (`/backoffice/reports/` & `/backoffice/reports/monthly.csv`)**
   - `backoffice:reports` now receives `monthly`, `selected_bond`, and `bond_options`, and `/backoffice/reports/monthly.csv?month=YYYY-MM&bond=ALL&section=all` downloads the CSV directly in Backoffice.

### 36.2 Frontend UI Requirements
1. **Operator Reports Tab (`core/templates/core/tabs/tab_reports.html` & `core/static/core/js/tab_reports.js`)**:
   - Add a **Day vs. Month** view toggle (or "Monthly summary" section) with a `<input type="month">` / `available_months` selector.
   - Render KPI cards for **Total Orders**, **Installed** (`install_rate_pct`), **Pending**, **Plates Received** (PSV/PMO), **Transfers In/Out**, **Dispatched / Returned**, **Opening -> Closing Stock**, and **Pairs Submitted**.
   - Render the **Daily Shift Breakdown** table from `daily_rows`.
   - Add **Export Monthly CSV** button(s) (`data-cap="reports.export"`) linking to `/api/reports/monthly/export/?month=${selectedMonth}&section=all` (plus optional dropdown for `daily`, `orders`, `pairs`, `stock`).
2. **Backoffice Reports Screen (`backoffice/templates/backoffice/reports.html`)**:
   - Add month (`?month=YYYY-MM`) and bond (`?bond=ALL|<CODE>`) filter form, render the `monthly` summary cards & `monthly.daily_rows` table, and add a **Download Monthly CSV** link to `{% url 'backoffice:reports_monthly_csv' %}?month={{ monthly.month }}&bond={{ selected_bond }}`.

---

## 37. Feature: Operator Support & Triage Console + Audited Support Session UI - [OPEN]

Backend support for **Tier 1 (Zero-Login Backoffice Triage & 1-Click Remote Repair)** and **Tier 2 (Audited, 15-Minute Read-Only / Assist Support Sessions)** is implemented in `backoffice/support_ops.py`, `governance/support_session.py`, `backoffice/views.py`, `governance/views.py`, and `itms_project/settings.py`.

### 37.1 Backoffice Person Page: Support & Triage Section (`backoffice/templates/backoffice/person_detail.html`)
- **Available Template Context on `person_detail`**:
  - `support_triage`:
    - `bonds`: `["EAGLES", ...]`
    - `itms`: `{ has_session, is_authenticated, cookie_valid, itms_email, active_bond_code, active_bond_name, last_verified_at, last_status_message, diagnosis, tone }` (`tone` in `"ok"`, `"danger"`, `"muted"`)
    - `counts`: `{ failed, outbox, conflict, incomplete, approved_ready }`
    - `problem_pairs`: `[{ id, plate, status, facility_code, order_number, is_complete, note, updated_at }]`
    - `recent_batches`: `[{ batch_id, facility_code, ingested_count, failed_count, unprocessed_count, created_at }]`
    - `sync_meta`: `[{ facility_code, warehouse_name, last_orders_synced_at, last_kits_synced_at, total_orders, total_kits, orders_fresh, kits_fresh }]`
  - Live JSON refresh endpoint: `GET /backoffice/api/people/<pk>/triage/`
- **Tier 1 Remote Repair Forms (`POST /backoffice/people/<pk>/`)** (each includes `{% with reason_required=1 %}{% include "backoffice/_confirm.html" %}{% endwith %}`):
  1. `action="support_sync_orders"` (+ optional `bond_code`) — Force-syncs active ITMS orders using the operator's/bond's valid ITMS session and re-matches pending pairs.
  2. `action="support_sync_kits"` (+ optional `bond_code`) — Force-syncs ITMS kits for the bond.
  3. `action="support_retry_submissions"` (+ optional `pair_id`, `bond_code`) — Retries `FAILED` / `OFFLINE_OUTBOX` pairs (or a single `pair_id` row button) with dual audit attribution.
  4. `action="support_rerun_matching"` (+ optional `batch_id`) — Re-runs photo pairing association and order matching.
- **Tier 2 Start Support Session Form (`POST {% url 'backoffice:support_start' person.pk %}`)**:
  - Only show when `not person.is_superuser`.
  - Fields:
    - `mode`: `<select name="mode">` with `read_only` (*"Inspect (Read-only — safe view)"*, default) and `assist` (*"Assist & Fix (Audited actions)"*).
    - `bond_code`: `<select name="bond_code">` populated from `support_triage.bonds` (when multiple bonds exist).
    - `reason`: required `<input type="text" name="reason" minlength="5" required placeholder="e.g. Call from TL: UMA301AA failed to submit">` + step-up `_confirm.html`.
  - Submitting redirects the admin directly to `/` scoped to that operator and bond for 15 minutes.

### 37.2 Sticky Support Session Banner (`core/templates/core/base.html`, `core/templates/core/mobile_companion.html`, `backoffice/templates/backoffice/base.html`)
- **Available Context Variable (via `support_context_processor` on every page) & JSON APIs**:
  - `support_session` (or `null` when inactive):
    `{ active, actor_username, target_id, target_username, target_full_name, bond_code, mode, is_read_only, reason, minutes_left, seconds_left }`
  - `GET /api/support/status/` (and `support_session` key inside `GET /api/me/capabilities/`)
  - `POST /api/support/stop/` -> returns `{ "success": true, "redirect_url": "/backoffice/people/<id>/" }` (or form `POST {% url 'backoffice:support_stop' %}`)
- **Requirements**:
  1. When `{% if support_session and support_session.active %}`, render a high-contrast sticky top banner across `core/base.html` and `mobile_companion.html`:
     - Shows: **"Support session: {{ support_session.target_full_name }} ({{ support_session.bond_code }}) · {% if support_session.is_read_only %}Read-only{% else %}Assist & Fix{% endif %} · {{ support_session.minutes_left }}m left"**
     - Includes an **"Exit to Backoffice"** button (`POST /backoffice/support/stop/` with `{% csrf_token %}` or `fetch('/api/support/stop/', {method:'POST'})` redirecting to `redirect_url`).
  2. In `backoffice/base.html`, if `support_session` is active while browsing Backoffice, show a compact chip with **"Resume / End support for {{ support_session.target_username }}"**.

---

## 38. Feature: Backoffice Services Select & String Settings Rendering - [OPEN]

`governance/services/service_control.py` (`CENTRAL_SETTINGS`) now includes all operational parameters (`vision.positional_disambiguation`, `vision.auto_preprocess_ingest`, `sync.shift_target_date_mode`, `sync.manual_target_date`, `sync.auto_sync_interval_seconds`, `matcher.uturn_threshold_seconds`, `submission.submit_step3`, `submission.request_timeout_seconds`, `submission.circuit_breaker_threshold`, `submission.max_retries`, `compression.*`, `storage.*_retention_days`, `network.*`, `system.theme`, `system.developer_mode`).

### 38.1 `backoffice/templates/backoffice/services.html`
- **Requirements**:
  - In both the **ITMS sync** table and **Other central settings** table, add `{% elif s.type == "select" %}` rendering `<select name="value">{% for opt in s.options %}<option value="{{ opt }}" {% if opt == s.value %}selected{% endif %}>{{ opt }}</option>{% endfor %}</select>`.
  - For `s.type == "str"`, omit `inputmode="numeric"` / `inputmode="decimal"` so text inputs (such as `sync.manual_target_date`) accept date strings cleanly.

---

## 39. Feature: Redesign Frontend Parity — Server Photos Gallery, Replace Grid CSS, Safe Purge Defaults & Order/Kit Flagging - [COMPLETED]

### 39.1 Gaps Identified Against Backend & Legacy App (`itms_verification`)
1. **Operator Batches Tab Missing Server-Wide Photo Gallery (`GET /api/images/`)**:
   - Backend `GET /api/images/` is live in `core/views/upload.py` (`core/urls.py`) and returns `{ total, page, page_size, total_pages, accounts, facilities, images }`, scoped automatically to the logged-in operator's account/bond.
   - `core/templates/core/tabs/tab_batches.html` and `core/static/core/js/tab_batches.js` currently lack the **All Server Photos** toggle, filter bar (`q`, `account_email`, `facility`, `status`, `orientation`, `date`, `include_pruned`), photo grid, pagination, and full-size lightbox modal (`#modal-server-photo-lightbox`).
2. **Replace Image Grid Collapse & Default Delete/Purge Checkboxes**:
   - In `core/templates/core/modals.html`, `#delete-pair-purge-files` and `#replace-purge-old-chk` are `checked` by default.
   - In `core/static/core/js/tab_queue.js`, `openDeletePairModal()` forces `purgeChk.checked = true`, `openReplaceImageModal()` / `openReplaceBatchImageModal()` do not reset `#replace-purge-old-chk.checked = false`, and `confirmDeletePair()` / `submitReplaceImage()` use `?.checked !== false`. Both must default to **unchecked (`false`)** so operators explicitly opt in before deleting vault files.
   - In `core/static/core/css/r_dialogs.css`, `#modal-replace-image .replace-candidates-grid` needs `grid-auto-rows: max-content; align-items: start;`, `.candidate-tile` needs `flex-shrink: 0;`, and `.rvc-img` needs a fixed height (`height: 110px; width: 100%; overflow: hidden; flex-shrink: 0;`) with `img { width: 100%; height: 100%; object-fit: cover; display: block; }` so large batches never collapse into horizontal lines.
3. **Queue Export CSV Date Param (`tab_queue.js`)**:
   - `exportQueueCSV()` in `tab_queue.js` calls `/api/pairs/export/csv/?scope=${encodeURIComponent(scope)}`. Update it to also include `date=${encodeURIComponent(window.currentShiftDate || scope)}` when a shift date is active (backend route `api/pairs/export/csv/` is now wired in `core/urls.py` and `core/views/system.py`).
4. **Order & Kit Flagging Buttons (`tab_itms.js` / `modals.html` & `tab_stock.html` / `tab_stock.js`)**:
   - `governance.js` already provides `openFlagModal(targetType, targetId, label)` for `"PAIR"`, `"ORDER"`, and `"KIT"`, and both `GET /api/itms/orders/<ident>/` (`data.order.id`, `data.is_kit`) and `GET /api/stock/inspect/` (`kit_profile.id`, `order_linkage.order_id`) return record IDs—but only `"PAIR"` in `tab_queue.html` has a button.
   - Add **"Flag a problem"** buttons (`data-cap="flag.raise"`) inside the ITMS Order Detail modal (`#modal-itms-order-detail` -> calls `openFlagModal(isKit ? "KIT" : "ORDER", order.id, order.registration_number)`) and the Stock Plate Inspector (`tab_stock.html` / `tab_stock.js` -> calls `openFlagModal("KIT", kit.id, plate)` or `"ORDER"` if order exists) so Quality Inspectors / Team Leaders can flag orders/kits even before photos arrive.
5. **Cleanup Stale Status Markers**:
   - Mark Sections 33–38 in this file as `[COMPLETED]` once verified in templates/JS (or leave exact verification notes) and bump cache-busting `?v=` versions in `core/templates/core/base.html` for every modified CSS/JS file.

### 39.2 Implemented Changes - [COMPLETED]
1. **Batches Tab — All Server Photos Gallery**:
   - `core/templates/core/tabs/tab_batches.html`: Added `.bt-mode-bar` segmented toggle (`Batches` vs `All Server Photos`) and `#batches-mode-server-view` with filter controls (`q`, `account_email`, `facility`, `status`, `orientation`, `date`, `include_pruned`), responsive grid (`#server-photos-grid`), and top/bottom pagination controls.
   - `core/static/core/js/tab_batches.js`: Added `switchBatchesMode()`, `fetchServerPhotos()`, `onServerPhotosFilterInput()`, `changeServerPhotosPage()`, `resetServerPhotosFilters()`, `openServerPhotoLightbox()`, and `stepServerPhotoLightbox()` wired to `GET /api/images/` with Prev/Next keyboard (`ArrowLeft`/`ArrowRight`) and button stepping.
   - `core/templates/core/modals.html`: Added `#modal-server-photo-lightbox` with Prev/Next stepping, full metadata (`detected_plate`, `order_guided_plate`, `orientation`, `ocr_confidence`, `status`, `batch_id`, `source_label`, `facility_code`, `account_email`, `file_name`, `ingested_at`, `submitted_at`, `id`), and an **Open Original** link.
   - `core/static/core/css/r_batches.css` & `core/static/core/css/r_dialogs.css`: Added redesign-aligned responsive grid, filter bar, and lightbox styles.
2. **Replace Image Grid CSS & Unchecked Delete/Purge Defaults**:
   - `core/templates/core/modals.html`: Removed default `checked` from `#delete-pair-purge-files` and `#replace-purge-old-chk`.
   - `core/static/core/js/tab_queue.js`: Set `.checked = false` explicitly in `openDeletePairModal()`, `openReplaceImageModal()`, and `openReplaceBatchImageModal()`, and updated `confirmDeletePair()` and `submitReplaceImage()` to use `Boolean(document.getElementById(...)?.checked)`.
   - `core/static/core/css/r_dialogs.css` & `core/static/core/css/modals.css`: Added `grid-auto-rows: max-content; align-items: start;` on `.replace-candidates-grid`, `flex-shrink: 0;` on `.candidate-tile`, and `height: 110px; width: 100%; overflow: hidden; flex-shrink: 0;` on `.rvc-img` with `object-fit: cover; display: block;` on `.rvc-img img`.
3. **Queue CSV Export Date**:
   - `core/static/core/js/tab_queue.js`: Updated `exportQueueCSV()` to pass `date=${encodeURIComponent(dateVal)}` alongside `scope` when calling `/api/pairs/export/csv/`.
4. **Order & Kit Flagging Buttons**:
   - `core/templates/core/modals.html` & `core/static/core/js/tab_itms.js`: Added `#btn-modal-itms-flag` (`data-cap="flag.raise"`) inside `#modal-itms-order-details` wired via `updateItmsModalFlagButton()` to `openFlagModal(isKit ? "KIT" : "ORDER", targetId, label)`.
   - `core/templates/core/tabs/tab_stock.html` & `core/static/core/js/tab_stock.js`: Added `#btn-ins-flag` (`data-cap="flag.raise"`) in `#ins-hero` of `#stock-inspector-card`, wired in `inspectPlate()` to call `openFlagModal("ORDER", order.order_id, plate)` when `order.order_id` exists or `openFlagModal("KIT", kit.id, plate)` when `kit.id` exists.
5. **Cache Busting**:
   - `core/templates/core/base.html`: Bumped `r_batches.css?v=r3`, `r_dialogs.css?v=r5`, `tab_itms.js?v=r4`, `tab_batches.js?v=r7`, `tab_queue.js?v=r5`, and `tab_stock.js?v=r7`.

---

## 40. Feature: Review Tab Mobile Responsiveness & Consistent Header/Action Cleanup - [COMPLETED]

### 40.1 Requirements
1. **Restore Legacy Filter Tab Naming (`core/templates/core/tabs/tab_queue.html`)**:
   - Update `.rv-filters` pill labels to match the legacy naming (`ALL`, `REVIEW`, `APPROVED`, `ISSUES`, `DONE`) for `data-filter` values `ALL`, `PENDING`, `APPROVED`, `ISSUES`, `SUBMITTED`.
2. **Side-by-Side Search & Batch Selector on Mobile (`core/static/core/css/r_review.css`)**:
   - Inside `@media (max-width: 900px)`, place `.rv-search` and `.rv-scope` alongside each other in `.rv-toolbar` (instead of `flex: 1 1 100%`) so more kit rows in `#queue-cards-container` fit above the fold.
   - Maintain a clean desktop layout in `.rv-toolbar`.
3. **Header `Link` / `Unlink` Underlined Buttons & Remove "No order linked" Alert Box (`core/templates/core/tabs/tab_queue.html`, `core/static/core/js/tab_queue.js`, `core/static/core/css/r_review.css`)**:
   - In `_applySelectedPairDetail(p)` (`tab_queue.js`) and `.rv-order-line` (`tab_queue.html`), change `#btn-quick-link-order` label from `"Change order"` / `"Link order"` to **`Link`** (alongside **`Unlink`** `#btn-quick-unlink-order`), styled as underlined `.rv-link` buttons with comfortable tap spacing on both mobile and desktop.
   - Remove the redundant `#qdetail-conflict-banner` (`"No order linked"` dialog/alert box) when no order is linked — rely on `#qdetail-order-no` (`No order linked`) and `#qdetail-status` directly in the pair header `.rv-pair-head` (with consistent presentation on desktop as well).
4. **Single-Row Icon Action Bar Without Duplicate Link Button (`core/templates/core/tabs/tab_queue.html`, `core/static/core/css/r_review.css`)**:
   - Remove the `Link order` button from `#mobile-decision-grid` (`.rv-actions`) since order linking/unlinking is handled directly in the header `.rv-order-line` on both mobile and desktop.
   - Under `@media (max-width: 900px)`, lay out all remaining action buttons in `.rv-actions` (`Approve`, `Swap`, `Edit plate`, `Submit`, `Flag`, `Delete`) as icons on a single compact horizontal row (hiding `.rv-act-label` visually while keeping `sr-only` / `aria-label` / `title` for accessibility). Keep desktop `.rv-actions` consistent cleanly without the redundant `Link order` button.

### 40.2 Implemented Changes - [COMPLETED]
1. **Filter Tab Labels (`core/templates/core/tabs/tab_queue.html`)**:
   - Updated `.rv-filters` tabs to `ALL`, `REVIEW`, `APPROVED`, `ISSUES`, `DONE` while preserving `data-filter` (`ALL`, `PENDING`, `APPROVED`, `ISSUES`, `SUBMITTED`), count spans (`#qcount-all`, `#qcount-review`, `#qcount-approved`, `#qcount-issues`, `#qcount-done`), and `setWorkQueueFilter(...)` handlers.
2. **Mobile Toolbar Side-by-Side Search & Batch Selector (`core/static/core/css/r_review.css`)**:
   - Kept `.rv-filters` on a single horizontal non-wrapping row (`flex-wrap: nowrap; overflow-x: auto;`) with `min-height: 40px` pills, and placed `.rv-search` (`flex: 1 1 0; min-width: 0`) alongside `.rv-scope` (`flex: 0 1 46%; max-width: 48%; min-width: 0`) on one row under `@media (max-width: 900px)`.
3. **Header `Link` / `Unlink` & Removed `"No order linked"` Alert (`core/templates/core/tabs/tab_queue.html`, `core/static/core/js/tab_queue.js`, `core/static/core/css/r_review.css`)**:
   - Updated `#btn-quick-link-order` to consistently display `Link` (paired with `Unlink` `#btn-quick-unlink-order`), styled as underlined `.rv-link` buttons with `text-underline-offset: 3px` and mobile tap target height.
   - Updated `_applySelectedPairDetail(p)` so `#qdetail-conflict-banner` stays hidden whenever `!p.order` (only showing for actual `hasOrder && p.verification_status === "CONFLICT"` plate mismatches), letting `.rv-pair-head` (`#qdetail-order-no` + `#qdetail-status`) cleanly communicate unlinked status.
4. **Single-Row Icon Action Bar (`core/templates/core/tabs/tab_queue.html`, `core/static/core/css/r_review.css`)**:
   - Removed the duplicate `Link order` button from `#mobile-decision-grid` and added explicit `aria-label` attributes to the remaining six action buttons.
   - Under `@media (max-width: 900px)`, laid out all `.rv-actions` buttons as a single horizontal non-wrapping row (`flex-wrap: nowrap; flex: 1 1 0; min-height: 44px;`) with `.rv-act-label` visually hidden across roles.
5. **Cache Busting (`core/templates/core/base.html`)**:
   - Bumped `r_review.css?v=r3` and `tab_queue.js?v=r6`.

---

## 41. Feature: Today Tab Cleanup, Mobile Capture Layout/Scroll Lock & Chrome PWA Installability - [COMPLETED]

### 41.1 Backend Readiness
- `core/views_mobile.py`, `core/urls.py`, `governance/enforcement.py`, `governance/device_gate.py`, `governance/install_middleware.py`, and `core/middleware/api_auth_middleware.py` now serve:
  - `GET /site.webmanifest` (HTTP `200`, `start_url: "/?source=pwa"`, `scope: "/"`, `display: "standalone"`)
  - `GET /mobile/site.webmanifest` (HTTP `200`, `start_url: "/mobile/?source=pwa"`, `scope: "/"`, `display: "standalone"`)
  - `GET /sw.js` (HTTP `200`, `Service-Worker-Allowed: /`, network-pass-through service worker preserving live auth/CSRF/uploads)

### 41.2 Frontend Requirements
1. **Today Tab (`core/templates/core/tabs/tab_dashboard.html`, `core/static/core/css/close.css`)**:
   - Remove the `Submit approved` button that pins to the bottom in the mobile phone view (`#pane-dashboard .c-page-head .c-btn.primary` removed from the `@media (max-width: 900px)` and `(min-width: 601px) and (max-width: 900px)` sticky bottom bar rules in `close.css`, and hidden under `@media (max-width: 900px)` on `#pane-dashboard` while keeping desktop consistent and Step 5 Submit intact).
   - Remove `<a data-cap="reports.export" href="/api/export/report/" class="t-link">...Export day report (CSV)</a>` from `#pane-dashboard .t-foot` in `tab_dashboard.html`.
2. **Mobile Capture Naming & Header Cleanup (`core/templates/core/mobile_companion.html`, `core/static/core/css/mobile_companion.css`)**:
   - Rename `#btn-mode-conveyor` from `"Bikes come to me"` to **`Conveyor`** and `#btn-mode-uturn` from `"I walk to the bikes"` to **`Off-Conveyor`** (matching `v1.3.5-legacy`).
   - Hide `.mc-day` (date `#mc-day` and connection indicator `#signal-pill` / `#signal-text`) in `.mc-header` without deleting the IDs so existing JS updates remain safe.
   - Change `#btn-switch-supervisor` label from `"Computer"` to **`App`** (`title="Open the app"`).
3. **Mobile `/mobile/` Fixed Header + Footer Scroll Lock (`core/static/core/css/mobile_companion.css`)**:
   - Lock the viewport frame (`html:has(body.mc-body), body.mc-body` `height: 100dvh; overflow: hidden; overscroll-behavior: none;` and `.mc-app` `position: fixed; inset: 0; height: 100dvh; max-height: 100dvh; display: flex; flex-direction: column; overflow: hidden;`).
   - Keep `.mc-header`, `.outbox-tray`, and `.mc-tabs` non-scrolling (`flex: none`) so **only** `.mc-scroll` (`flex: 1 1 0; min-height: 0; overflow-y: auto; -webkit-overflow-scrolling: touch; overscroll-behavior-y: contain;`) scrolls between the fixed header and bottom icon footer.
4. **Chrome / PWA Installation & Standalone Polish (`core/templates/core/mobile_companion.html`, `core/templates/core/base.html`, `core/static/core/logos/site.webmanifest`, `core/static/core/js/mobile_companion.js`, `core/static/core/js/app.js`, `core/static/core/css/mobile_companion.css`, `core/static/core/css/close.css`)**:
   - Point `mobile_companion.html` `<link rel="manifest">` to `/mobile/site.webmanifest` and `base.html` `<link rel="manifest">` to `/site.webmanifest`.
   - Update `core/static/core/logos/site.webmanifest` with `id`, `start_url: "/?source=pwa"`, `scope: "/"`, and icon `purpose: "any"`.
   - Add `<meta name="mobile-web-app-capable" content="yes">`, `viewport-fit=cover`, `theme-color`, and Apple PWA meta tags across `base.html` and `mobile_companion.html`.
   - Register `/sw.js` cleanly in `mobile_companion.js` and `app.js` (when `'serviceWorker' in navigator` and `window.isSecureContext`), and ensure standalone mode (`@media all and (display-mode: standalone)`) respects safe-area insets cleanly without double-scroll or bottom-nav clipping.
5. **Cache Busting**:
   - Bump `?v=` query strings in `core/templates/core/base.html` and `core/templates/core/mobile_companion.html` for all modified CSS/JS files.

### 41.3 Implemented Changes - [COMPLETED]
1. **Today Tab Cleanup (`core/templates/core/tabs/tab_dashboard.html`, `core/static/core/css/close.css`)**:
   - Removed `#pane-dashboard .c-page-head .c-btn.primary` from mobile fixed-bottom bar rules (`@media (max-width: 900px)` and `(min-width: 601px) and (max-width: 900px)`), added `#pane-dashboard .c-page-head .c-btn.primary { display: none; }` and `#pane-dashboard.c-page { padding-bottom: 24px; }` under `@media (max-width: 900px)` (desktop header & Step 5 Submit intact).
   - Removed the `Export day report (CSV)` link from `#pane-dashboard .t-foot`.
2. **Mobile Capture Naming & Header Cleanup (`core/templates/core/mobile_companion.html`, `core/static/core/css/mobile_companion.css`)**:
   - Renamed `#btn-mode-conveyor` to `Conveyor` and `#btn-mode-uturn` to `Off-Conveyor`.
   - Updated `#btn-switch-supervisor` label to `App` (`title="Open the app"`).
   - Hid `.mc-day` (`display: none;`) while preserving `#mc-day`, `#signal-pill`, and `#signal-text` DOM IDs and centering `.mc-head-text` beside `.mc-logo`.
3. **Mobile Scroll Lock (`core/static/core/css/mobile_companion.css`)**:
   - Locked `html:has(body.mc-body), body.mc-body` (`height: 100dvh; overflow: hidden; overscroll-behavior: none;`) and `.mc-app` (`position: fixed; inset: 0; height: 100dvh; max-height: 100dvh; overflow: hidden;`), keeping `.mc-header`, `.outbox-tray`, and `.mc-tabs` fixed (`flex: none`) and restricting scrolling strictly to `.mc-scroll` (`flex: 1 1 0; min-height: 0; overflow-y: auto; overflow-x: hidden; -webkit-overflow-scrolling: touch; overscroll-behavior-y: contain;`).
4. **Chrome PWA & Standalone Safe-Area (`core/templates/core/base.html`, `core/templates/core/mobile_companion.html`, `core/static/core/logos/site.webmanifest`, `core/static/core/js/app.js`, `core/static/core/js/mobile_companion.js`, `core/static/core/css/close.css`, `core/static/core/css/mobile_companion.css`)**:
   - Linked `/site.webmanifest` in `base.html` and `/mobile/site.webmanifest` in `mobile_companion.html`, added `viewport-fit=cover`, `mobile-web-app-capable`, `apple-mobile-web-app-capable`, and `apple-mobile-web-app-status-bar-style` meta tags.
   - Updated `site.webmanifest` with `"id": "/"`, `"start_url": "/?source=pwa"`, `"scope": "/"`, `"display": "standalone"`, and `"purpose": "any"` icons.
   - Registered `/sw.js` (`scope: "/"`) in `app.js` and `mobile_companion.js` under `navigator.serviceWorker` and `window.isSecureContext`, and added `@media all and (display-mode: standalone)` safe-area rules in `close.css` and `mobile_companion.css`.
5. **Cache Busting**:
   - Bumped `close.css?v=r5` and `app.js?v=r7` in `base.html`, and `close.css?v=r5`, `mobile_companion.css?v=r3`, and `mobile_companion.js?v=r3` in `mobile_companion.html`.

---

## 42. Feature: Dynamic ITMS Orders Connection & Compact Order Details Modal Footer - [COMPLETED]

### 42.1 Requirements
1. **Dynamic ITMS Orders Connection State (`core/templates/core/tabs/tab_itms.html`, `core/static/core/js/tab_itms.js`, `core/static/core/css/r_orders.css`, `core/templates/core/tabs/tab_settings.html`)**:
   - When the ITMS account **is connected** (`st.authenticated === true`), hide `#itms-conn-strip` (`data-itms-connected="1"` on `#pane-itms`) so Orders / Archive / Kits get full viewport space on both desktop and mobile; use **Settings** (and the Day bar `#header-itms-badge`) for disconnecting, changing accounts, and bond management.
   - When the ITMS account **is not connected** (`!st.authenticated`), explicitly show the inline credentials form (`#itms-view-connect`) so the operator can add ITMS credentials right away without redundant stacked banners.
2. **Compact One-Word Side-by-Side Footer on Order Details Modal (`core/templates/core/modals.html`, `core/static/core/css/r_dialogs.css`)**:
   - Remove the redundant `Close` button from `#modal-itms-order-details .c-sheet-foot` (the header keeps close `×` / mobile back arrow).
   - Use concise **one-word** labels (`ITMS`, `Flag`, `Review`, `Install`) on the remaining footer buttons with descriptive `title` / `aria-label`.
   - Render `#modal-itms-order-details .c-sheet-foot .c-sheet-actions` side-by-side on a single row across both mobile (`@media (max-width: 600px)`) and desktop instead of stacking on separate lines.
3. **Cache Busting**:
   - Bump `?v=` versions in `core/templates/core/base.html` for modified CSS/JS files (`tab_itms.js`, `r_orders.css`, `r_dialogs.css`).

### 42.2 Implemented Changes - [COMPLETED]
1. **Dynamic ITMS Orders Connection State (`tab_itms.html`, `tab_itms.js`, `r_orders.css`, `tab_settings.html`, `r_settings.css`)**:
   - Updated `fetchItmsStatus()` in `tab_itms.js` to set `pane.dataset.itmsConnected = st.authenticated ? "1" : "0"` on `#pane-itms`, auto-switch from `"CONNECT"` to `"ORDERS"` when `st.authenticated` becomes `true`, and auto-open `"CONNECT"` on initial load or when transitioning from connected to disconnected/expired.
   - Added `#pane-itms[data-itms-connected="1"] #itms-conn-strip` and `#pane-itms[data-subview="CONNECT"] #itms-conn-strip` `display: none` rules in `r_orders.css` while preserving `#itms-select-bond`, `#itms-session-badge`, `#itms-account-email`, etc. in the DOM.
   - Added `#itms-signin-status` inside `#itms-view-connect` (`tab_itms.html`, `r_orders.css`, `tab_itms.js`) to surface disconnected/expired status (and prefill expired email if empty) directly inside the inline sign-in view.
   - Enhanced `.set-itms` in `tab_settings.html` and `r_settings.css` with the `"Manage, change account, or disconnect"` subtitle and `#btn-settings-itms-disconnect` (`disconnectItms()`), synced in `fetchItmsStatus()`.
2. **Compact Order Details Modal Footer (`modals.html`, `r_dialogs.css`)**:
   - Added mobile `.c-sheet-back` (`chevron-left`) to `#modal-itms-order-details .c-sheet-head`, removed the redundant footer `Close` button, and renamed footer actions to one-word labels (`ITMS`, `Flag`, `Review`, `Install`) with full `aria-label` and `title` attributes.
   - Styled `#modal-itms-order-details .c-sheet-foot` and `.c-sheet-actions` in `r_dialogs.css` to keep visible buttons side-by-side on a single row (`flex-direction: row; flex-wrap: nowrap;`) on both desktop and mobile (`@media (max-width: 600px)`).
3. **Cache Busting**:
   - Bumped `r_orders.css?v=r4`, `r_settings.css?v=r3`, `r_dialogs.css?v=r6`, and `tab_itms.js?v=r6` in `core/templates/core/base.html`.

---

## 43. Feature: Concise Reports Tab & Mobile Responsiveness Cleanup - [COMPLETED]

### 43.1 Requirements
1. **Reduce Verbosity Across Reports (`core/templates/core/tabs/tab_reports.html`, `core/static/core/js/tab_reports.js`, `core/static/core/css/r_reports.css`)**:
   - Replace long explanatory sentences and multi-line guidance prose with crisp **numbers and short labels** stating what each count accounts for:
     - Summary cards (`.rp-cats`): short titles (`Installed`, `Pending`, `Unallocated`, `Skipped`) and concise sub-labels (e.g., `42% of orders`, `58% of orders`, compact breakdown numbers, `Safe room: X · Photos: Y`) instead of long sentences.
     - Unallocated & Skipped panels (`#rp-unallocated-panel`, `#rp-unalloc-reasons`, `#rp-skipped-panel`): keep the **quick action buttons as-is** (`Copy plates`, `MVR docket`, `CSV`, `By reason`, `Copy plates`, `CSV`), remove long explanatory paragraphs inside `#rp-unalloc-reasons` (`.muted` + `.rp-reason-do` paragraphs), and keep kit lists (`#report-unallocated-tbody`, `#rp-nos-list`, `#rp-mvr-list`, `#report-skipped-tbody`) focused on **plate + minimal details** (source/reason/warehouse/date) without verbose columns or helper sentences.
     - Shorten verbose empty/loading messages (`Loading…`, `None`, `0 matches`) while preserving all DOM IDs used by scripts and tests (`report-cat1-count`, `report-cat2-count`, `report-cat3-count`, `report-skipped-count`, `report-nos-list`, `report-mvr-list`, etc.).
2. **Remove `"Reconcile the day"` Button on Mobile (`core/static/core/css/close.css`, `core/static/core/css/r_reports.css`)**:
   - Remove `#pane-reports .c-page-head .c-btn.primary` from the mobile fixed-bottom bar rules in `close.css` (`@media (max-width: 900px)` and `(min-width: 601px) and (max-width: 900px)`).
   - Hide `#pane-reports .c-page-head .c-btn.primary` under `@media (max-width: 900px)` (desktop view retains `"Reconcile the day"` cleanly; mobile removes `#pane-reports` bottom spacer padding as well).
3. **Cache Busting & Verification**:
   - Bump `?v=` versions in `core/templates/core/base.html` for modified CSS/JS files (`close.css`, `r_reports.css`, `tab_reports.js`).

### 43.2 Implemented Changes - [COMPLETED]
1. **Concise Reports Copy & Minimal Kit Details (`core/templates/core/tabs/tab_reports.html`, `core/static/core/js/tab_reports.js`, `core/static/core/css/r_reports.css`)**:
   - Shortened `.rp-cats` cards to `Installed`, `Pending`, `Unallocated`, and `Skipped` with concise accounting sub-labels (`X% of orders`, `X line · Y inst · Z pend` / `Not on order`, `N in safe room only`, `Safe room: X · Photos: Y`).
   - Kept all quick action buttons (`Copy plates`, `MVR docket`, `CSV`, `By reason`, `Copy plates`, `CSV`) intact, removed the multi-line `.muted` and `.rp-reason-do` explanation paragraphs inside `#rp-unalloc-reasons` (`Not on ITMS stock` / `Skipped by MVR`, keeping compact `.rp-reason-tag` pills), and tightened `#report-unallocated-tbody` (`Plate`, `Source`, `Bond`, `Date`) and `#report-skipped-tbody` (`Plate`, `Order`, `Reason`, `Bond / VIN`) to minimal details without verbose guidance columns.
   - Shortened secondary loading, empty, totals, and month labels (`Loading…`, `None`, `0 matches`, `0 unallocated`, `0 skipped`, `Nothing pending`) while preserving all existing element IDs and event handlers.
2. **Removed `"Reconcile the day"` Button on Mobile (`core/static/core/css/close.css`, `core/static/core/css/r_reports.css`)**:
   - Removed `#pane-reports .c-page-head .c-btn.primary` from the mobile and tablet fixed-bottom bar rules in `close.css`, hid `#pane-reports .c-page-head .c-btn.primary { display: none; }` under `@media (max-width: 900px)`, and set `#pane-reports.c-page { padding-bottom: 24px; }` on mobile while keeping desktop `"Reconcile the day"` intact.
3. **Cache Busting (`core/templates/core/base.html`, `core/templates/core/mobile_companion.html`)**:
   - Bumped `close.css?v=r6`, `r_reports.css?v=r6`, and `tab_reports.js?v=r7`.

---

## 44. Feature: Stock Tab Consolidated Add/Scan, Confirmation, Kit Search & Direct Export - [COMPLETED]

### 44.1 Requirements
1. **Remove `... More` Wrapper & Show `Export` Upfront (`core/templates/core/tabs/tab_stock.html`, `core/static/core/css/r_stock.css`, `core/static/core/css/app_layout.css`)**:
   - Remove `#btn-stock-filter-funnel` (`More`) and the `#stock-filter-drawer` mobile-hide wrapper so the `Export` dropdown trigger (`#btn-export-stock-menu`, `#stock-export-dropdown`) sits **upfront directly next to Refresh** (`#btn-refresh-stock-tab`) in `.stock-head-actions` on both desktop and mobile.
   - Keep `E` keyboard shortcut and all export menu items functional; clean up any stale `#stock-filter-drawer` rules if unused.
2. **Eliminate Horizontal Scroll on Stock Mode Selectors & Move `+ Add plates` Below (`core/templates/core/tabs/tab_stock.html`, `core/static/core/css/r_stock.css`)**:
   - Fit all 4 `.stock-tabs` mode buttons (`Dispatch`, `Deliveries`, `Count`, `Ledger`) cleanly in a single non-scrolling row on desktop and mobile (`overflow-x: visible`, equal/balanced columns or compact responsive sizing on `<= 900px` / `<= 600px` so nothing scrolls horizontally).
   - Move `#btn-toggle-add-plates` (`+ Add plates`) out of `.stock-tabs-row` and place it clearly **below** the `.stock-tabs` selector strip with both icon and label visible so operators can spot and tap it immediately on desktop and mobile.
3. **Consolidate Scan Controls & Rename `"Paste list"` (`core/templates/core/tabs/tab_stock.html`, `core/static/core/css/r_stock.css`, `core/static/core/js/tab_stock.js`)**:
   - Inside `#stock-paste-modal`, consolidate the top scanner bar based on the active action: place the **`Scan with phone`** (`openMobileConnectModal()`) trigger right alongside `#stock-universal-scan` (`Scan a plate`) instead of leaving it buried in `.stock-add-actions` at the bottom.
   - Rename the `"Or type or paste a list"` label (`<label for="stock-paste-area">`) to **`Paste list`**.
   - Keep `.stock-add-actions` focused on submit/confirm/clear controls appropriate for the active Stock mode.
4. **Confirmation Before Committing Added Plates (`core/static/core/js/tab_stock.js`)**:
   - In `processStockPaste()`, prompt the user with an explicit confirmation (`window.confirm(...)`) before executing `submitDispatch(plates)`, `submitAudit(plates)`, or `commitMovement()`.
   - Include the exact parsed plate count, plate category (`PSV white` / `PMO yellow`), and target action/movement type in the confirmation message; abort cleanly if the user cancels.
5. **Live Kit Search Bar Across Stock Views (`core/templates/core/tabs/tab_stock.html`, `core/static/core/css/r_stock.css`, `core/static/core/js/tab_stock.js`)**:
   - Add `#stock-list-search` (with clear button `#btn-stock-search-clear`) visibly above the active Stock table when viewing `Dispatch`, `Deliveries and transfers`, or `Count` (hidden on `Ledger`, which has `#stock-ledger-search`).
   - Cache `cachedMovementsList` and `cachedAuditsList` in `fetchStockDetails()` alongside `cachedDispatchesList`, and filter displayed rows in real time by `#stock-list-search` (composing with `currentDispatchFilter` pills `All` / `On stock` / `Not on stock` / `Unallocated` on `Dispatch`) across plate number, kit code, GPS tracker, partner/reference, operator, or status so users can verify whether a given kit was scanned during the day.
6. **Cache Busting & Verification**:
   - Bump `?v=` query parameters in `core/templates/core/base.html` for modified assets (`r_stock.css`, `tab_stock.js`).
   - Update this section's status to `[COMPLETED]` with `44.2 Implemented Changes`.

### 44.2 Implemented Changes - [COMPLETED]
1. **Direct Upfront `Export` (`core/templates/core/tabs/tab_stock.html`, `core/static/core/css/r_stock.css`, `core/static/core/css/app_layout.css`, `core/static/core/js/tab_stock.js`)**:
   - Removed `#btn-stock-filter-funnel` (`More`) and `#stock-filter-drawer`, placing `#btn-export-stock-menu` and `#stock-export-dropdown` directly alongside `#btn-refresh-stock-tab` in `.stock-head-actions` across both desktop and mobile while preserving `E` hotkey, menu items, and `aria-expanded` state.
   - Removed stale `#stock-filter-drawer` rules from `r_stock.css` and `app_layout.css`.
2. **Non-Scrolling Mode Selectors & `+ Add plates` Below (`core/templates/core/tabs/tab_stock.html`, `core/static/core/css/r_stock.css`)**:
   - Removed `.stock-tabs-row` and converted `.stock-tabs` on `<= 900px` / `<= 600px` into a 4-column single-row grid (`grid-template-columns: repeat(4, minmax(0, 1fr))`, `overflow-x: visible`) using `.short-label` (`Deliveries`) so all 4 mode tabs fit without horizontal scrolling.
   - Moved `#btn-toggle-add-plates` (`+ Add plates`) into `.stock-add-bar` directly below `.stock-tabs` (`data-stock-tabs="dispatch movements audit"`, `data-cap="stock.scan stock.edit"`), keeping both icon and label visible on mobile and desktop.
3. **Consolidated Scan Controls & `"Paste list"` Label (`core/templates/core/tabs/tab_stock.html`, `core/static/core/css/r_stock.css`)**:
   - Consolidated `#stock-universal-scan` and `#btn-stock-scan-phone` (`openMobileConnectModal()`) side-by-side inside `.stock-scan-bar` at the top of `#stock-paste-modal`, renamed the textarea label to `Paste list`, and kept `.stock-add-actions` focused on submit/check/clear controls.
4. **Confirmation Before Committing Added Plates (`core/static/core/js/tab_stock.js`)**:
   - Updated `processStockPaste()` to prompt via `window.confirm(...)` with the target action label, parsed plate count, and plate category (`PSV white` / `PMO yellow`), aborting cleanly without mutating state if canceled.
5. **Live Kit Search Bar Across Active Stock Views (`core/templates/core/tabs/tab_stock.html`, `core/static/core/css/r_stock.css`, `core/static/core/js/tab_stock.js`)**:
   - Added `.stock-list-toolbar` with `#stock-list-search`, `#btn-stock-search-clear`, and `#stock-list-search-count` above the Stock tables (`data-stock-tabs="dispatch movements audit"`, hidden on `Ledger`).
   - Cached `cachedMovementsList` and `cachedAuditsList` in `fetchStockDetails()` alongside `cachedDispatchesList` and added `stockMatchesQuery()`, `onStockListSearchInput()`, `clearStockListSearch()`, `applyMovementsFilter()`, and `applyAuditsFilter()` (composing with `currentDispatchFilter` on Dispatch) across plate, kit code, GPS tracker, partner/reference, operator, and status.
6. **Cache Busting (`core/templates/core/base.html`)**:
   - Bumped `r_stock.css?v=r6` and `tab_stock.js?v=r8`.

---

## 45. Feature: Required Names & All Fields on Access Requests + Global Backoffice Switch Indicators - [COMPLETED]

### 45.1 Requirements
1. **Require Names & All Fields on Access Request Templates (`governance/templates/governance/device_access.html`, `governance/templates/governance/request_access.html`, `core/templates/core/access_request.html`)**:
   - **`device_access.html` (`/device/`)**: Remove `<span class="a-opt">(optional)</span>` from `First name` and `Last name`; mark both `First name *` and `Last name *` with `required` attributes (`#first_name`, `#last_name`), remove `novalidate` or validate `first_name`, `last_name`, and `email` cleanly before submit so empty names cannot pass.
   - **`request_access.html` (`/access/request/`)**: Remove `<span class="a-opt">(optional)</span>` from `Phone` (`#phone`) and `Note` (`#message`), mark them `Phone *` and `Note *` with `required` attributes, and set `#full_name` placeholder/label to make first and last name clearly expected (`Full name (first & last) *`).
   - **`core/templates/core/access_request.html`**: Remove `<span class="a-opt">(optional)</span>` from `Reason` (`#req_reason`), mark `Reason *` as `required`.
2. **Align Admin-Only Setting Controls & Backoffice Dry-Run Lock UI (`core/templates/core/tabs/tab_settings.html`, `core/templates/core/partials/_day_bar.html`, `core/static/core/js/pipeline.js`, `core/static/core/js/tab_settings.js`, `core/static/core/js/app.js`)**:
   - In `tab_settings.html`: Add `data-cap="platform.admin"` to the `<label>` wrappers for `#settings-strict-bond-toggle` (`bond.strict_bond_scoping`) and `#settings-submit-step3-toggle` (`submission.submit_step3`) so non-admin operators do not see clickable admin-only checkboxes that return 403.
   - Sync `_day_bar.html` (`#header-dryrun-badge`, `.day-bar-mode-switch`) and `tab_settings.html` (`#settings-dryrun-badge`, `#settings-dryrun-toggle`) with `data.dry_run_locked`: when Backoffice has switched `Dry run (simulate submissions)` ON, show `(Locked)` / disabled tooltip cleanly so the global Backoffice state is immediately clear.
3. **Cache Busting & Verification**:
   - Bump `?v=` versions in `core/templates/core/base.html` for any modified CSS/JS files.
   - Mark Section 45 as `[COMPLETED]` with `45.2 Implemented Changes`.

### 45.2 Implemented Changes
1. **Required Names & Fields on Access Requests**:
   - `governance/templates/governance/device_access.html`: Removed `novalidate` and `(optional)` labels; marked `First name *` (`#first_name`), `Last name *` (`#last_name`), and `Email *` (`#email`) as `required`, added `#first-name-hint` and `#last-name-hint`, and updated the inline submit/blur/input validation script to check trimmed names and email format cleanly.
   - `governance/templates/governance/request_access.html`: Updated `#full_name` label to `Full name (first & last) *` with `placeholder="First and last name"`, removed `(optional)` from `Phone` and `Note`, and marked `#phone` (`Phone *`) and `#message` (`Note *`) as `required`.
   - `core/templates/core/access_request.html`: Removed `(optional)` from `Reason` and marked `#req_reason` (`Reason *`) as `required`.
2. **Admin-Only Settings Gating & Backoffice Dry-Run Lock UI**:
   - `core/templates/core/tabs/tab_settings.html`: Added `data-cap="platform.admin"` to the `<label>` wrappers for `#settings-strict-bond-toggle` and `#settings-submit-step3-toggle`; synced `#settings-dryrun-badge` (`Locked ON by Backoffice Controls`), `#settings-dryrun-toggle` (`disabled` + tooltip), and `#settings-dryrun-locked-note` with `dry_run_locked`.
   - `core/templates/core/partials/_day_bar.html`: Synced `#header-dryrun-badge` (`Dry Run (Locked)`) and `.day-bar-mode-switch` (`disabled` + tooltip) with `dry_run_locked`.
   - `core/static/core/js/tab_settings.js`, `core/static/core/js/pipeline.js`, `core/static/core/js/tab_dashboard.js`, `core/static/core/js/app.js`: Added `loadSettings()`, updated `updateDryRunBadges(isDry, isLocked)` and `toggleDryRun()` to propagate `dry_run_locked` across the day bar, settings tab, submission modal (`updateSubModalModeDisplay` / `onSubModalDryRunToggled` / `fetchLatestSubmissionSettings`), and order install dry-run checkbox, and synced `loadSettings()` on startup and visibility restore.
   - `core/static/core/css/r_daybar.css` & `core/static/core/css/r_settings.css`: Added `.is-locked` / `:disabled` visual states using existing theme tokens.
3. **Cache Busting (`core/templates/core/base.html`)**:
   - Bumped `r_settings.css?v=r4`, `r_daybar.css?v=r3`, `tab_dashboard.js?v=r2`, `tab_settings.js?v=r2`, `pipeline.js?v=r6`, and `app.js?v=r8`.

---

## 46. Feature: Backoffice Kill Switches & Policy Clear Layout & Complete Control Alignment - [COMPLETED]

### 46.1 Requirements
1. **Structured Layout (`Name | Description | Status | Action & Confirmation`) in `backoffice/templates/backoffice/controls.html` & `backoffice/static/backoffice/backoffice.css`**:
   - Redesign the **Kill switches**, **Features**, and **Identity & onboarding policy** cards on `/backoffice/controls/` so every control row clearly presents four distinct columns/regions:
     1. **Name**: Human-readable control label (`{{ s.label }}`, `{{ f.label }}`, `{{ p.label }}`) with subtle code key (`<code>{{ s.key }}</code>` / `<code>{{ f.key }}</code>` / `<code>{{ p.key }}</code>`) and scope metadata underneath.
     2. **Description**: Clear plain-language description (`{{ s.help }}`, `{{ f.help }}`, `{{ p.help }}`) plus usage telemetry (`checks_7d` / `last_checked_at` / stale warning) for Features.
     3. **Status**: High-contrast status pill (`ON` / `OFF`, `.danger` when active in warning state, active per-bond overrides badges, or `{{ p.formatted_value }}` such as `@itms-ug.com`, `14 days`, `72 hours`, `5 attempts`, `24 hours`).
     4. **Action & Confirmation**: Clean trigger (`Turn OFF` / `Turn ON`, `Change`, `Edit`) that opens a structured confirmation drawer showing the target change, typed parameter inputs (`type="number"`, `min`, `max`, unit suffix for numeric policies; comma-separated domain input with placeholder for domains; bond + state selector for Features), audit `Reason` (`backoffice/_confirm.html`), optional maintenance title/message when turning Maintenance ON, and `Confirm` submit button.
2. **Complete Switch & Policy Coverage**:
   - Render all 9 Kill switches passed from `backoffice/views.py:controls()` (including the newly exposed `resilience.circuit_breakers` and `governance.enforce`).
   - Update the **Identity & onboarding policy** section to render readable titles (`{{ p.label }}`), units (`{{ p.unit }}`), and bounded numeric/domain inputs rather than raw internal keys as form labels.
   - Update **Stored policy values** table to show `{{ f.label }}` alongside `<code>{{ f.key }}</code>`, global vs bond scope, stored value, updated by, and timestamp.
3. **Responsive Mobile Behavior (`backoffice/static/backoffice/backoffice.css`)**:
   - Keep desktop layout tabular (`Name`, `Description`, `Status`, `Action`) and stack columns cleanly with crisp spacing and full-width touch targets under `@media (max-width: 860px)` (no horizontal clipping or cramped confirmation forms).
   - Bump `backoffice.css?v=` in `backoffice/templates/backoffice/base.html` and mark Section 46 `[COMPLETED]` with `46.2 Implemented Changes`.

### 46.2 Implemented Changes
1. **Controls Template Redesign (`backoffice/templates/backoffice/controls.html`)**:
   - Restructured **Kill switches**, **Features**, and **Identity & onboarding policy** into 4-column `.bo-controls-table` grids (`Name`, `Description`, `Status`, `Action & Confirmation`) with semantic ARIA table roles (`role="table"`, `role="row"`, `role="columnheader"`, `role="cell"`) and mobile `data-label` attributes.
   - **Kill switches**: Renders all switches (`switches`, including `resilience.circuit_breakers` and `governance.enforce`) with `{{ s.label }}` + `<code>{{ s.key }}</code>`, `{{ s.help }}`, `ON`/`OFF` status pill (`.danger` when `s.danger`), and `<details class="bo-confirm">` drawer featuring a clear confirmation banner, optional `maintenance_title` / `maintenance_message` fields when enabling maintenance mode, `backoffice/_confirm.html` (`reason_required=1`), and `Confirm` button.
   - **Features**: Renders `{{ f.label }}` + `<code>{{ f.key }}</code>` + `Per bond`/`Global` tag, `{{ f.help }}` + 7-day check telemetry and 90-day `unused 90 days` pill, global `ON`/`OFF` + per-bond override pills, and `<details class="bo-confirm">` drawer with `bond` selector (when `f.per_bond`), `value` selector (On/Off/Remove bond override), `backoffice/_confirm.html` (`reason_required=1`), and `Confirm` button.
   - **Identity & onboarding policy**: Renders `{{ p.label }}` + `<code>{{ p.key }}</code>`, `{{ p.help }}`, `{{ p.formatted_value }}` status pill, and `<details class="bo-confirm">` drawer with comma-separated domain input + placeholder for `identity.company_domains` or bounded `type="number"` (`min`/`max`/`step="1"`) + unit suffix (`{{ p.unit }}`) for numeric settings, `backoffice/_confirm.html`, and `Save` button. All existing form field names (`action`, `key`, `value`, `bond`, `reason`, `confirm_password`, `maintenance_title`, `maintenance_message`) are preserved.
   - **Stored policy values**: Updated table to display readable `{{ f.label }}` alongside `<code>{{ f.key }}</code>`, `Scope` pill (`{{ f.bond_code|default:"Global" }}`), `<code>{{ f.value }}</code>`, `Changed by`, and `When`.
2. **Styling & Mobile Responsiveness (`backoffice/static/backoffice/backoffice.css`)**:
   - Added `.bo-controls-table`, `.bo-ctrl-head`, `.bo-ctrl-row`, `.bo-ctrl-cell`, `.bo-ctrl-name`, `.bo-ctrl-meta`, `.bo-ctrl-desc`, `.bo-ctrl-telemetry`, `.bo-ctrl-status`, `.bo-ctrl-val-pill`, `.bo-ctrl-action`, `.bo-ctrl-drawer`, `.bo-ctrl-banner`, `.bo-input-unit`, `.bo-unit`, and `.bo-ctrl-submit` rules using existing theme tokens (`--c-surface`, `--c-surface-tint`, `--c-ground`, `--c-line`, `--c-line-soft`, `--c-muted`, `--c-bad`, etc.).
   - Added `@media (max-width: 860px)` responsive card stacking with `data-label` headings and full-width touch targets (`min-height: 42px`) with zero horizontal overflow.
3. **Cache Busting (`backoffice/templates/backoffice/base.html`)**:
   - Bumped `backoffice.css?v=r10` to `backoffice.css?v=r11`.

---

## 47. Feature: Dynamic Queue Render Chunk Size from Backoffice Settings - [COMPLETED]

### 47.1 Requirements
1. **Consume Server-Configured `render_chunk_size` in Queue Tab (`core/static/core/js/tab_queue.js`)**:
   - Change `const _QUEUE_RENDER_CHUNK = 80;` to `let _queueRenderChunk = 80;` and update `showMoreQueueCards()` + `loadQueuePairs()` to use `_queueRenderChunk` (when `/api/pairs/` returns `data.render_chunk_size`, clamp between `20` and `500` and apply it before `renderQueueCards()`).
2. **Cache Busting & Verification**:
   - Bump `tab_queue.js?v=` in `core/templates/core/base.html`.
   - Mark Section 47 `[COMPLETED]` with `47.2 Implemented Changes` and verify `node --check core/static/core/js/tab_queue.js`.

### 47.2 Implemented Changes
1. **Dynamic Render Chunk Size (`core/static/core/js/tab_queue.js`)**:
   - Replaced `const _QUEUE_RENDER_CHUNK = 80;` with `let _queueRenderChunk = 80;` and updated all chunk references (`_queueRenderLimit` initialization, `showMoreQueueCards()`, `onQueueSearchInput()`, `clearQueueSearch()`, `setWorkQueueFilter()`, and `renderQueueCards()`).
   - Updated `fetchPairs()` (the `/api/pairs/` loader in `tab_queue.js`) to read `data.render_chunk_size`, validate it as a positive finite number, clamp it to `[20, 500]` via `Math.max(20, Math.min(500, Math.round(serverChunk)))`, assign `_queueRenderChunk`, and reset `_queueRenderLimit = _queueRenderChunk` before calling `renderQueueCards()`.
2. **Cache Busting (`core/templates/core/base.html`)**:
   - Bumped `tab_queue.js?v=r6` to `tab_queue.js?v=r7`.

---

## 48. Feature: Backoffice Services 4-Column Control Layout, Readable Labels & Equal-Width Reason/Password Fields - [COMPLETED]

### 48.1 Requirements
1. **Equal-Width Reason & Password Fields Across All Confirmations (`backoffice/templates/backoffice/_confirm.html`, `backoffice/static/backoffice/backoffice.css`)**:
   - Wrap `.bo-confirm-reason` and `.bo-confirm-password` inside `.bo-confirm-fields` so wherever Reason and Password inputs appear (inside `.bo-ctrl-drawer` on `controls.html` and `services.html` AND in inline forms like Connections, Run now on this server, machine action bars, and Send to every laptop on `services.html`), both input fields share **exact equal width / length** (`width: 100%; min-width: 0;`) on desktop and stack cleanly under `@media (max-width: 860px)`.
2. **Structured 4-Column `Name | Description | Status | Action & Confirmation` Layout on `/backoffice/services/` (`backoffice/templates/backoffice/services.html`, `backoffice/static/backoffice/backoffice.css`)**:
   - Refactor **ITMS sync (`sync_settings`)** and **Other central settings (`other_settings`)** in `services.html` into `.bo-controls-table` 4-column rows matching `controls.html`:
     - **Name**: `{{ s.label }}` + `<code>{{ s.key }}</code>` + `Synced centrally` (`ok`) or `Default` (`muted`) pill.
     - **Description**: `{{ s.help }}` (+ interval summary like `Every N min` for interval keys and min/max bounds where applicable).
     - **Status**: `<span class="pill ok/muted">ON/OFF</span>` for bools, or `<span class="bo-ctrl-val-pill">{{ s.formatted_value }}</span>` for scalar/select/model settings.
     - **Action & Confirmation**: `<details class="bo-confirm"><summary class="bo-btn small">Edit</summary>` expanding a `.bo-ctrl-drawer` containing the typed value field (checkbox, select, bounded numeric input with `.bo-input-unit` + `.bo-unit`, or text input), `backoffice/_confirm.html` (equal-width Reason & Password inputs), and `Save` button.
   - Refactor **Connections (`#connections-card`)** to use the 4-column `.bo-controls-table` structure (`Name` / `Description` / `Status` / `Action & Confirmation`) cleanly with mobile card stacking under `@media (max-width: 860px)`.
   - Ensure **Commands sent to laptops** (`c.command_label` + `<code>{{ c.command }}</code>`) and **Runs on this server** (`r.action_label` + `<code>{{ r.action }}</code>`) display readable human labels alongside codes, and add responsive mobile stacking cleanly where appropriate.
3. **Cache Busting & Verification**:
   - Bump `backoffice.css?v=r12` in `backoffice/templates/backoffice/base.html`.
   - Mark Section 48 as `[COMPLETED]` with `48.2 Implemented Changes`.

### 48.2 Implemented Changes
1. **Equal-Width Confirmation Inputs (`backoffice/templates/backoffice/_confirm.html`, `backoffice/static/backoffice/backoffice.css`)**:
   - Wrapped `.bo-confirm-reason` and `.bo-confirm-password` in `.bo-confirm-fields`.
   - Added `.bo-confirm-fields` 2-column CSS grid (`repeat(2, minmax(0, 1fr))`) with `min-width: 0; width: 100%;` on inputs and `:only-child` full-span fallback when the 15-minute step-up window is fresh.
   - Stacked `.bo-confirm-fields` at full `width: 100%` inside `.bo-ctrl-drawer` and under `@media (max-width: 860px)` / `@media (max-width: 600px)`, updating `.bo-sup-fix` and `#sup-start` rules so Reason and Password inputs always match in width/length.
2. **Services 4-Column Control Layout & Readable Labels (`backoffice/templates/backoffice/services.html`, `backoffice/templates/backoffice/_service_setting_row.html`, `backoffice/static/backoffice/backoffice.css`)**:
   - Converted **ITMS sync (`sync_settings`)** and **Other central settings (`other_settings`)** into 4-column `.bo-controls-table` rows (`Name` | `Description` | `Status` | `Action & Confirmation`) using shared `_service_setting_row.html` with readable `s.label`, `<code>{{ s.key }}</code>`, `Synced centrally`/`Default` pills, `s.help` + interval/range metadata, formatted status pills (`ON`/`OFF` or `.bo-ctrl-val-pill`), and `<details class="bo-confirm">` `.bo-ctrl-drawer` edit forms preserving all `POST` fields (`kind="setting"`, `key`, `value`, `reason`, `confirm_password`).
   - Converted **Connections (`#connections-card`)** to the 4-column `.bo-controls-table` layout with readable state/failure pills and `<details class="bo-confirm">` drawer preserving `kind="breaker"`, `name`, `action`, `minutes`, `reason`, and `confirm_password`.
   - Updated **Commands sent to laptops** and **Runs on this server** to show `c.command_label` / `r.action_label` alongside `<code>{{ c.command }}</code>` / `<code>{{ r.action }}</code>`, and added `.bo-table-stack` (`data-label`) + `.bo-svc-action-form` mobile card stacking under `@media (max-width: 860px)`.
3. **Cache Busting (`backoffice/templates/backoffice/base.html`)**:
   - Bumped `backoffice.css?v=r11` to `backoffice.css?v=r12`.

---

## 49. Feature: OS-Accurate Backoffice Technical Health & Resource Metrics - [COMPLETED]

### 49.1 Requirements
1. **OS-Accurate Health Meters (`backoffice/templates/backoffice/technical.html`)**:
   - **Disk (`#meter-disk`)**: Show `{{ server_health.disk.mount }}` in the subline (`{{ server_health.disk.free_gb }} GB free on {{ server_health.disk.mount }} ({{ server_health.disk.percent_used }}% used)`) so admins know which drive/mount holds `BASE_DIR` on Windows (`F:`) or Linux (`/`).
   - **Memory (`#meter-memory`)**: Remove the hardcoded `"Memory figures come from Linux servers only."` fallback string; render `{{ server_health.memory_sub }}` dynamically (Windows hosts now populate `total_mb`, `available_mb`, and `percent_used` via `GlobalMemoryStatusEx`).
   - **Processor (`#meter-load`)**: Render `{{ server_health.load_display|default:"Unavailable" }}` (load averages on Linux, live CPU % on Windows) and `{{ server_health.load_sub }}` (shows core count cleanly), and render a `.bar` indicator when `server_health.cpu_percent is not None` (`.high` when `>= 85`).
2. **OS-Appropriate Units, Controls & System Metadata (`technical.html`)**:
   - **`#health-units`**: Prefer `u.state_label|default:u.state|capfirst` inside the status `.pill` so Windows processes (`python.exe (PID ...)` -> `Running`), `ITMSVerificationService` (`Not installed` / `Stopped` / `Running`), active DB (`SQLite 3 Database` / `PostgreSQL Database` -> `Running` / `Error`), and Linux systemd units all display accurate status labels.
   - **Service controls empty state**: Update `{% empty %}` to explain clearly: `No server service controls apply on {{ server_health.os_name|default:"this host" }}.` (Linux hosts continue rendering all `HOST_ACTIONS`).
   - **System card (`dl.bo-kv`)**: Add `<dt>Operating system</dt><dd class="tnum">{{ server_health.os_name }} · Python {{ server_health.python_version }} · {{ server_health.cpu_cores }} cores</dd>` cleanly inside System metadata.
3. **Live Refresh Script (`refreshHealth()` in `technical.html`)**:
   - Update `unitPill(u)` to use `u.state_label` when present with safe fallback.
   - Update `refreshHealth()` for `#meter-disk` (`d.disk.mount`), `#meter-memory` (`d.memory_sub` cleanly when available or unavailable), and `#meter-load` (`d.load_display`, `d.load_sub`, `d.cpu_percent`).
4. **Verification**:
   - Verify no inline JS syntax errors and mark Section 49 `[COMPLETED]` with `49.2 Implemented Changes`.

### 49.2 Implemented Changes
1. **OS-Accurate Health Meters (`backoffice/templates/backoffice/technical.html`)**:
   - Updated `#meter-disk` subline to `{{ server_health.disk.free_gb }} GB free on {{ server_health.disk.mount|default:"/" }} ({{ server_health.disk.percent_used }}% used)`.
   - Replaced hardcoded `"Memory figures come from Linux servers only."` in `#meter-memory` with `{{ server_health.memory_sub }}` across both populated and unavailable states.
   - Updated `#meter-load` to render `{{ server_health.load_display|default:"Unavailable" }}`, conditional `.bar` (with `.high` when `>= 85`) when `server_health.cpu_percent is not None`, and `{{ server_health.load_sub }}`.
2. **Units, Controls & System Metadata (`backoffice/templates/backoffice/technical.html`)**:
   - Updated `#health-units` status `.pill` to prefer `u.state_label` with safe fallback (`Running` / `Unavailable` / capitalized `u.state`).
   - Updated Service controls `{% empty %}` message to `No server service controls apply on {{ server_health.os_name|default:"this host" }}.`.
   - Added `<dt>Operating system</dt><dd class="tnum">{{ server_health.os_name }} · Python {{ server_health.python_version }} · {{ server_health.cpu_cores }} cores</dd>` inside the System `<dl class="bo-kv">`.
3. **Live Refresh Script (`backoffice/templates/backoffice/technical.html`)**:
   - Updated `unitPill(u)` to prefer `u.state_label` with safe fallback.
   - Updated `refreshHealth()` to consume `d.disk.mount`, `d.memory_sub` (both populated and unavailable branches), `d.load_display`, `d.load_sub`, and `d.cpu_percent` (dynamically creating/removing/updating `.bar` on `#meter-load`).

---

## 50. Feature: Discoverable Backoffice Support Hub ("View as User") & Vision Pipeline Controls - [COMPLETED]

### 50.1 Requirements
1. **Sidebar & Mobile Navigation (`backoffice/templates/backoffice/base.html`)**:
   - Add a dedicated **Support** navigation link directly under **People** (right after `People` and before `Access requests`):
     `<a href="{% url 'backoffice:support_hub' %}" class="{% if a == 'support' %}active{% endif %}">{% icon "eye" %}<span>Support</span>{% if nav_unread_photos %}<span class="bo-count" title="Unread or failed photos">{{ nav_unread_photos }}</span>{% endif %}</a>`
   - Include `'support'` in the mobile bottom `.bo-tabs` `People` active check (`a == 'people' or a == 'support' or a == 'access' or a == 'roles'`).
2. **New Support Hub Template (`backoffice/templates/backoffice/support.html`)**:
   - Extends `backoffice/base.html`.
   - Page heading (`bo-head`): `Support & view as user` + subtitle explaining zero-password troubleshooting (view an operator's screen, run vision OCR on unread photos, sync ITMS, or retry failed installs).
   - **Unread photos & fleet vision card**: Displays `fleet_unread_count` (`NEW` / `PROCESSING` / `FAILED`) and `fleet_needs_review_count` (`NEEDS_REVIEW`) pills, plus `<details class="bo-confirm"><summary class="bo-btn {% if fleet_unread_count %}primary{% endif %} small">{% icon "match" %}Run vision pipeline</summary>` form (`POST` `action="run_vision"`, checkbox `name="include_needs_review"`, `{% include "backoffice/_confirm.html" %}`, submit button).
   - **Filter bar**: `q` (search), `bond` select, checkbox `issues=1` (`Needs attention only`), `Filter` button.
   - **Operators table (`.bo-table.bo-table-stack`)**:
     - Columns: `Person` | `Roles & bonds` | `Photos & installs` | `Support actions`.
     - Shows `r.unread_photos` unread/failed photos, `r.stuck_pairs` stuck installs, ITMS status pill (`ITMS ok` / `ITMS expired` / `No ITMS`), and right-aligned actions:
       1. `<a class="bo-btn small" href="{% url 'backoffice:person_detail' r.user.pk %}#support">Diagnostics</a>`
       2. `<details class="bo-confirm"><summary class="bo-btn small primary">{% icon "eye" %}Open their screen</summary>` posting directly to `{% url 'backoffice:support_start' r.user.pk %}` with `mode` select (`read_only` Look only vs `assist` Assist and fix), `bond_code` select when `r.bonds|length > 1` (or hidden when 1 bond), `{% with reason_required=1 %}{% include "backoffice/_confirm.html" %}{% endwith %}`, and `Start support session` submit button!
3. **Quick Links on People List (`backoffice/templates/backoffice/people_list.html`)**:
   - Add an `Actions` column to the People table linking directly to `<a class="bo-btn small" href="{% url 'backoffice:person_detail' r.user.pk %}#support">{% icon "eye" %}Support</a>` for active non-superusers so Support / View as user is visible from People too.
4. **Vision Pipeline Trigger in Person Support (`backoffice/templates/backoffice/person_detail.html`)**:
   - Add a **"Run vision pipeline on photos"** (`<input type="hidden" name="action" value="support_run_vision">`) card inside `.bo-sup-fixes` (`Fix it from here`), with `batch_id` select (`""` = all unread/failed photos for this operator/bond, plus `t.recent_batches`), checkbox `name="include_needs_review"` (`Also retry 'Needs review' photos`), `{% with reason_required=1 %}{% include "backoffice/_confirm.html" %}{% endwith %}`, and `<button class="bo-btn">Run vision pipeline</button>`.
5. **Vision Pipeline Trigger & Operator Support Links on Photos (`backoffice/templates/backoffice/photos.html`)**:
   - Inside the filter bar/toolbar, show `{{ unprocessed_count }} unread/failed` and `{{ needs_review_count }} need review` summary plus `<details class="bo-confirm"><summary class="bo-btn small {% if unprocessed_count %}primary{% endif %}">{% icon "match" %}Run vision on filtered photos</summary>` posting `action="run_vision"` with hidden filter values (`q`, `account_email`, `facility`, `status`, `orientation`, `date`), checkbox `include_needs_review`, `{% include "backoffice/_confirm.html" %}`, and submit.
   - Inside each `.bo-photo-meta` card:
     - Link `img.batch.operator` directly to `<a href="{% url 'backoffice:person_detail' img.batch.operator.pk %}#support">{{ img.batch.operator.username }} (Support)</a>`.
     - If `img.status in ('NEW','PROCESSING','FAILED','NEEDS_REVIEW')` and `not img.is_file_pruned`, provide a compact per-photo `<details class="bo-confirm"><summary class="bo-btn small">Run vision</summary>` form (`POST` `action="run_vision"`, `image_id={{ img.id }}`, `_confirm.html`, submit).
6. **Styling & Cache Busting (`backoffice/static/backoffice/backoffice.css`, `backoffice/templates/backoffice/base.html`)**:
   - Add clean `.bo-support-actions`, `.bo-photo-actions`, and responsive mobile `.bo-table-stack` styles using existing design tokens, and bump `backoffice.css?v=r12` to `backoffice.css?v=r13` in `base.html`.
   - Mark Section 50 `[COMPLETED]` with `50.2 Implemented Changes` and verify template checks.

### 50.2 Implemented Changes
1. **Navigation & Cache Busting (`backoffice/templates/backoffice/base.html`)**:
   - Added **Support** nav link (`{% url 'backoffice:support_hub' %}` with `{% icon "eye" %}` and `nav_unread_photos` `.bo-count` badge) directly below **People** and before **Access requests**.
   - Highlighted mobile `.bo-tabs` **People** tab when `a == 'support'`.
   - Bumped `backoffice.css?v=r12` to `backoffice.css?v=r13`.
2. **Support Hub (`backoffice/templates/backoffice/support.html`)**:
   - Created `support.html` extending `backoffice/base.html` with `.bo-head`, Fleet unread photos & vision card (`fleet_unread_count`, `fleet_needs_review_count`, `<details class="bo-confirm">` form with `action="run_vision"`, `include_needs_review`, `_confirm.html`), Filter bar (`q`, `bond`, `issues=1`), `.bo-table.bo-table-stack` operator directory with role/bond pills, unread photo & stuck install counters, ITMS status pill, `Diagnostics` link (`person_detail` `#support`), `<details class="bo-confirm">` `Open their screen` form posting to `{% url 'backoffice:support_start' r.user.pk %}` (`mode`, `bond_code` select/hidden, `_confirm.html` with `reason_required=1`), and pagination.
3. **People List (`backoffice/templates/backoffice/people_list.html`)**:
   - Loaded `close_ui` and added `Actions` column linking active non-superusers to `{% url 'backoffice:person_detail' r.user.pk %}#support` (`Support`).
4. **Person Diagnostics (`backoffice/templates/backoffice/person_detail.html`)**:
   - Added the 5th card in `.bo-sup-fixes`: **Run vision pipeline on photos** (`action="support_run_vision"`, `batch_id` select, `include_needs_review` checkbox, `_confirm.html` with `reason_required=1`, submit button).
5. **Photos Browser (`backoffice/templates/backoffice/photos.html`)**:
   - Added `.bo-photo-vision-bar` sibling to the `<form method="get">` filter form displaying `unprocessed_count` unread/failed and `needs_review_count` need review pills plus `<details class="bo-confirm">` `Run vision on filtered photos` form (`action="run_vision"` preserving `q`, `account_email`, `facility`, `status`, `orientation`, `date` + `include_needs_review` + `_confirm.html`).
   - Linked `img.batch.operator` to `person_detail#support` and added compact per-photo `<details class="bo-confirm">` `Run vision` form when `!img.is_file_pruned` and status is `NEW`, `PROCESSING`, `FAILED`, or `NEEDS_REVIEW`.
6. **Styling (`backoffice/static/backoffice/backoffice.css`)**:
   - Added `details.bo-confirm > summary.bo-btn`, `.bo-support-vision-bar`, `.bo-photo-vision-bar`, `.bo-support-actions`, `.bo-support-drawer`, and `.bo-photo-actions` rules plus `@media (max-width: 860px)` responsive stacking using existing Backoffice design tokens.

---

## 51. Polish: Person `#support` Complete Indicator Alignment & Admin Explanation Card - [COMPLETED]

### 51.1 Requirements
1. **Support Tab Red Indicator & Counts Strip (`backoffice/templates/backoffice/person_detail.html`)**:
   - Include `c.unread_photos` in the `#support` tab indicator condition (`{% if c.failed or c.outbox or c.conflict or c.unread_photos or support_triage.itms.tone == 'danger' %}`) so unread/failed photos reliably light up the red attention dot alongside failed/outbox/conflict pairs and ITMS errors.
   - Add `<li class="{% if t.counts.unread_photos %}bad{% endif %}"><span class="n">{{ t.counts.unread_photos|default:0 }}</span><span class="l">Unread photos</span></li>` inside `.bo-sup-counts` (and update JS `render(t)` to render `cnt(c.unread_photos, "Unread photos", 1)` dynamically).
2. **Actionable Problem Pair Guidance (`person_detail.html`)**:
   - For `p.status == 'CONFLICT'` in `Installs with a problem`, render `<a class="bo-btn small" href="#sup-fix-orders">{% icon "orders" %}Sync / match</a>` (or anchor to `#sup-fix-section`) when no retry button applies, so admins immediately see how to resolve `Order Conflict` items without wondering why a red row had no action. Give `.bo-sup-fixes` or its forms clear anchor IDs (`#sup-fix-orders`, `#sup-fix-rematch`).
3. **`Open their screen` Info Card for Superusers (`person_detail.html`)**:
   - Add an `{% else %}` branch to `{% if not person.is_superuser %}` rendering:
     ```html
     <div class="bo-card">
         <h2>{% icon "eye" %}Open their screen</h2>
         <p class="bo-muted">Support sessions apply to non-administrator operator accounts so you can view or assist their screen without asking for passwords. Visit <a href="{% url 'backoffice:support_hub' %}">Support</a> in the sidebar to inspect operators.</p>
     </div>
     ```
     so visiting `/backoffice/people/1/#support` (an administrator profile) never appears missing a section or leaves the admin wondering why "Open their screen" disappeared.
4. **Verification**:
   - Verify template syntax + JS handler check + mark Section 51 `[COMPLETED]` with `51.2 Implemented Changes`.

### 51.2 Implemented Changes
1. **Support Tab Indicator & Counts Strip (`backoffice/templates/backoffice/person_detail.html`, `backoffice/static/backoffice/backoffice.css`, `backoffice/templates/backoffice/base.html`)**:
   - Added `c.unread_photos` to the `#support` tab `.bo-dot-bad` condition (`{% if c.failed or c.outbox or c.conflict or c.unread_photos or support_triage.itms.tone == 'danger' %}`).
   - Added `<li class="{% if t.counts.unread_photos %}bad{% endif %}"><span class="n">{{ t.counts.unread_photos|default:0 }}</span><span class="l">Unread photos</span></li>` inside `.bo-sup-counts` and updated JS `render(t)` to output `cnt(c.unread_photos, "Unread photos", 1)` dynamically.
   - Updated `.bo-sup-counts` desktop grid in `backoffice.css` from 5 to 6 columns (`repeat(6, minmax(0, 1fr))`) and bumped `backoffice.css?v=r13` to `backoffice.css?v=r14` in `backoffice/templates/backoffice/base.html`.
2. **Actionable Conflict Guidance & Anchor Navigation (`backoffice/templates/backoffice/person_detail.html`)**:
   - Added `id="sup-fix-orders"` on the `support_sync_orders` form and `id="sup-fix-rematch"` on the `support_rerun_matching` form under `.bo-sup-fixes`.
   - Rendered `<a class="bo-btn small" href="#sup-fix-orders">{% icon "orders" %}Sync / match</a>` for `p.status == 'CONFLICT'` in both the Django template and JS `render(t)` (`<span class="ico ico-orders" aria-hidden="true"></span>Sync / match`).
   - Updated `show(name)` in the tab controller script so in-panel anchor hashes such as `#sup-fix-orders` resolve their enclosing `.bo-tabpanel` (`#support`) instead of hiding all panels, and scroll smoothly to the target form.
3. **Administrator Info Card (`backoffice/templates/backoffice/person_detail.html`)**:
   - Added the `{% else %}` branch on `{% if not person.is_superuser %}` rendering the `Open their screen` info card explaining that support sessions apply to non-administrator operator accounts and linking to `{% url 'backoffice:support_hub' %}`.

---

## 52. Feature: Sharp Top-to-Bottom Photos, Consolidated Filters & Bond/Account Photo Scoping - [COMPLETED]

### 52.1 Requirements
1. **Backoffice Photos Template (`backoffice/templates/backoffice/photos.html`)**:
   - **Consolidate Filters**: Replace the separate `ITMS account` (`account_email`), `Bond` (`facility`), and `Side` (`orientation`) controls with a clean 4-field toolbar:
     1. `Search` (`q`)
     2. Unified `Bond / ITMS account` `<select name="scope">` (`All` + `scope_options` from `views.photos`)
     3. `Status` (`status`)
     4. `Day` (`date`)
     Update hidden filter inputs inside the `run_vision` drawer forms to preserve `scope`, `q`, `status`, and `date` (and keep `account_email`/`facility` fallback hidden if present without `scope`).
   - **Crisp Top-to-Bottom Image Display & Fast Loading**:
     - Keep `img.thumb_url` (which now resolves `preview_file` -> `vault_file` -> `thumbnail_file` served via `/media/` + Nginx `X-Accel-Redirect`), add `decoding="async"`, and keep `loading="lazy"`.
   - **Important Photo Details Only**:
     - Simplify `.bo-photo-meta` to 3 concise lines:
       - Line 1: Plate (`detected_plate` / `order_guided_plate` / `"No plate read"`) + compact Side badge (`Front`/`Rear`) + Status pill (`img.get_status_display`).
       - Line 2: Bond (`img.batch.facility_code`) + ITMS account (`img.batch.account_email`) + compact operator Support link (`@username`).
       - Line 3: Short timestamp (`img.ingested_at|date:"j M, H:i"`) + conditional `Run vision` action when needed. Put `batch_id` in a `title="..."` tooltip instead of printing long batch IDs on every card.
2. **Backoffice Photo Grid Styling (`backoffice/static/backoffice/backoffice.css` & `base.html`)**:
   - Update `.bo-photo img, .bo-photo-none` from `aspect-ratio: 4 / 3; object-fit: cover;` to `aspect-ratio: 1 / 1; object-fit: contain; object-position: center; background: var(--c-sunken, #16181d);` so tall vertical front/rear photos fit completely from top to bottom with the upper number plate 100% visible and uncropped.
   - Bump `backoffice.css?v=r14` to `backoffice.css?v=r15` in `backoffice/templates/backoffice/base.html`.
3. **Operator App — Bond & Account Photos under Batches (`core/templates/core/tabs/tab_batches.html`, `core/static/core/js/tab_batches.js`, `core/static/core/css/r_batches.css`, `core/templates/core/base.html`)**:
   - Rename the **"All Server Photos"** sub-tab button/labels/empty states cleanly to **"Photos"** (`#btn-batches-mode-server`: `{% icon "image" %} Photos`; summary `"Loading photos..."`; empty state `"No photos found"`; `aria-label="Bond and account photos"`; JS `counts` `"photo"` instead of `"server photo"`).
   - Consolidate `#sp-filter-drawer` filters: remove redundant `Account`, `Facility`, and `Side` controls (keeping `Search`, `Status`, `Date`, `Include pruned`) since `/api/images/` is strictly scoped to the user's bond and ITMS account!
   - In `tab_batches.js` `fetchServerPhotos()`:
     - Use crisp `const thumbSrc = img.preview_url || img.url || img.thumb_url || "";` instead of blurry `img.thumb_url` first, with `loading="lazy" decoding="async"`.
     - Simplify card `.bt-sp-cap` / `.bt-sp-meta` to show only essential details: Plate + Status, Side badge, Bond/time, omitting noisy full batch hash IDs/file paths on the card face (`title` tooltip only).
     - Safely handle optional removed filter inputs (`sp-filter-account`, `sp-filter-facility`, `sp-filter-orientation`) in `fetchServerPhotos()` and `resetServerPhotosFilters()` cleanly.
   - In `core/static/core/css/r_batches.css`:
     - Update `#pane-batches .bt-sp-thumb` from `aspect-ratio: 4 / 3` to `aspect-ratio: 1 / 1` and `#pane-batches .bt-sp-thumb img` from `object-fit: cover` to `object-fit: contain; object-position: center;` so full front/rear photos fit top-to-bottom without clipping upper front license plates.
   - Bump `r_batches.css?v=r3` -> `r_batches.css?v=r4` and `tab_batches.js?v=r7` -> `tab_batches.js?v=r8` in `core/templates/core/base.html`.
4. **Verification**:
   - Verify `node --check core/static/core/js/tab_batches.js`, `check_handlers.py`, Django templates, and mark Section 52 `[COMPLETED]`.

---

## 53. Feature: Backoffice Reports Bond & ITMS Account Scoping & Breakdown - [COMPLETED]

### 53.1 Requirements
1. **ITMS Account & Bond Filter Preservation (`backoffice/templates/backoffice/reports.html`)**:
   - Preserve `&amp;account={{ selected_account|urlencode }}` across:
     - Top period links (`24 hours`, `7 days`, `30 days`).
     - Monthly summary filter `<form method="get">` (add a `<select id="bo-month-account" name="account">` dropdown with `<option value="ALL">All ITMS accounts</option>` and `{% for a in account_options %}`).
     - All CSV download links (`Download monthly CSV`, `Day by day`, `Orders`, `Photo pairs and submissions`, `Stock movements`).
   - Update `.bo-month-title` subtitle to show `{% if selected_bond == "ALL" %}All bonds{% else %}Bond {{ selected_bond }}{% endif %}{% if selected_account != "ALL" %} · {{ selected_account }}{% endif %}` cleanly.
   - Update top page subtitle and empty-state note to reflect selected bond / ITMS account when filtered.
2. **By Bond & ITMS Account Breakdown Card (`reports.html`)**:
   - Add a crisp **By Bond & ITMS account** table (`.bo-table.bo-table-stack`) inside `.bo-month` rendering `monthly.account_breakdown` (`bond_code`, `account_email`, `orders_total`, `orders_installed`, `pairs_total`, `pairs_submitted`, `pairs_issues`, `batches`, `photos`), with clickable links on Bond / ITMS account cells to filter directly (`?days={{ days }}&month={{ monthly.month|urlencode }}&bond={{ r.bond_code|urlencode }}` / `&account={{ r.account_email|urlencode }}`).
   - Update the top `monthly` visibility check to also include `monthly.account_breakdown`.
3. **Verification**:
   - Verify Django template compilation and mark Section 53 `[COMPLETED]` with `53.2 Implemented Changes`.

### 53.2 Implemented Changes
1. **ITMS Account & Bond Filter Preservation (`backoffice/templates/backoffice/reports.html`)**:
   - Preserved `&amp;account={{ selected_account|urlencode }}` across all top period links (`24 hours`, `7 days`, `30 days`) and all monthly CSV export links (`Download monthly CSV`, `Day by day`, `Orders`, `Photo pairs and submissions`, `Stock movements`).
   - Added the `<select id="bo-month-account" name="account">` (`All ITMS accounts` + `account_options`) dropdown inside the Monthly summary `<form method="get">`, plus a `Clear` link when `selected_bond != "ALL"` or `selected_account != "ALL"`.
   - Updated the top page subtitle, top table empty-state note, `.bo-month-title` subtitle, and monthly empty-state message to include `selected_bond` and `selected_account` when filtered.
2. **By Bond & ITMS Account Breakdown Card (`backoffice/templates/backoffice/reports.html`, `backoffice/static/backoffice/backoffice.css`, `backoffice/templates/backoffice/base.html`)**:
   - Updated the `monthly` visibility `{% if %}` condition to include `monthly.account_breakdown`.
   - Added the **By Bond & ITMS account** `.bo-card` above `Day by day` inside `.bo-month` with a `.bo-table.bo-table-stack.bo-month-acct-table` rendering `Bond`, `ITMS account`, `Orders`, `Installed`, `Pairs`, `Submitted`, `Issues`, `Batches`, and `Photos`, with mobile `data-label` attributes, `.bo-bad` issue highlighting, and clickable filter links on non-`-` Bond and non-`(unassigned)` ITMS account cells.
   - Added `.bo-num` and `.bo-month-acct-table` responsive alignment rules in `backoffice/static/backoffice/backoffice.css` and bumped `backoffice.css?v=r15` to `backoffice.css?v=r16` in `backoffice/templates/backoffice/base.html`.


### 52.2 Implemented Changes
1. **Backoffice Photos (`backoffice/templates/backoffice/photos.html`, `backoffice/static/backoffice/backoffice.css`, `backoffice/templates/backoffice/base.html`)**:
   - Consolidated the filter bar into 4 controls: `Search` (`#ph-q`), unified `Bond / ITMS account` (`#ph-scope`, `name="scope"` over `scope_options` matching `opt.value == f.scope`), `Status` (`#ph-st`), and `Day` (`#ph-date`), removing separate `ITMS account`, `Bond`, and `Side` selects while preserving `q`, `scope`, `status`, `date` (and conditional `account_email`/`facility` fallback) in both `run_vision` forms.
   - Simplified `.bo-photo-meta` to 3 concise rows (`.bo-photo-top` for plate + Side/Status, `.bo-photo-sub` for Bond · ITMS account + `@username` Support link, `.bo-photo-foot` for `j M, H:i` timestamp + conditional `Run vision` drawer) and moved `batch_id` into the `.bo-photo-meta` `title` tooltip.
   - Added `decoding="async"` alongside `loading="lazy"` on photo `<img>` tags, updated `.bo-photo img, .bo-photo-none` in `backoffice.css` to `aspect-ratio: 1 / 1; object-fit: contain; object-position: center; background: var(--c-sunken, #16181d);`, and bumped `backoffice.css?v=r14` to `backoffice.css?v=r15` in `backoffice/templates/backoffice/base.html`.
2. **Operator App — Bond & Account Photos (`core/templates/core/tabs/tab_batches.html`, `core/static/core/js/tab_batches.js`, `core/static/core/css/r_batches.css`, `core/templates/core/modals.html`, `core/templates/core/base.html`)**:
   - Renamed the `"All Server Photos"` sub-tab, summary, empty state, ARIA labels (`aria-label="Bond and account photos"`), lightbox fallback title (`Photo`), and JS counter labels (`photo`/`photos`) cleanly to `"Photos"`.
   - Consolidated `#sp-filter-drawer` to `Status`, `Date`, and `Include pruned` alongside `#sp-filter-q`, removing the redundant `Account`, `Facility`, and `Side` controls while guarding optional DOM lookups cleanly in `fetchServerPhotos()` and `resetServerPhotosFilters()`.
   - Updated `fetchServerPhotos()` in `tab_batches.js` to prefer `img.preview_url || img.url || img.thumb_url || ""` with `loading="lazy" decoding="async"`, render concise card metadata (plate + status, side badge, bond/time + optional OCR confidence) with raw batch/file details moved to the `title` tooltip, and updated `#pane-batches .bt-sp-thumb` / `#pane-batches .bt-sp-thumb img` in `r_batches.css` to `aspect-ratio: 1 / 1` and `object-fit: contain; object-position: center;`.
   - Bumped `r_batches.css?v=r3` to `r_batches.css?v=r4` and `tab_batches.js?v=r7` to `tab_batches.js?v=r8` in `core/templates/core/base.html`.

---

## 54. Security Suite: Device Eligibility & Requester Clarity, Sign-ins & Security Events Filters, and Audit Log Filters - [COMPLETED]

### 54.1 Requirements
1. **Backoffice Devices (`backoffice/templates/backoffice/devices.html`)**:
   - **Requested by column**: Render `{{ d.req_label }}` (`request_name` or linked user / authorized email fallback), `{{ d.req_email }}`, `{{ d.link_label }}` (linked method pill), `request_note`, and `requested_at|date:"Y-m-d H:i"` so "Requested by" is populated consistently.
   - **OS / browser / hardware column**:
     - If `not d.eligible`: render a crisp `<span class="pill danger">Device not eligible to use CLOSE Copilot</span>` badge with subtext `{{ d.ineligible_reason|default:"Missing OS, browser, or hardware details" }}`.
     - If `d.eligible`: render `d.os_name`, `d.os_version`, `d.device_model`, `d.browser` `d.browser_version`, and hardware `details` (`client` + `server.hints`).
   - **Actions**: When `not d.eligible`, disable/omit the quick `Approve` button (or show `"Ineligible — cannot approve"` alongside `Block`) so administrators don't approve ineligible headless/missing-telemetry clients.
2. **Backoffice Sign-ins & Security Events (`backoffice/templates/backoffice/signins.html`)**:
   - Add an **Event type** `<select name="event_type">` filter inside the top filter form (over `event_types` `[(val, label), ...]`, preserving `who` and `show`) and preserve `event_type` in pagination links.
   - Render clear human-readable sign-in reasons (`PASSWORD_OK` -> `Password sign-in`, `SESSION_RESUMED` -> `Auto session resume`, `SESSION_NEW_NETWORK` -> `Session new IP/device`, `QR_PAIRED` -> `QR pairing`, `INVITE_SIGNUP` -> `Invite sign-up`, `DEVICE_UNLOCK` -> `Device unlock`, etc.) alongside `LoginAttempt` rows.
   - Update `SecurityEvent` severity pill conditions to style `INELIGIBLE`, `REJECTED`, `SUSPENDED`, `BURNED`, `DENIED`, `FAILED`, `LOCKED`, `ANOMALY`, `BLOCKED` as `.danger`; `SENT`, `REQUESTED`, `QR_PAIRED`, `SUPPORT_STARTED` as `.warn`; and `OK`, `APPROVED`, `GRANTED`, `SUPPORT_ENDED` as `.ok`.
3. **Backoffice Audit Log (`backoffice/templates/backoffice/audit.html`)**:
   - Add **Target type** (`target_type` select over `target_types`) and **Bond** (`bond` input/filter) to the Audit Log filter bar alongside `Action` and `Person / ID / Reason`, and preserve `action`, `target_type`, `bond`, `who` cleanly in pagination links.
4. **Verification**:
   - Verify template syntax cleanly and mark Section 54 `[COMPLETED]` with `54.2 Implemented Changes`.

### 54.2 Implemented Changes
1. **Backoffice Devices (`backoffice/templates/backoffice/devices.html`)**:
   - **Requested by**: Updated the column to render `{{ d.req_label|default:"—" }}`, `{{ d.req_email }}`, compact `{{ d.link_label }}` `.pill.muted` badge, `d.request_note`, `d.requested_at|date:"Y-m-d H:i"`, and `via laptop install` when `d.install_id` is present.
   - **OS / browser / hardware**: Added `d.eligible` branching — ineligible devices render `<span class="pill danger">Device not eligible to use CLOSE Copilot</span>` and `{{ d.ineligible_reason|default:"Missing OS, browser, or hardware details" }}`; eligible devices render `d.os_name`, `d.os_version`, `d.device_model`, `d.browser`, `d.browser_version`, and the expandable `<details class="bo-confirm">` hardware/client-hints drawer (`c` and `server.hints`).
   - **Actions & Pagination**: Omitted the `Approve` form when `not d.eligible` and displayed `"Ineligible device — cannot approve"` alongside the `Block` form; URL-encoded `status` in `.bo-pager` links.
2. **Backoffice Sign-ins & Security Events (`backoffice/templates/backoffice/signins.html`)**:
   - Added `<div class="bo-field"><label for="si-event-type">Security event</label><select id="si-event-type" name="event_type">...</select></div>` iterating `event_types` (`val, label`), plus a `Clear` action when filters are active, and preserved `show`, `who`, and `event_type` with `urlencode` in `.bo-pager` links.
   - Mapped `LoginAttempt.reason` codes (`PASSWORD_OK`, `SESSION_RESUMED`, `SESSION_NEW_NETWORK`, `QR_PAIRED`, `INVITE_SIGNUP`, `DEVICE_UNLOCK`, `BAD_CREDENTIALS`, `LOCKED`, `CLEARED_BY_ADMIN`, `ADMIN_NOT_FROM_THIS_PC`, `DEVICE_NOT_APPROVED`, `SUSPENDED`, `BURNED`) to human-readable labels with raw code preserved in `title="{{ a.reason }}"`.
   - Expanded `SecurityEvent` severity `.pill` conditions to classify `INELIGIBLE`, `REJECTED`, `SUSPENDED`, `BURNED`, `DENIED`, `FAILED`, `LOCKED`, `REFUSED`, `ANOMALY`, and `BLOCKED` as `.danger`; `SENT`, `REQUESTED`, `QR_PAIRED`, and `SUPPORT_STARTED` as `.warn`; and remaining success/approval events as `.ok`, while displaying optional `e.bond_code` pills in the detail column.
3. **Backoffice Audit Log (`backoffice/templates/backoffice/audit.html`)**:
   - Added **Target type** (`<select id="au-target-type" name="target_type">` over `target_types`) and **Bond** (`<input id="au-bond" type="text" name="bond" ...>`) controls to the filter form, updated the `who` placeholder to `"Actor, target, ID or reason"`, added a `Clear` link when filters are active, displayed `e.target_type` / `e.target_id` metadata in the Target cell, and preserved `action`, `target_type`, `bond`, and `who` with `urlencode` in `.bo-pager` links.

---

## 55. Backoffice People, Profile, Roles & Django Groups, and Access Requests UI - [COMPLETED]

### 55.1 Requirements
1. **Backoffice People List (`backoffice/templates/backoffice/people_list.html`)**:
   - Add quick status/summary filter pills at the top using `people_counts` (`ALL`, `ACTIVE`, `SUSPENDED`, `BURNED`, `NEEDS_ROLE`) alongside the existing filter form (`q`, `status`, `bond`, `role`), and add a **Django group** filter (`<select name="group">` over `groups` matching `g == group_name`).
   - Show synced Django Groups (`r.groups` pills) and active bond (`r.active_facility`) in the table alongside Bond Roles (`r.roles`), plus quick links (`Profile` -> `person_detail`, `Support` -> `person_detail#support`, `Account` -> `person_detail#account`). Preserve all active query parameters (`q`, `status`, `bond`, `role`, `group`, `needs_role`) in `.bo-pager` links.
2. **Backoffice Person Detail — Profile & Django Groups (`backoffice/templates/backoffice/person_detail.html`)**:
   - Add a **Profile** tab (`data-tab="profile"`, `id="profile"`) alongside `Access`, `Support`, `Sign-ins and devices`, `Account`, and `History`:
     - Display identity/profile details: `person.username`, `person.get_full_name`, `person.email`, `person.date_joined`, `person.last_login`, `person.is_active`, `person_profile.active_facility`, `origin_request.phone`, and link to `origin_request` (`access_detail`) if available.
     - Include an **Edit profile** form (`method="post"`, `action=""` or current tab hash): hidden `action="update_profile"`, inputs for `first_name` (`person.first_name`), `last_name` (`person.last_name`), `email` (`person.email`), `active_facility` (`<select name="active_facility">` over `bonds`, preselecting `person_profile.active_facility`), `{% include "backoffice/_confirm.html" %}`, and `"Save profile"` button.
   - Inside **`#access`**, keep the existing `Roles` (`set_person_roles`), `Bonds` (`set_helper_team_leader`, `add_manual_bond`, `remove_manual_bond`), and `Company email` (`attach_company_email`, `revoke_company_email`) cards intact, and add a **Django Groups & Permissions** `.bo-card`:
     - List `django_groups.managed_groups` (`g.name` + `g.caps|length` perms) with a `"Sync Django groups"` form (`action="sync_groups"`).
     - If `custom_groups` is non-empty, allow assigning extra non-managed Django groups (`action="set_custom_groups"`, checkboxes `name="custom_groups"` with `value="{{ g.pk }}"`, checked when `g.pk in person_custom_ids`, plus `{% include "backoffice/_confirm.html" %}`).
     - Display the resolved Django capability permissions (`django_groups.permissions` & `django_groups.direct_permissions`: `codename`, `label`, `source`).
3. **Backoffice Roles & Django Groups (`backoffice/templates/backoffice/roles.html`)**:
   - Keep the 4 per-role edit cards (`Edit {{ col.name }}`, `name="role"`, `name="cap:{{ row.cap }}"`, `action="save"`, `action="reset_defaults"`, `{% include "backoffice/_confirm.html" %}`) intact so existing single-role workflows continue working unchanged.
   - Upgrade the **Permission × Role matrix** into a live editable form (`action="save_matrix"`):
     - Each row displays `row.label` and Django permission codename (`<code>{{ row.codename }}</code>`).
     - Each role cell renders an accessible checkbox (`name="matrix:{{ cell.role }}:{{ row.cap }}"` checked when `cell.has`).
     - Also provide a compact per-permission `"Assign roles"` `<details>` drawer on each row (`action="save_capability"`, hidden `cap="{{ row.cap }}"`, checkboxes `name="roles"` for every role column `col.role`, plus confirmation) so administrators can set all roles for any single permission in one place.
     - Include a matrix footer (`{% include "backoffice/_confirm.html" %}` + `"Save matrix"` button).
   - Add a `"Sync all users' Django groups"` action (`action="sync_all_groups"` + confirmation) and expand the **Django Groups** summary card to list `others` (`name`, `members`, `perms_count`, `description`) and `custom_groups`.
4. **Backoffice Access Requests List & Detail (`backoffice/templates/backoffice/access_list.html`, `backoffice/templates/backoffice/access_detail.html`)**:
   - **`access_list.html`**:
     - Render `status_tabs` (`(code, label, count)`) with counts (`All`, `Pending`, `Approved`, `Invite sent`, `Active account`, `Rejected`, `Expired`, `Revoked`) and add search/filter bar (`q`, `bond`, `role`) preserving `status`.
     - Show `Status` pill (`.warn` for `PENDING`, `.ok` for `GRANTED`/`USED`, `.danger` for `REJECTED`/`REVOKED`, `.muted` for `EXPIRED`) AND, when `r.linked_user` exists, show username link (`person_detail`) + account standing pill (`r.account_status`: `ACTIVE`/`SUSPENDED`/`BURNED`).
     - Add an **Actions** column supporting quick inline POST forms (`request_pk={{ r.pk }}`):
       - `PENDING` / `EXPIRED`: `Review` link (`access_detail`), `Grant` (`action="grant"`), collapsible `Reject` (`action="reject"`).
       - `GRANTED`: `Re-send` (`action="reissue"`), collapsible confirm `Revoke` (`action="revoke"` + reason + `suspend_user` checkbox + `confirm_password`).
       - `USED` or `r.linked_user`: collapsible confirm `Revoke` (`action="revoke"` + reason + `suspend_user` checkbox + `confirm_password`), plus if `r.account_status == 'ACTIVE'` collapsible confirm `Suspend` (`action="suspend_account"` + reason + `confirm_password`), or if `r.account_status == 'SUSPENDED'` collapsible confirm `Reinstate` (`action="reinstate_account"`).
     - Preserve `{{ query }}` across `.bo-pager` pagination links.
   - **`access_detail.html`**:
     - Show linked user & current account standing (`target_state`) and active roles (`target_roles`) in the summary card.
     - In the Action / Decide card:
       - `PENDING` / `EXPIRED`: `Grant & send invite` (`action="grant"`) + `Reject` (`action="reject"`).
       - `GRANTED`: `Re-send invite (new code)` (`action="reissue"`), **Revoke invite** (`action="revoke"` with reason + `_confirm.html`), and `Reject` (`action="reject"`).
       - `USED` (or whenever `existing_user` is present, including `EXPIRED`/`REVOKED`):
         - Show **Revoke granted access** form (`action="revoke"`, reason input, checkbox `name="suspend_user"` `"Also suspend user account"`, `{% include "backoffice/_confirm.html" %}`).
         - If `existing_user` and `target_state == 'ACTIVE'`: **Suspend user account** form (`action="suspend_account"`, reason required, `{% include "backoffice/_confirm.html" %}`).
         - If `existing_user` and `target_state == 'SUSPENDED'`: **Reinstate user account** form (`action="reinstate_account"`, `{% include "backoffice/_confirm.html" %}`).
         - Quick links to `Manage profile & roles` (`person_detail`) and `Ban permanently` (`person_detail#account`).
5. **Verification**:
   - Ensure CSS styling in `backoffice/static/backoffice/backoffice.css` stays clean/responsive across mobile & desktop (bump CSS cache-buster query string in `base.html` if modified), run Django template compile check on all 5 templates, and mark Section 55 `[COMPLETED]` with `55.2 Implemented Changes`.

### 55.2 Implemented Changes
1. **Backoffice People List (`backoffice/templates/backoffice/people_list.html`)**:
   - Added quick status/standing filter pills (`All`, `Active`, `Suspended`, `Burned`, `Needs role`) using `people_counts` and preserving `q`, `bond`, `role`, and `group_name`.
   - Added a **Django group** `<select name="group">` filter (`groups` / `group_name`) and `Clear` button to the filter bar.
   - Displayed `r.active_facility` (`Active bond`), synced `r.groups` pills, and responsive `.bo-table-stack` rows with quick action links (`Profile` -> `#profile`, `Support` -> `#support`, `Account` -> `#account`), preserving all query parameters (`q`, `status`, `bond`, `role`, `group`, `needs_role`) in pagination links.
2. **Backoffice Person Detail — Profile & Django Groups (`backoffice/templates/backoffice/person_detail.html`)**:
   - Added the **Profile** tab (`data-tab="profile"`, `#profile`) showing identity/profile details (`person.username`, `person.get_full_name`, `person.email`, `person_profile.active_facility`, `origin_request.phone`, `state`, `date_joined`, `last_login`, `origin_request` link) alongside an **Edit profile** form (`action="update_profile"` with `first_name`, `last_name`, `email`, `active_facility`, and `backoffice/_confirm.html`).
   - Added the **Django Groups & Permissions** card inside `#access` displaying `django_groups.managed_groups` with a `"Sync Django groups"` form (`action="sync_groups"`), editable `custom_groups` checkboxes (`action="set_custom_groups"`), and a responsive table of resolved `django_groups.permissions` and `django_groups.direct_permissions`.
   - Preserved `Roles` (`set_person_roles`), `Bonds` (`set_helper_team_leader`, `add_manual_bond`, `remove_manual_bond`), and `Company email` (`attach_company_email`, `revoke_company_email`) forms and handlers intact.
3. **Backoffice Roles & Django Groups (`backoffice/templates/backoffice/roles.html`)**:
   - Upgraded the **Permission × Role matrix** to an editable matrix (`action="save_matrix"`) using HTML5 `form="bo-matrix-form"` on matrix checkboxes (`matrix:<role>:<cap>`) and a non-nested `#bo-matrix-form` submit footer with `backoffice/_confirm.html` (`"Save matrix"`).
   - Added per-permission `"Assign roles"` `<details>` drawers (`action="save_capability"`, `cap`, `roles` checkboxes, and `backoffice/_confirm.html`) without nesting `<form>` elements.
   - Kept the 4 per-role edit cards (`action="save"`, `action="reset_defaults"`) intact, added `"Sync all users' Django groups"` (`action="sync_all_groups"`), and expanded the **Django Groups** summary table to list `others` and `custom_groups`.
4. **Backoffice Access Requests List & Detail (`backoffice/templates/backoffice/access_list.html`, `backoffice/templates/backoffice/access_detail.html`)**:
   - **`access_list.html`**: Rendered `status_tabs` with counts (`All`, `Pending`, `Approved`, `Invite sent`, `Active account`, `Rejected`, `Expired`, `Revoked`), added search/filter bar (`q`, `bond`, `role`), displayed linked user + `r.account_status` standing, added non-nested inline POST action forms and collapsible confirmation drawers (`grant`, `reissue`, `reject`, `revoke`, `suspend_account`, `reinstate_account`), and preserved `{{ query }}` across pagination links.
   - **`access_detail.html`**: Added linked user (`existing_user`), `target_state`, and `target_roles` in the summary card, and added status-aware forms for `PENDING`/`EXPIRED` (`grant`, `reject`), `GRANTED` (`reissue`, `reject`, `revoke`), `USED`/linked account (`revoke` with `suspend_user`, `suspend_account`, `reinstate_account`), plus quick links to `person_detail` and `person_detail#account`.
5. **Styling & Cache Busting (`backoffice/static/backoffice/backoffice.css`, `backoffice/templates/backoffice/base.html`)**:
   - Added responsive styles for `.bo-filter-count`, `.bo-row-actions`, `.bo-access-actions`, `.bo-subcard`, `.bo-profile-grid`, `.bo-group-checks`, `.bo-matrix-table`, `.bo-matrix-check`, `.bo-cap-drawer`, and `.bo-role-cards`, with mobile sticky first column and card stacking under `@media (max-width: 860px)`.
   - Bumped `backoffice.css?v=r16` to `backoffice.css?v=r17` in `backoffice/templates/backoffice/base.html`.

---

## 56. Backoffice Inbox Completeness, Account Device Slot Limits, QR Pairing & Time-Limited Helper Access UI - [COMPLETED]

### 56.1 Requirements
1. **Backoffice Inbox (`backoffice/templates/backoffice/overview.html`)**:
   - Use `attention_total` for the top subtitle (`Things waiting for you across every bond.` vs `Nothing is waiting for you.`) and show every pending/alert category in the `Needs you` list:
     - Keep all existing items verbatim (`stats.needs_role`, `stats.pending_requests`, `nav_pending_devices`, `stats.open_flags`, `stats.failed_24h`, `expired_itms` with `"has expired"`, `grace_users`).
     - Show `(including {{ stats.ineligible_pending }} ineligible)` on the pending devices row when `stats.ineligible_pending > 0`.
     - Add actionable Inbox rows linking directly to their resolution views:
       - `nav_unread_photos`: unread/OCR-failed photos -> `{% url 'backoffice:support_hub' %}?issues=1`
       - `stats.outbox_waiting`: offline outbox installs waiting to send -> `{% url 'backoffice:support_hub' %}?issues=1`
       - `stats.conflicts`: plate/order conflicts to resolve -> `{% url 'backoffice:support_hub' %}?issues=1`
       - `stats.locked_accounts`: locked-out usernames (`class="bad"`) -> `{% url 'backoffice:signins' %}?show=failed`
       - `stats.security_alerts_24h`: security alerts in the last 24 hours (`class="bad"`) -> `{% url 'backoffice:signins' %}`
       - `stats.expired_temp_devices`: expired temporary device access -> `{% url 'backoffice:devices' %}?status=EXPIRED`
       - `stats.expiring_soon_devices`: temporary device access expiring within 4 hours -> `{% url 'backoffice:devices' %}?status=APPROVED`
       - `stats.expired_temp_accounts`: accounts whose temporary access window expired (`class="bad"`) -> `{% url 'backoffice:people_list' %}`
       - `stats.pending_installs`: laptop install(s) awaiting enrollment -> `{% url 'backoffice:installs' %}`
       - `stats.offline_installs`: active laptop install(s) offline > 30 min -> `{% url 'backoffice:installs' %}`
       - `stats.email_failed`: failed email notification(s) -> `{% url 'backoffice:services' %}`
     - Also show `attention_total` pill next to `Needs you` if > 0.
2. **Backoffice Devices (`backoffice/templates/backoffice/devices.html`)**:
   - Add a crisp top policy summary banner using `sec_cfg`:
     `Max {{ sec_cfg.max_devices_per_account }} device(s) per account ({{ sec_cfg.max_desktop_devices }} laptop/desktop + {{ sec_cfg.max_mobile_devices }} phone/tablet) · Helper window: {{ sec_cfg.helper_access_hours }}h` with a link `"Change policy"` -> `{% url 'backoffice:controls' %}`.
   - In each row:
     - Show `d.slot_info.slot_summary` badge (`.pill.warn` when `not d.slot_info.allowed`, `.pill.muted` otherwise) when `d.slot_info` exists, plus `"Helper (time-limited)"` `.pill.warn` if `d.is_helper`.
     - In Status column, display `d.expires_at` (`Expires {{ d.expires_at|date:"Y-m-d H:i" }}` or `.pill.danger` `Expired` if `d.status == 'EXPIRED'`) vs `Permanent` for approved devices without expiry.
     - In `approve_device` form (for eligible devices not yet `APPROVED`):
       - Keep `user_pk` selector intact.
       - Add optional `duration_hours` selector (`""` = Auto [{{ sec_cfg.helper_access_hours }}h for Helpers / Permanent otherwise], `"12"` = 12 hours, `"24"` = 24 hours, `"72"` = 3 days, `"168"` = 7 days, `"0"` = Permanent).
       - Add `replace_existing` checkbox (`"Replace old device if slot full"`, checked cleanly only if user wants to swap out the previous phone/laptop).
     - For `APPROVED` or `EXPIRED` devices: add compact `extend_device` form (`action="extend_device"`, `duration_hours` selector `+12h`, `+24h`, `+7d`, `0` = Permanent, `"Update window"` button) alongside `Block`.
3. **Backoffice Person Detail (`backoffice/templates/backoffice/person_detail.html`)**:
   - Display `device_slot_summary.slot_summary` and `is_helper` badge in `#profile` and `#signins` -> `Devices`.
   - Under `#account` (when `state.status == 'ACTIVE'` and not burned): add a **Temporary access window** form (`action="set_temp_access"`, displaying current `state.access_expires_at` or `Permanent`, `<select name="duration_hours">` with `12`, `24`, `72`, `168`, `0` [Clear / Permanent], plus `{% include "backoffice/_confirm.html" %}` and `"Save access window"` button).
   - Under `#signins` -> `Devices`: include `d.device_type`, `d.status`, and `d.expires_at` (`Expires Y-m-d H:i` vs `Permanent`).
4. **Backoffice Sign-ins (`backoffice/templates/backoffice/signins.html`)**:
   - Classify `'EXPIRED'` and `'LIMIT'` (`DEVICE_EXPIRED`, `DEVICE_LIMIT_REACHED`) as `.danger` pills in the Security Events table.
5. **Verification**:
   - Verify template syntax, inline handlers (`scripts/check_handlers.py`), CSS cache-buster (`backoffice.css` if changed), run `pytest` on `backoffice/tests/test_backoffice.py`, and mark Section 56 `[COMPLETED]` with `56.2 Implemented Changes`.

### 56.2 Implemented Changes
1. **Backoffice Inbox (`backoffice/templates/backoffice/overview.html`)**:
   - Switched top subtitle and `Needs you` list gating to `attention_total`, showing an `attention_total` `.pill.warn` count badge on `Needs you`.
   - Kept all existing rows (`stats.needs_role`, `stats.pending_requests`, `nav_pending_devices`, `stats.open_flags`, `stats.failed_24h`, `expired_itms` with `"has expired"`, `grace_users`) and added `(including {{ stats.ineligible_pending }} ineligible)` on pending devices.
   - Added actionable rows for `nav_unread_photos`, `stats.outbox_waiting`, `stats.conflicts`, `stats.locked_accounts`, `stats.security_alerts_24h`, `stats.expired_temp_devices`, `stats.expiring_soon_devices`, `stats.expired_temp_accounts`, `stats.pending_installs`, `stats.offline_installs`, and `stats.email_failed` linking to their respective resolution screens.
2. **Backoffice Devices (`backoffice/templates/backoffice/devices.html`)**:
   - Added the top `sec_cfg` policy summary banner (`max_devices_per_account`, `max_desktop_devices`, `max_mobile_devices`, `helper_access_hours`) with a `"Change policy"` link to `{% url 'backoffice:controls' %}`.
   - Added `d.is_helper` (`"Helper (time-limited)"`) and `d.slot_info.slot_summary` badges, `d.expires_at` / `Expired` / `Permanent` status indicators, `duration_hours` and `replace_existing` controls in `approve_device`, and the `extend_device` (`+12h`, `+24h`, `+7d`, `Permanent` -> `"Update window"`) form for `APPROVED`/`EXPIRED` devices, wrapped cleanly inside `.bo-table-stack` for mobile responsiveness.
3. **Backoffice Person Detail (`backoffice/templates/backoffice/person_detail.html`)**:
   - Displayed `device_slot_summary.slot_summary`, `is_helper` badge, and `state.access_expires_at` in `#profile`, plus `device_slot_summary.slot_summary`, `is_helper`, `d.device_type`, `d.status`, and `d.expires_at` under `#signins` -> `Devices`.
   - Added the **Temporary access window** card (`action="set_temp_access"`, current expiry/Permanent badge, `duration_hours` select `12`/`24`/`72`/`168`/`0`, `backoffice/_confirm.html`, `"Save access window"`) under `#account` for active non-burned users.
4. **Backoffice Sign-ins (`backoffice/templates/backoffice/signins.html`)**:
   - Classified `'EXPIRED'` and `'LIMIT'` (`DEVICE_EXPIRED`, `DEVICE_LIMIT_REACHED`) as `.danger` pills in the Security events table.
5. **Styling & Cache Busting (`backoffice/static/backoffice/backoffice.css`, `backoffice/templates/backoffice/base.html`)**:
   - Added `.bo-dev-actions`, `.bo-dev-form`, `.bo-dev-form-row`, `.bo-dev-extend`, `.bo-dev-block` styles and `@media (max-width: 860px)` responsive stacking; bumped `backoffice.css?v=r17` to `backoffice.css?v=r18`.

---

## 57. Backoffice Services — Email Delivery & Outbox Controls UI - [COMPLETED]

### 57.1 Requirements
1. **Email Delivery & Outbox Card (`backoffice/templates/backoffice/services.html`)**:
   - Place a structured **Email delivery & outbox** `.bo-card` (`id="email-delivery-card"`) right below `#connections-card` (preserving all `#connections-card` text including `"waiting to be sent"` and `"given up"` intact!).
   - Display status pills & summary from `email_health`:
     - API status: `.pill.ok` `"Resend configured"` when `email_health.configured` else `.pill.warn` `"Dev console fallback (RESEND_API_KEY not set)"`.
     - Sender address: `{{ email_health.from_email }}`.
     - Counters: `{{ email_health.pending }}` waiting, `{{ email_health.failed }}` failed, `{{ email_health.sent_24h }}` sent in 24h.
   - Include non-nested forms (`method="post"`, hidden `kind="email"`):
     - **Send test email**: `to_email` input (`value="{{ request.user.email }}"`), `{% include "backoffice/_confirm.html" %}`, `<button name="action" value="test_email">Send test email</button>`.
     - **Queue actions**: `{% include "backoffice/_confirm.html" %}` with `<button name="action" value="flush_outbox">Flush waiting queue</button>`, conditional (or enabled) `<button name="action" value="retry_failed">Retry failed emails</button>`, and `<button class="bo-btn danger" name="action" value="clear_failed">Dismiss failed</button>` when `email_health.failed > 0`.
   - Recent `EmailOutbox` table (`.bo-table.bo-table-stack`): `When`, `Kind`, `To`, `Subject`, `Attempts`, `Status` (`.ok` for `SENT`, `.warn` for `PENDING`, `.danger` for `FAILED`), `Error`.
2. **Verification**:
   - Compile `services.html`, check for no nested `<form>` tags, run `pytest core/tests/test_circuit_breaker.py backoffice/tests/test_backoffice.py`, and mark Section 57 `[COMPLETED]` with `57.2 Implemented Changes`.

### 57.2 Implemented Changes
1. **Email Delivery & Outbox Card (`backoffice/templates/backoffice/services.html`)**:
   - Added `#email-delivery-card` directly below `#connections-card` while preserving all `#connections-card` copy (`"waiting to be sent"` and `"given up"`).
   - Rendered `email_health` status pills (`Resend configured` vs `Dev console fallback (RESEND_API_KEY not set)`, `From: {{ email_health.from_email }}`, `waiting`, `failed`, and `sent in 24h`).
   - Added two standalone non-nested `<form method="post">` blocks (`kind="email"`): **Send test email** (`to_email` prefilled with `request.user.email`, `backoffice/_confirm.html`, `action="test_email"`) and **Outbox queue controls** (`backoffice/_confirm.html`, `action="flush_outbox"`, `action="retry_failed"`, and conditional `action="clear_failed"` when `email_health.failed`).
   - Added the responsive `.bo-table.bo-table-stack` **Recent outbox** table displaying `When`, `Kind`, `To`, `Subject`, `Attempts`, `Status` (`.ok` / `.warn` / `.danger`), and `Error` across `email_health.recent`.


















---

## 58. Centralized SearchService Alignment (Strict Day Order Linking & Server History Search) - [COMPLETED]

### 58.1 Backend Search Contract
- `GET /api/orders/`: Accepts `strict_day=1` and `include_archived=0` to restrict Order Linking searches strictly to today's working-day, open, unclaimed ITMS orders for the active bond (never falling back to old, installed, archived, claimed, or cross-bond orders).
- `GET /api/history/`: Accepts `search=<q>` (alias `q=<q>`) to filter server-side audit logs and pairs using canonicalized plate/order matching before slicing.

### 58.2 Implemented Changes
1. **Review Link Order Modal (`core/static/core/js/tab_queue.js`)**:
   - Updated `searchOrdersForLinking` to send `&strict_day=1&include_archived=0` on `/api/orders/` requests.
   - Removed the silent fallback fetch to `/api/orders/?for_linking=1&limit=50` when a search returned zero matches, and rendered an explicit `No open orders for today match "...".` empty state.
2. **Mobile Companion Link Sheet (`core/static/core/js/mobile_companion.js`)**:
   - Updated `handleMobileOrderSearchInput` to pass `&strict_day=1&include_archived=0` on `/api/orders/`.
3. **History Tab Search (`core/static/core/js/tab_history.js`)**:
   - Wired debounced (250ms) server-side `?search=` querying to `/api/history/` with stale-response sequence guarding and whitespace-insensitive client matching.
4. **Cache Busting (`core/templates/core/base.html`, `core/templates/core/mobile_companion.html`)**:
   - Bumped `tab_queue.js?v=r9`, `tab_history.js?v=r2`, and `mobile_companion.js?v=r5`.
