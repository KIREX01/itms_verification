import os

from django.core.wsgi import get_wsgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "itms_project.settings")

application = get_wsgi_application()

from core.services import background as _background  # noqa: E402

# With a separate worker (CLOSE_BACKGROUND_WORKER=external, deploy/linux/itms-worker.service) the
# sync daemons and the plate reader run there; this process only serves pages and queues work.
if not _background.external():
    try:
        from core.services import config_service
        if config_service.get_setting("sync.auto_sync_enabled", True):
            from core.services.order_sync import ShiftOrderSyncDaemon
            from core.services import kit_provisioning_service
            ShiftOrderSyncDaemon.get_instance().start()
            kit_provisioning_service.MorningKitSyncDaemon.get_instance().start()
    except Exception:
        pass

    try:
        # Sends installs that were waiting while the network was down, once ITMS is reachable again.
        from core.services.outbox_daemon import OfflineOutboxDaemon
        OfflineOutboxDaemon.get_instance().start()
    except Exception:
        pass

try:
    from governance.services.policy_sync import start_policy_sync_daemon
    start_policy_sync_daemon()
except Exception:
    pass
