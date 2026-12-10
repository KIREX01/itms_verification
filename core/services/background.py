"""Where background work runs, and how the web side talks to it.

Default (laptops, and the server until it is switched): the sync daemons and the plate reader run inside
the web process, exactly as before.

Separate worker (server, CLOSE_BACKGROUND_WORKER=external on both services): `manage.py run_worker`
(systemd itms-worker.service) runs the order / kit / outbox daemons and the plate reader. The web
process only queues and reads:
- plate reading: VisionJob rows (see pipeline_runner.DbPipelineRunner), so a restart loses nothing;
- daemon status: published by the worker into BackgroundServiceState every few seconds;
- "sync now" and similar: queued on BackgroundServiceState.pending and run by the worker.
So a heavy sync or model load never competes with page requests, and the models stay loaded.
"""
from __future__ import annotations

import logging
import os
from typing import Any, Dict

logger = logging.getLogger(__name__)

# name -> (module, class) of the daemons the worker owns
DAEMONS = {
    "order_sync": ("core.services.order_sync", "ShiftOrderSyncDaemon"),
    "kit_sync": ("core.services.kit_provisioning_service", "MorningKitSyncDaemon"),
    "outbox": ("core.services.outbox_daemon", "OfflineOutboxDaemon"),
}
# Actions the web side may ask a daemon to run (anything else is refused).
ALLOWED_ACTIONS = {
    "order_sync": {"trigger_sync", "notify_day_orders_detected", "start", "stop"},
    "kit_sync": {"trigger_sync", "start", "stop"},
    "outbox": {"tick", "start", "stop"},
}
HEARTBEAT_STALE_SECONDS = 60


def external() -> bool:
    """True when a separate worker process runs the background work."""
    return os.environ.get("CLOSE_BACKGROUND_WORKER", "").strip().lower() == "external"


def is_worker_process() -> bool:
    return os.environ.get("CLOSE_WORKER_PROCESS", "") == "1"


def _daemon(name: str):
    import importlib
    module, cls = DAEMONS[name]
    return getattr(importlib.import_module(module), cls).get_instance()


def _local_status(name: str) -> Dict[str, Any]:
    d = _daemon(name)
    return d.status() if name == "outbox" else d.get_status()


def daemon_status(name: str) -> Dict[str, Any]:
    """The daemon's own status dict (same keys either way). With a separate worker it is the worker's
    last published status; if the worker stopped publishing, it says so."""
    if not external() or is_worker_process():
        return _local_status(name)
    from django.utils import timezone
    from core.models import BackgroundServiceState
    row = BackgroundServiceState.objects.filter(name=name).first()
    if row is None or not row.status:   # no row, or only a queued request: the worker never reported
        return {"is_running": False, "running": False,
                "last_result": {"success": False, "error": "The background worker has not started yet."}}
    status = dict(row.status or {})
    age = (timezone.now() - row.updated_at).total_seconds() if row.updated_at else 1e9
    if age > HEARTBEAT_STALE_SECONDS:
        status.update({"is_running": False, "running": False,
                       "last_result": {"success": False,
                                       "error": f"The background worker stopped reporting {int(age)} s ago."}})
    return status


def request(name: str, action: str, *args, **kwargs) -> Any:
    """Asks a daemon to do something now: in-process directly, or queued for the separate worker."""
    if action not in ALLOWED_ACTIONS.get(name, set()):
        raise ValueError(f"Unknown background action {name}.{action}")
    if not external() or is_worker_process():
        return getattr(_daemon(name), action)(*args, **kwargs)
    from django.db import transaction
    from core.models import BackgroundServiceState
    with transaction.atomic():
        row, _ = BackgroundServiceState.objects.select_for_update().get_or_create(name=name)
        pending = list(row.pending or [])
        entry = {"action": action, "args": list(args), "kwargs": kwargs}
        if entry not in pending:
            pending.append(entry)
        row.pending = pending[-20:]
        row.save(update_fields=["pending"])
    return {"success": True, "queued": True, "message": "Requested: the background worker will run it now."}


# ---------------------------------------------------------------- worker side
def publish_and_run_pending() -> None:
    """Worker: publish every daemon's status and run what the web side asked for."""
    from datetime import timedelta
    from django.db import transaction
    from django.utils import timezone
    from core.models import BackgroundServiceState, VisionJob
    try:   # finished plate jobs are kept a week for the record
        VisionJob.objects.filter(status__in=("DONE", "FAILED"),
                                 finished_at__lt=timezone.now() - timedelta(days=7)).delete()
    except Exception as exc:
        logger.debug("Old plate jobs not pruned: %s", exc)
    for name in DAEMONS:
        try:
            with transaction.atomic():
                row, _ = BackgroundServiceState.objects.select_for_update().get_or_create(name=name)
                todo, row.pending = list(row.pending or []), []
                row.status = _jsonable(_local_status(name))
                row.save(update_fields=["pending", "status", "updated_at"])
        except Exception as exc:
            logger.warning("Could not publish %s status: %s", name, exc)
            continue
        for entry in todo:
            action = entry.get("action")
            if action not in ALLOWED_ACTIONS.get(name, set()):
                continue
            # A sync pass takes minutes: run it on its own thread so status keeps being published.
            import threading
            threading.Thread(target=_run_action, args=(name, action, entry), daemon=True,
                             name=f"CLOSE-{name}-{action}").start()


def _run_action(name: str, action: str, entry: dict) -> None:
    from django.db import close_old_connections
    try:
        getattr(_daemon(name), action)(*entry.get("args", []), **entry.get("kwargs", {}))
    except Exception as exc:
        logger.warning("Background %s.%s failed: %s", name, action, exc)
    finally:
        close_old_connections()


def _jsonable(value: Any) -> Any:
    import json
    try:
        return json.loads(json.dumps(value, default=str))
    except Exception:
        return {"note": str(value)[:500]}
