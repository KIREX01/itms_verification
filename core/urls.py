from django.urls import path
from django.views.generic.base import RedirectView

from core import views, views_mobile
from governance import onboarding_views

app_name = "core"

urlpatterns = [
    # Static Assets & Metadata Direct Routing
    path("favicon.ico", RedirectView.as_view(url="/static/core/logos/favicon.ico", permanent=True)),
    path("apple-touch-icon.png", RedirectView.as_view(url="/static/core/logos/apple-touch-icon.png", permanent=True)),
    path("site.webmanifest", views_mobile.app_webmanifest_view, name="app_webmanifest"),
    path("mobile/site.webmanifest", views_mobile.mobile_webmanifest_view, name="mobile_webmanifest"),
    path("sw.js", views_mobile.service_worker_view, name="service_worker"),

    # Authentication & Operator Onboarding
    path("login/", views.login_view, name="login"),
    # Onboarding: request access -> administrator grant -> signup with a single-use invite.
    path("signup/", onboarding_views.complete_signup_view, name="signup"),
    path("signup/verify/", onboarding_views.legacy_signup_verify_redirect, name="signup_verify"),
    path("logout/", views.logout_view, name="logout"),
    path("access/request/", onboarding_views.request_access_view, name="access_request"),
    # Retired: the older device request / code activation pages. /device/ replaced them (email code,
    # then sign-in with a password). Old links and bookmarks land there.
    path("access/device-request/", RedirectView.as_view(url="/device/", permanent=False), name="device_access_request"),
    path("access/activate/", RedirectView.as_view(url="/device/", permanent=False), name="access_activate"),
    path("access/review/<str:token>/", views.access_review_token_view, name="access_review_token"),
    path("api/security/overview/", views.api_security_overview, name="api_security_overview"),
    path("api/security/action/", views.api_security_action, name="api_security_action"),

    # Operator Web Dashboard
    path("", views.dashboard_view, name="dashboard"),
    path("upload/", views.upload_photos_view, name="upload_photos"),

    # ITMS WebApp Account Connection & Status
    path("api/itms/status/", views.api_itms_status, name="api_itms_status"),
    path("api/itms/connect/", views.api_itms_connect, name="api_itms_connect"),
    path("api/itms/disconnect/", views.api_itms_disconnect, name="api_itms_disconnect"),
    path("api/itms/warehouses/", views.api_itms_warehouses, name="api_itms_warehouses"),
    path("api/itms/sync_bonds/", views.api_sync_bonds, name="api_sync_bonds"),

    # ITMS WebApp Orders & Archive Explorer APIs
    path("api/itms/orders/", views.api_itms_orders_explorer, name="api_itms_orders_explorer"),
    path("api/itms/orders/sync/now/", views.api_itms_sync_now, name="api_itms_sync_now"),
    path("api/itms/orders/<str:order_ident>/", views.api_itms_order_detail, name="api_itms_order_detail"),
    path("api/itms/orders/<str:order_ident>/install/", views.api_itms_order_install, name="api_itms_order_install"),
    path("api/itms/kits/", views.api_itms_kits, name="api_itms_kits"),
    path("api/itms/plate-lifecycle/", views.api_itms_plate_lifecycle, name="api_itms_plate_lifecycle"),

    # REST APIs for Operator Workflow & Reports
    path("api/reports/totals/", views.api_reports_totals, name="api_reports_totals"),
    path("api/reports/monthly/", views.api_reports_monthly, name="api_reports_monthly"),
    path("api/reports/monthly/export/", views.api_reports_monthly_export, name="api_reports_monthly_export"),
    path("api/stats/", views.api_stats, name="api_stats"),
    path("api/pairs/", views.api_pairs_list, name="api_pairs_list"),
    path("api/pairs/create/", views.api_pair_create, name="api_pair_create"),
    path("api/pairs/<int:pair_id>/", views.api_pair_detail, name="api_pair_detail"),
    path("api/pairs/<int:pair_id>/action/", views.api_pair_action, name="api_pair_action"),
    path("api/orders/", views.api_orders_list, name="api_orders_list"),
    path("api/orders/<str:order_ident>/install/", views.api_itms_order_install, name="api_order_install"),
    path("api/orders/sync/", views.api_sync_orders, name="api_sync_orders"),
    path("api/orders/seed/", views.api_seed_orders, name="api_seed_orders"),
    path("api/pipeline/run/", views.api_run_pipeline, name="api_run_pipeline"),
    path("api/pipeline/status/", views.api_pipeline_status, name="api_pipeline_status"),
    path("api/stream/events/", views.api_stream_events, name="api_stream_events"),
    path("api/submissions/batch/", views.api_batch_submit, name="api_batch_submit"),
    # Quality flags (QI raises, TL resolves)
    path("api/flags/", views.api_flags_list, name="api_flags_list"),
    path("api/flags/raise/", views.api_flag_raise, name="api_flag_raise"),
    path("api/flags/<int:flag_id>/resolve/", views.api_flag_resolve, name="api_flag_resolve"),
    path("api/pairs/batch-submit/", views.api_batch_submit, name="api_pairs_batch_submit"),
    path("api/pairs/export/csv/", views.api_export_report, name="api_pairs_export_csv"),
    path("api/export/report/", views.api_export_report, name="api_export_report"),
    path("api/history/export/", views.api_export_report, name="api_export_history_csv"),
    path("api/settings/", views.api_settings, name="api_settings"),
    path("api/settings/shift-date/", views.api_shift_date, name="api_shift_date"),
    path("api/settings/toggle-dry-run/", views.api_toggle_dry_run, name="api_toggle_dry_run"),
    path("api/settings/vault-folder/", views.api_vault_folder, name="api_vault_folder"),
    path("api/settings/browse-vault-folder/", views.api_browse_vault_folder, name="api_browse_vault_folder"),
    path("api/settings/browse-path/", views.api_browse_path, name="api_browse_path"),
    path("api/updates/check/", views.api_check_updates, name="api_check_updates"),
    path("api/updates/apply/", views.api_apply_update, name="api_apply_update"),
    path("media/<path:path>", views.serve_media, name="serve_media"),

    # File Ingestion & Batches REST APIs
    path("api/upload/", views.api_upload_photos, name="api_upload_photos"),
    path("api/batches/", views.api_batches_list, name="api_batches_list"),
    path("api/batches/<str:batch_id>/", views.api_batch_detail, name="api_batch_detail"),
    path("api/batches/<str:batch_id>/candidates/", views.api_batch_candidates, name="api_batch_candidates"),
    path("api/images/", views.api_images_list, name="api_images_list"),
    path("api/images/<str:image_id>/replace/", views.api_replace_batch_image, name="api_replace_batch_image"),

    # History & Audit Trail REST API
    path("api/history/", views.api_history_list, name="api_history_list"),

    # Wireless Mobile Companion & Direct Ingestion APIs
    path("mobile/", views_mobile.mobile_companion_view, name="mobile_companion"),
    path("api/mobile/ping/", views_mobile.api_mobile_ping, name="api_mobile_ping"),
    path("api/mobile/disconnect/", views_mobile.api_mobile_disconnect, name="api_mobile_disconnect"),
    path("api/mobile/new-batch/", views_mobile.api_mobile_new_batch, name="api_mobile_new_batch"),
    path("api/mobile/status/", views_mobile.api_mobile_status, name="api_mobile_status"),
    path("api/mobile/upload/", views_mobile.api_mobile_upload, name="api_mobile_upload"),
    path("api/mobile/uturn/session_status/", views_mobile.api_mobile_uturn_status, name="api_mobile_uturn_status"),
    path("api/mobile/uturn/abort_session/", views_mobile.api_mobile_uturn_abort, name="api_mobile_uturn_abort"),
    path("api/mobile/uturn/undo_snap/", views_mobile.api_mobile_uturn_undo_snap, name="api_mobile_uturn_undo_snap"),
    path("api/mobile/uturn/finish_batch/", views_mobile.api_mobile_uturn_finish, name="api_mobile_uturn_finish"),
    path("api/network/info/", views_mobile.api_network_info, name="api_network_info"),

    # Stock Monitoring & Daily Plate Reconciliation APIs
    path("api/stock/reconciliation/", views.api_stock_reconciliation, name="api_stock_reconciliation"),
    path("api/stock/shift/dates/", views.api_stock_shift_dates, name="api_stock_shift_dates"),
    path("api/stock/shift/details/", views.api_stock_shift_details, name="api_stock_shift_details"),
    path("api/stock/shift/reconcile/", views.api_stock_shift_reconcile, name="api_stock_shift_reconcile"),
    path("api/stock/dispatch/", views.api_stock_dispatch, name="api_stock_dispatch"),
    path("api/stock/delivery/", views.api_stock_delivery, name="api_stock_delivery"),
    path("api/stock/delivery/<int:delivery_id>/", views.api_stock_delivery_detail, name="api_stock_delivery_detail"),
    path("api/stock/delivery/upload-note/", views.api_stock_upload_delivery_note, name="api_stock_upload_delivery_note"),
    path("api/stock/transfer/", views.api_stock_bond_transfer, name="api_stock_bond_transfer"),
    path("api/stock/scheduled/", views.api_stock_scheduled, name="api_stock_scheduled"),
    path("api/stock/return/", views.api_stock_return, name="api_stock_return"),
    path("api/stock/opening/", views.api_stock_opening, name="api_stock_opening"),
    path("api/stock/physical/", views.api_stock_physical_count, name="api_stock_physical_count"),
    path("api/stock/export/", views.api_stock_export_csv, name="api_stock_export_csv"),
    path("api/stock/export/category/<str:category>/", views.api_stock_export_category_csv, name="api_stock_export_category_csv"),
    path("api/stock/delivery-notes/", views.api_stock_delivery_notes, name="api_stock_delivery_notes"),
    path("api/stock/mvr-docket/", views.api_stock_mvr_docket, name="api_stock_mvr_docket"),
    path("api/stock/unallocated/", views.api_stock_unallocated, name="api_stock_unallocated"),
    path("api/stock/blocked-plates/", views.api_stock_blocked_plates, name="api_stock_blocked_plates"),
    path("api/stock/verify-batch/", views.api_stock_verify_batch, name="api_stock_verify_batch"),
    path("api/stock/kits/sync/", views.api_stock_kits_sync, name="api_stock_kits_sync"),
    path("api/stock/kits/readiness/", views.api_stock_kits_readiness, name="api_stock_kits_readiness"),
    path("api/stock/dispatch/clear/", views.api_stock_dispatch_clear, name="api_stock_dispatch_clear"),
    path("api/stock/inspect/", views.api_stock_inspect, name="api_stock_inspect"),
    path("api/stock/audit/", views.api_stock_audit, name="api_stock_audit"),
    path("api/stock/previous-closing/", views.api_stock_previous_closing, name="api_stock_previous_closing"),
    path("api/stock/export/unregistered/", views.api_stock_export_unregistered_csv, name="api_stock_export_unregistered_csv"),
    path("api/stock/ledger/entry/", views.api_stock_ledger_entry, name="api_stock_ledger_entry"),
    path("api/stock/report/email/", views.api_stock_report_email, name="api_stock_report_email"),
    # URL aliases for web UI compatibility
    path("api/stock/bond_transfer/", views.api_stock_bond_transfer, name="api_stock_bond_transfer_alias"),
    path("api/stock/physical_count/", views.api_stock_physical_count, name="api_stock_physical_count_alias"),
    path("api/stock/export/csv/", views.api_stock_export_csv, name="api_stock_export_csv_alias"),
]


