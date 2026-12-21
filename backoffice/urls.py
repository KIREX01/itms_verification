from django.urls import path

from backoffice import sync_api, twofa_views, views

app_name = "backoffice"

urlpatterns = [
    path("", views.overview, name="overview"),
    path("access/", views.access_list, name="access_list"),
    path("access/<int:pk>/", views.access_detail, name="access_detail"),
    path("people/", views.people_list, name="people_list"),
    path("people/<int:pk>/", views.person_detail, name="person_detail"),
    path("people/<int:pk>/support/", views.support_start, name="support_start"),
    path("support/", views.support_hub, name="support_hub"),
    path("support/stop/", views.support_stop, name="support_stop"),
    path("api/people/<int:pk>/triage/", views.api_person_triage, name="api_person_triage"),
    path("bonds/", views.bonds, name="bonds"),
    path("controls/", views.controls, name="controls"),
    path("devices/", views.devices, name="devices"),
    path("reports/", views.reports, name="reports"),
    path("reports/monthly.csv", views.reports_monthly_csv, name="reports_monthly_csv"),
    path("audit/", views.audit_log, name="audit"),
    path("technical/", views.technical, name="technical"),
    path("api/server/health/", views.api_server_health, name="api_server_health"),
    path("api/server/logs/", views.api_server_logs, name="api_server_logs"),
    path("photos/", views.photos, name="photos"),
    path("installs/", views.installs, name="installs"),
    path("services/", views.services, name="services"),
    path("signins/", views.signins, name="signins"),
    path("roles/", views.roles, name="roles"),
    path("2fa/", twofa_views.twofa_verify, name="twofa_verify"),
    path("2fa/setup/", twofa_views.twofa_setup, name="twofa_setup"),
    # Machine-to-machine policy sync (HMAC-authenticated; central server only)
    path("api/v1/installs/enroll/", sync_api.install_enroll, name="install_enroll"),
    path("api/v1/installs/heartbeat/", sync_api.install_heartbeat, name="install_heartbeat"),
    path("api/v1/installs/manifest/", sync_api.release_manifest, name="release_manifest"),
    path("api/v1/installs/script/<str:code>/<str:filename>", sync_api.installer_script, name="installer_script"),
]
