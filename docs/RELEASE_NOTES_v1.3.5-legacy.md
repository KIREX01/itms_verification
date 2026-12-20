# Release Notes: CLOSE Copilot v1.3.5-legacy (Legacy UI Fallback)

**Baseline:** v1.3.2 (incorporating v1.3.3 – v1.3.4 and production hotfixes).  
**Branch / Tag:** `release/v1.3.5-legacy` · `v1.3.5-legacy` (`core/version.py` = `1.3.5`).

This release preserves the classic (pre-redesign) UI together with all live production fixes and performance improvements, providing a clean, self-contained fallback branch if rollback from `v2.0.0` is ever needed.

## Security, CSRF & Production Safety
- **CSRF fixes over HTTPS (`v1.3.3`, `v1.3.4`, `8cd25ef`):** Ensured CSRF cookies and tokens are set cleanly on device gate pages, self sign-up forms, and 2-step administrator setup pages, with a friendly CSRF error page.
- **No simulated submissions in production (`bf250ed`):** Removed fallback mock/simulated ITMS submission behavior in production and surfaced the active sync ITMS account cleanly.
- **UI error fix (`0180ebd`):** Fixed broken inline image-fallback handler syntax errors.

## Review Queue Performance & Photo Delivery
- **Faster Queue loading & filtering (`core/views/pairs.py`, `core/static/core/js/tab_queue.js`):**
  - Added `?compact=1` mode, single-query `aggregate()` status counts, and `select_related` optimization to eliminate N+1 queries on large (250+ pair) queues.
  - Added client-side status filtering, debounced search, 80-card chunked rendering, and `±1` adjacent photo prefetching.
- **Optional Nginx `X-Accel-Redirect` photo offloading (`deploy/linux/nginx-close.conf`, `core/tests/test_photo_delivery.py`):** Offloads authenticated photo downloads from Gunicorn worker threads when `CLOSE_MEDIA_X_ACCEL=1` is enabled alongside `/_close_vault/` and `/_close_media/` Nginx locations.

## Bond Scoping, Matching & Mobile Capture
- **Bond & ITMS account scoping (`core/services/bond_service.py`, `core/services/order_sync.py`, `core/tests/test_bond_scoping_regression.py`):** Improved per-account / bond scoping across order syncing, plate matching (`core/matcher/`), and pair detail hardware views.
- **Mobile capture preview retention (`core/static/core/js/mobile_companion.js`):** Stopped deleting synced photos immediately from IndexedDB (`markOutboxItemSynced`, `clearOutboxItemsForSession`); retained photos for the active session/batch until submitted with `/media/` URL fallback so operators can inspect captured photos without blank preview modals.
