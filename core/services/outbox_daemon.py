"""Background sender for the offline outbox on the web server.

When the network drops during a submission, the pair is parked as OFFLINE_OUTBOX. The terminal app
(TUI) resent those on its heartbeat, but the web server had no sender, so parked installs waited
forever. This daemon runs in the web process (started from itms_project/wsgi.py and run_web) and,
every `outbox.auto_sync_interval_seconds`, sends parked installs once ITMS is reachable again.

Safe to run in several processes at once: each pair is claimed with a single UPDATE
(submission_worker.claim_outbox_pair), and submissions still go one at a time through the
cross-process submission lock.
"""
from __future__ import annotations

import logging
import threading
from typing import Any, Dict, Optional

from django.utils import timezone

logger = logging.getLogger(__name__)

DEFAULT_INTERVAL_SECONDS = 15
MIN_INTERVAL_SECONDS = 10



# batch_id -> when the sweep last queued it (a batch that keeps failing is retried every 10 minutes,
# not every tick).
_SWEPT: Dict[str, float] = {}
UNREAD_AFTER_SECONDS = 120
RESWEEP_SECONDS = 600


def sweep_unread_photos() -> list:
    """Queues every batch with photos still unread 2 minutes after upload (last 24 hours)."""
    import time
    from datetime import timedelta

    from core.models import EvidenceImage
    from core.services.account_scope import unscoped
    from core.services.pipeline_runner import runner

    now = timezone.now()
    with unscoped():
        batch_ids = list(
            EvidenceImage.objects.filter(
                status=EvidenceImage.Status.NEW,
                ingested_at__lt=now - timedelta(seconds=UNREAD_AFTER_SECONDS),
                ingested_at__gte=now - timedelta(hours=24),
                batch__isnull=False,
            ).values_list("batch__batch_id", flat=True).distinct()[:20]
        )
    queued, mono = [], time.monotonic()
    for batch_id in batch_ids:
        if runner.is_waiting(batch_id) or mono - _SWEPT.get(batch_id, -1e9) < RESWEEP_SECONDS:
            continue
        _SWEPT[batch_id] = mono
        runner.request_batch(batch_id, "full_pipeline", light=True)
        queued.append(batch_id)
    return queued

class OfflineOutboxDaemon:
    _instance: Optional["OfflineOutboxDaemon"] = None
    _instance_lock = threading.Lock()

    def __init__(self) -> None:
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._tick_lock = threading.Lock()
        self.last_result = ""
        self.last_run = None

    @classmethod
    def get_instance(cls) -> "OfflineOutboxDaemon":
        with cls._instance_lock:
            if cls._instance is None:
                cls._instance = cls()
            return cls._instance

    # ------------------------------------------------------------------ settings
    @staticmethod
    def interval_seconds() -> int:
        try:
            from core.services import config_service
            raw = int(config_service.get_setting("outbox.auto_sync_interval_seconds", DEFAULT_INTERVAL_SECONDS)
                      or DEFAULT_INTERVAL_SECONDS)
        except Exception:
            raw = DEFAULT_INTERVAL_SECONDS
        return max(MIN_INTERVAL_SECONDS, raw)

    # ------------------------------------------------------------------ one pass
    def tick(self) -> str:
        """One pass. Returns a short word for what happened (also kept as last_result)."""
        if not self._tick_lock.acquire(blocking=False):
            return "busy"
        from django.db import InterfaceError, OperationalError, close_old_connections, connection

        try:
            close_old_connections()
            try:
                result = self._tick()
            except (InterfaceError, OperationalError):
                # Re-establish a closed/stale PostgreSQL connection cleanly and retry once.
                connection.close()
                result = self._tick()
        except Exception as exc:  # never let the loop die
            logger.warning("Offline outbox sender failed: %s", exc)
            try:
                from core.services import app_logging
                app_logging.event("OUTBOX", f"Outbox tick failed: {exc}", level=logging.ERROR, exc_info=True)
            except Exception:
                pass
            result = f"error: {exc}"[:200]
        finally:
            close_old_connections()
            self._tick_lock.release()
        self.last_result, self.last_run = result, timezone.now()
        return result

    def _tick(self) -> str:
        from core.models import VehicleInstallationPair
        from core.services import config_service
        from core.services.submission_lock import is_submission_active

        try:  # queued emails (Resend was down): independent of the ITMS outbox below
            from core.services.email_service import flush_email_outbox
            emailed = flush_email_outbox()
            if emailed["sent"] or emailed["gave_up"]:
                logger.info("Email queue: sent %d, gave up %d.", emailed["sent"], emailed["gave_up"])
        except Exception as exc:
            logger.warning("Email queue flush failed: %s", exc)

        try:  # photos nobody read (server restarted mid-queue, a trigger lost): read them now
            queued = sweep_unread_photos()
            if queued:
                logger.info("Plate reader: queued %d batch(es) with unread photos.", len(queued))
                from core.services import app_logging
                app_logging.event("OUTBOX", "Swept unread photos for plate reader", batches=",".join(queued))
        except Exception as exc:
            logger.warning("Unread-photo sweep failed: %s", exc)

        try:
            from governance.services import switches
            outbox_on = bool(switches.is_on("outbox.enabled"))
        except Exception:
            outbox_on = bool(config_service.get_setting("outbox.enabled", True))
        if not outbox_on:
            return "off"
        if not config_service.is_itms_enabled():
            return "itms paused"
        if not VehicleInstallationPair.objects.filter(
            verification_status=VehicleInstallationPair.VerificationStatus.OFFLINE_OUTBOX
        ).exists():
            return "empty"
        if is_submission_active()[0]:
            return "waiting for a submission to finish"

        from core.services.itms_web_client import get_web_client
        probe = get_web_client().test_connection(max_age_seconds=self.interval_seconds())
        if not probe.get("success"):
            from core.services import app_logging
            app_logging.event("OUTBOX", "ITMS unreachable during outbox drain", level=logging.WARNING)
            return "itms unreachable"

        from core.services.submission_worker import drain_offline_outbox
        outcomes = drain_offline_outbox(
            backend="web",
            dry_run=config_service.is_dry_run_mode(True),
            submit_step3=config_service.get_setting("submission.submit_step3", True),
        )
        sent = sum(1 for o in outcomes if o.success)
        if outcomes:
            logger.info("Offline outbox: sent %d of %d queued installs.", sent, len(outcomes))
            from core.services import app_logging
            app_logging.event("OUTBOX", "Drained offline outbox", sent=sent, total=len(outcomes))
        return f"sent {sent} of {len(outcomes)}"

    # ------------------------------------------------------------------ thread
    def _loop(self) -> None:
        from django.db import close_old_connections

        while not self._stop.wait(self.interval_seconds()):
            close_old_connections()
            try:
                self.tick()
            finally:
                close_old_connections()

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="CLOSE-OfflineOutbox", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def status(self) -> Dict[str, Any]:
        return {
            "running": bool(self._thread and self._thread.is_alive() and not self._stop.is_set()),
            "interval_seconds": self.interval_seconds(),
            "last_result": self.last_result,
            "last_run": self.last_run.isoformat() if self.last_run else None,
        }
