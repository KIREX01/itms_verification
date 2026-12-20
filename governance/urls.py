from django.urls import path

from governance import device_views, install_views, views

app_name = "governance"

urlpatterns = [
    path("api/me/capabilities/", views.api_me_capabilities, name="api_me_capabilities"),
    path("api/me/profile/", views.api_me_profile, name="api_me_profile"),
    path("api/team/", views.api_team, name="api_team"),
    path("api/me/device-info/", views.api_me_device_info, name="api_me_device_info"),
    path("api/support/status/", views.api_support_status, name="api_support_status"),
    path("api/support/stop/", views.api_support_stop, name="api_support_stop"),
    path("install/", install_views.install_view, name="install"),
    path("device/", device_views.device_access_view, name="device_access"),
]
