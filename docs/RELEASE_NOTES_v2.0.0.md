# Release Notes: CLOSE Copilot v2.0.0 — Unified Workspace, Pairing & Backup Ops

**Baseline:** `v1.3.5-legacy` (unified `redesign/ui` + all live production fixes + training hub + backup automation).  
**Branches / Tag:** `main`, `release/linux`, `release/windows` · `v2.0.0` (`core/version.py` = `2.0.0`).

`v2.0.0` consolidates the redesigned operator web interface, backoffice & support tools, live production fixes, vision training pipelines, and automated off-site media backup services into a single unified codebase.

## Unified UI & Navigation Consolidation
- **Consolidated workspace (`64d4c29`, `b65a4d3`, `6a3d9dc`):** Unified the redesigned layout across Today/Dashboard, Batches, Review Queue, Orders, Stock, Reports, History, and Settings.
- **Cleaner Day Bar & Sidebar (`0c80957`):**
  - Moved the submission status indicator (`#header-submission-indicator`), ITMS connection status badge (`#header-itms-badge` showing the connected `ITMS · <email>` account), and Dry-Run / Live mode toggle (`#header-dryrun-badge`) into the top day bar (`core/templates/core/partials/_day_bar.html`, `core/static/core/css/r_daybar.css`).
  - Removed repeated mode/ITMS/submission blocks from the sidebar footer (`core/templates/core/base.html`, `core/static/core/css/close.css`).
- **History & role scoping fixes:** Scoped non-pair history log entries cleanly (`operator=request.user` or `operator__isnull=True` in `core/views/dashboard.py`).

## Mobile Capture, QR Pairing & Queue Speedups
- **Stable QR pairing tokens (`core/services/device_access_service.py`):** `generate_qr_pairing_token` reuses the active signed `pair_token` per `(user_id, security_stamp, secret_fp)` for `6` hours (`QR_PAIR_TOKEN_REUSE_SECONDS`), preventing token rotation mid-scan while preserving `12`-hour validity (`QR_PAIR_TOKEN_TTL_SECONDS`) and immediate revocation on suspend/burn.
- **Active-port QR URL fallback (`core/views_mobile.py`):** `api_network_info` checks `_is_local_port_listening(443)` on local HTTP hosts so setups without a local TLS listener on port `443` serve a working HTTP URL (`http://<lan-ip>:<port>/mobile/?pair_token=...`) instead of hanging on an unreachable `:443` port.
- **Includes `v1.3.5-legacy` performance & capture fixes:** `?compact=1` queue loading, single-query counts, client-side filtering & prefetching (`core/static/core/js/tab_queue.js`), optional `X-Accel-Redirect` support (`deploy/linux/nginx-close.conf`), and IndexedDB synced-photo retention (`core/static/core/js/mobile_companion.js`).

## Backoffice, Governance, Security & Reporting
- **Database migrations:** Adds `core.0036`–`0039` (`stock_rows_belong_to_a_bond`, `email_outbox`, `records_belong_to_itms_accounts`, `background_worker_queue`) and `governance.0013`–`0017` (`feature_usage_day`, `helper_team_leader`, `securityevent` types, `accessrequest` revoked status, `accountstate.access_expires_at`).
- **Support hub, Vision OCR & Photos browser:** Added dedicated Backoffice **Support** hub (`/backoffice/support/`), remote Vision OCR triggers from Backoffice Support/Person/Photos views, crisp preview/vault image rendering (`object-fit: contain`), Nginx `/media/` `X-Accel-Redirect` support, and consolidated Bond/ITMS-account photo scoping.
- **Mobile & operator UI polish:** Consolidated Review, Today, Capture (Conveyor / Off-Conveyor), ITMS Orders, Reports, Stock, and PWA installability fixes; aligned global dry-run/ITMS mode controls and mandatory requester names.
- **Controls & Technical health:** Structured 4-column Backoffice controls for kill switches, features, and policies (`identity.company_domains`, `identity.company_email_grace_days`, device/helper limits); OS-aware RAM, CPU, disk, and service probes across Windows and Linux.
- **Monthly & Bond reports:** Exact bond matching (e.g., `EAGLE` vs `EAGLES`), `ItmsWarehouseAccess.company_email` scoping, `account` filter, and **By Bond & ITMS account** monthly summary & CSV exports.
- **People, Profile, Roles & Django Groups:** Added Person Profile editor (`update_profile`), custom Django Group assignments, live Permission × Role matrix and per-permission role assignment across Django `Group` permissions, plus Access Requests **All / Approved / Rejected / Expired / Revoked** views with inline `revoke`, `suspend_account`, and `reinstate_account` controls.
- **Security, Device Limits, QR Pairing & Email Outbox:** Enforced automation UA & empty-telemetry eligibility checks (`DEVICE_INELIGIBLE`), cookie-resumed & non-password sign-in logging, 24 security event types, configurable per-account device slot limits (default **2**: `1` laptop/desktop + `1` phone/tablet including tablets), QR slot enforcement & Helper time-limited access expiry (`12h` default), expanded **Inbox** attention aggregation, HTML-escaped email templates, and Backoffice email queue test/flush/retry tools (`email_health_summary`, `retry_failed_outbox`, `send_test_email`).

## Vision Training Hub (`training/`)
- Organized modular `char_detector`, `plate_detector`, and Stage 3 `orientation_detector` workflows with dataset preparation management commands, Colab runners, notebooks, and hybrid neural orientation support (`core/vision/orientation.py`).

## Infrastructure & Off-Site Backups (`deploy/linux/`)
- **Incremental Photo Backup Service (`sync_photos_to_backup.sh`, `itms-photo-backup.service`, `itms-photo-backup.timer`):** Runs every `15` minutes with low CPU/I/O priority (`Nice=15`), incrementally syncing `/opt/itms/media/vault/` and `/opt/itms/media/crops/` via `rsync` to the off-site backup host (`ssh meet`) without deleting remote backups.
- **Monthly Vault Archival (`archive_monthly_vault.sh`, `itms-monthly-archive.timer`):** Archives monthly vault directories with SHA-256 checksums and ships tarballs to `ARCHIVE_REMOTE_HOST` when configured.

## Fallback / Rollback
If rollback to the previous UI is ever required, checkout tag `v1.3.5-legacy` / branch `release/v1.3.5-legacy` and restore the pre-upgrade database backup as needed.
