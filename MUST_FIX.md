# MUST_FIX: Production Incidents & Architectural Guardrails for `itms_redesign`

This document records the production issues diagnosed and resolved on `close` (`16.170.39.187` / `itms_verification`) on **2026-12-09**, along with the concrete rules `itms_redesign` must enforce so they cannot recur.

---

## 1. Multi-Account Upload & Order-Matching Mix-Up (`e.akena@itms-ug.com` vs `a.gerrad@itms-ug.com`)

### Symptom
- Photos of **SPIRO** motorcycles (whose `InstallationOrder` records belonged to `e.akena@itms-ug.com`) were ingested into walk batches (`BATCH-20261209-175217-de1022`, `BATCH-20261209-173810-3fa96b`) stamped with `account_email = "a.gerrad@itms-ug.com"` and `operator = None`.
- Because `order_matcher` searched pending orders under `a.gerrad@itms-ug.com`, **65 pairs** failed to match `e.akena@itms-ug.com`'s SPIRO orders and became stuck in `CONFLICT` (`order = None`).

### Root Cause
1. **Mobile/Walk views ignored `request.user`**: In `core/views_mobile.py` (`mobile_companion_view`, `api_mobile_ping`, `api_mobile_status`, `api_mobile_upload`, `api_mobile_new_batch`), `vault_service.get_or_create_mobile_batch()` and `get_or_create_uturn_batch()` were called **without** `user=request.user`.
2. **Global singleton fallback**: `_resolve_batch_email()` in `core/services/vault_service.py` fell back to `get_current_itms_account()` (the single shared `itms_session.json` file). Whichever operator connected to ITMS most recently overwrote that global session for everyone.
3. **Order matcher used the global account**: `core/matcher/order_matcher.py` (`find_best_match()` / `get_pending_orders_queryset()`) fell back to `get_current_itms_account()` instead of reading the pair/batch's own `account_email`.

### Fix Applied & `itms_redesign` Rules
- **Never use a global `itms_session.json` singleton for web/mobile requests.** Always resolve identity from `request.user` → `OperatorITMSSession` (`OperatorRequestEnvelope`).
- **Scope mobile/walk batches to `operator=user`**: Pass `user=request.user` into `get_or_create_mobile_batch(user=...)` and `get_or_create_uturn_batch(user=...)`, and filter active batch lookups by `operator=user`.
- **Prefer `OperatorITMSSession.itms_email` over `user.email`** in `_resolve_batch_email()` when `user` has an active ITMS session (local user emails like `kiregeyafrancis@gmail.com` often differ from the company ITMS login `e.akena@itms-ug.com`).
- **Scope `order_matcher` to the pair/batch's own `account_email`**: Resolve `account_email` from `pair.account_email` → `batch.account_email` → `batch.operator`'s `OperatorITMSSession.itms_email`, and pass `account_email` explicitly into `find_best_match()` and `get_pending_orders_queryset()`.

---

## 2. Warehouse / Bond Code Collision (`AGM` Shared by SPIRO and EAGLE / HAOJUE)

### Symptom
- Live ITMS warehouse queries showed two completely different companies with distinct UUIDs and addresses:
  - `AGM SOLUTIONS UGANDA LIMITED (SPIRO) - INSTALLATION` (`8c59352a-41a6-4548-adb1-e79ca80b6a15`, Old Portbell Rd, Kampala) → **`e.akena@itms-ug.com`**
  - `EAGLE GENERAL TRADERS (HAOJUE) - INSTALLATION` (`4ecb69dd-e8d5-434e-be0e-f85cb84b8cb4`, Namanve Industrial Park) → **`a.gerrad@itms-ug.com`**
- Both installation warehouses were mapped to the **same `facility_code = "AGM"`** (and both `- STORAGE` warehouses swapped `AGM_STORAGE` / `AGM_STORAGE_2`).
- As a result, `BondMembership`, `ItmsWarehouseAccess`, `InstallationOrder.facility_code`, `IngestionBatch.facility_code`, and `VehicleInstallationPair.facility_code` collapsed SPIRO and EAGLE together, and Backoffice → Bonds showed `Atine Gerald` (`atine`, `kirex314@gmail.com`) under `AGM` instead of `EAGLE`.

### Root Cause
In `core/services/itms_web_client.py` (`_derive_facility_code()` and `fetch_warehouses_from_itms()`), generic substring checks (`"STORAGE" in upper_name` and `"INSTALLATION" in upper_name`) ran **before** company-specific checks (`"EAGLE" in upper_name or "HAOJUE" in upper_name`), hijacking `EAGLE GENERAL TRADERS (HAOJUE) - INSTALLATION` into `AGM` and `... - STORAGE` into `AGM_STORAGE`.

### Fix Applied & `itms_redesign` Rules
- **Match specific company/bond names BEFORE generic role suffixes (`INSTALLATION`, `STORAGE`)**:
  - `EAGLE` / `HAOJUE` → `EAGLE` (installation) and `EAGLE_STORAGE` (storage)
  - `SPIRO` / `AGM` → `AGM` (installation) and `AGM_STORAGE` (storage)
- **Single source of truth for code derivation**: Call `_derive_facility_code()` in `fetch_warehouses_from_itms()` instead of duplicating `if/elif` logic.
- **Unique `facility_code` per physical bond**: Two distinct companies/UUIDs must never share a `facility_code`.
- **Storage vs. Installation representation**: `- INSTALLATION` (active orders) and `- STORAGE` (kit storage) are two views of the same physical bond; group or link `*_STORAGE` under its parent bond in Backoffice UI so operators/team leaders are not confused by duplicate bond entries.

---

## 3. Backoffice Photo Visibility (`/backoffice/photos/` & `/admin/`)

### Symptom
- When diagnosing cross-account upload issues, administrators had no way to view all uploaded photos across accounts, facilities, and batches from `/backoffice/` (and Django Admin `/admin/core/evidenceimage/` had no image thumbnails or previews).

### Fix Applied & `itms_redesign` Rules
- **Backoffice Photos Section**: Keep a dedicated `/backoffice/photos/` route + sidebar **Photos** link in `backoffice` with pagination and filters for `q` (plate/batch/email/file), `account_email`, `facility`, `status`, `orientation`, and `date`.
- **Operator Console API**: Keep `GET /api/images/` returning paginated `EvidenceImage` metadata (`url`, `thumb_url`, `preview_url`, `account_email`, `facility_code`, `batch_id`, `status`, `orientation`, `ingested_at`).
- **Django Admin Previews**: Keep thumbnail and full-size preview fields in `EvidenceImageAdmin` and batch photo links in `IngestionBatchAdmin`.

---

## 4. Quality Gate / Order Hold Flagging (`QualityFlag`)

### Verified Behavior
- `submission_worker.py` (`submission_block_message(pair)`) checks `QualityFlag` (`status="OPEN"`) across the **pair, its `InstallationOrder`, and its `InstallationKit`**. Raising an `OPEN` flag on an `InstallationOrder` (e.g., `PO-UMA011RP-091226` for `UMA011RP`) blocks submission/closing even before photos are paired.

### `itms_redesign` Rule
- Preserve the 3-target `QualityFlag` gate (`PAIR`, `ORDER`, `KIT`) in `submission_worker`.
- In `blocking_flags_for_pair(pair)`, guard against unsaved `pair` instances (`pair.pk is None`) before passing `pair` into Django ORM `Q(pair=pair)` filters so `ValueError: Model instances passed to related filters must be saved` cannot occur.

---

## 5. Reports Tab Global Aggregation Across Accounts & Bonds

### Symptom
- `GET /api/reports/totals/` (`core/views/dashboard.py` → `report_service.get_system_totals()` and `get_date_driven_plate_totals()`) aggregated `InstallationOrder.objects.all()`, `EvidenceImage.objects.all()`, `IngestionBatch.objects.all()`, `VehicleInstallationPair.objects.all()`, and `InstallationKit.objects.all()` without filtering by the logged-in operator's ITMS account or facility.
- Operators on one account/bond saw combined totals from all accounts (`e.akena@itms-ug.com` + `a.gerrad@itms-ug.com`).

### Fix Applied & `itms_redesign` Rules
- **Always pass `account_email` and `facility_code`** from `OperatorRequestEnvelope` (or `OperatorITMSSession` / `OperatorProfile`) into `report_service.get_system_totals()` and `get_date_driven_plate_totals()`.
- **Scope every report queryset** (`orders_qs`, `images_qs`, `batches_qs`, `pairs_qs`, `kits_qs`) to the caller's `account_email` / `facility_code` unless an explicit platform-admin cross-bond view is requested.

---

## 6. Stock & Dispatched Kits Mixing Across Bonds (`EAGLE` vs `AGM` / `SPIRO`)

### Symptom
- `561` `InstallationKit` rows belonging to `EAGLE GENERAL TRADERS (HAOJUE)` (`532` installation + `29` storage) had `facility_code = "AGM"`.
- `StockDispatchScan` (`1,950` rows), `DailyStockLedger` (`26` rows), `StockDelivery`, `StockReturnScan`, `StockBondTransfer`, and `SafeAuditScan` have **no `facility_code` field**, making all dispatched plates and daily stock ledgers global across every bond/account.

### `itms_redesign` Rules
- Add `facility_code = models.CharField(max_length=32, db_index=True, default="AGM")` to `StockDispatchScan`, `StockDelivery`, `DailyStockLedger`, `StockReturnScan`, `StockBondTransfer`, and `SafeAuditScan` (with unique constraints on `DailyStockLedger` updated from `(shift_date)` to `(facility_code, shift_date)`).
- Scope every query in `core/services/stock_monitoring_service.py` and `core/views/bond.py` by `facility_code` from `OperatorRequestEnvelope` so `EAGLE` dispatches/kits never mix with `AGM` (`SPIRO`).
- During ITMS kit sync, derive `InstallationKit.facility_code` from `kit.warehouse` via `_derive_facility_code()` so `EAGLE` kits always land in `EAGLE` / `EAGLE_STORAGE`.

---

## 7. Stock Ledger Strategy for `itms_redesign` (Zero-Friction Start-of-Day & End-of-Day Reconciliation)

### Problem
- Operators skip manual `StockDelivery` entry during busy shifts (`StockDelivery` count = `0` in production), causing `DailyStockLedger` (`received`, `opening`, `closing`) to drift from reality.

### Proposed Strategy for `itms_redesign`
1. **Replace Manual Delivery Entry with ITMS Kit-Diff Auto-Receiving:**
   - During ITMS kit sync (scoped per `facility_code`), snapshot `InstallationKit` records.
   - Any kit newly appearing in the bond (or moving from `*_STORAGE` to `INSTALLATION`) since the last sync is **automatically recorded as `received_today`** (`source="ITMS_SYNC"`), eliminating mandatory manual delivery entry while still allowing optional manual adjustments.
2. **Start-of-Day Checkpoint (Shift Open — 1-Click Confirm):**
   - Auto-roll yesterday's verified `closing_count` → today's `opening_count` (or initialize from live ITMS `New` kit count on day 1).
   - Run an automatic ITMS kit sync and display a simple **Start-of-Day** confirmation (`Opening + Auto-Synced New Kits`) so the Team Leader confirms the starting stock in one click.
3. **End-of-Day Checkpoint (Shift Close — 1-Number Physical Count):**
   - At shift end, show the live formula:
     `Expected Closing = Opening + Auto-Received (ITMS) − Installed Today − Returned`
   - The Team Leader enters **one number**: `Physical Count` (kits physically remaining in the safe room).
   - The system flags any variance (`Physical − Expected`) and locks the shift, carrying `Physical Count` forward as tomorrow's `Opening` and dispatching the daily reconciliation report.
4. **Per-Bond Isolation:**
   - All Start-of-Day, Auto-Receive, and End-of-Day ledgers are keyed by `(facility_code, shift_date)` so `AGM` (`SPIRO`) and `EAGLE` (`HAOJUE`) never mix.
