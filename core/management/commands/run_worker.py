"""The background worker: sync daemons and the plate reader, in their own process.

Run by systemd (deploy/linux/itms-worker.service) on the server with CLOSE_BACKGROUND_WORKER=external.
- Starts the order, kit and outbox daemons (and the photo sweep inside the outbox daemon).
- Reads plates from the VisionJob queue one job at a time, in this process, so the detector and OCR
  models are loaded once and stay loaded (no new process per batch).
- Every few seconds publishes daemon status and runs requests queued by the web side.
A job left running by a crash or restart goes back to the queue on start.
"""
from __future__ import annotations

import logging
import os
import signal
import threading
import time

from django.core.management.base import BaseCommand

logger = logging.getLogger(__name__)

POLL_SECONDS = 1.0
PUBLISH_SECONDS = 5.0


class Command(BaseCommand):
    help = "Runs the CLOSE background worker (ITMS sync daemons and the plate reader)."

    def add_arguments(self, parser):
        parser.add_argument("--no-daemons", action="store_true", help="Only read plates (no ITMS sync daemons).")
        parser.add_argument("--once", action="store_true", help="Run queued plate jobs, then exit (tests).")

    def handle(self, *args, **options):
        os.environ["CLOSE_WORKER_PROCESS"] = "1"
        from core.services import background
        from core.services import pipeline_runner as pr

        stop = threading.Event()

        def _stop(*_):
            stop.set()
        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                signal.signal(sig, _stop)
            except (ValueError, OSError):
                pass   # not the main thread (tests)

        requeued = pr.requeue_interrupted_jobs()
        if requeued:
            self.stdout.write(f"Re-queued {requeued} plate job(s) interrupted by the last stop.")

        if not options["no_daemons"] and not options["once"]:
            from core.services import config_service
            for name in background.DAEMONS:
                if name != "outbox" and not config_service.get_setting("sync.auto_sync_enabled", True):
                    continue
                try:
                    background._daemon(name).start()
                    self.stdout.write(f"Started {name}.")
                except Exception as exc:
                    logger.warning("Could not start %s: %s", name, exc)

            def _publisher():
                from django.db import close_old_connections
                while not stop.wait(PUBLISH_SECONDS):
                    try:
                        close_old_connections()
                        background.publish_and_run_pending()
                    except Exception as exc:
                        logger.warning("Background status publish failed: %s", exc)
            threading.Thread(target=_publisher, name="CLOSE-WorkerPublish", daemon=True).start()

        self.stdout.write("Plate reader waiting for jobs.")
        from django.db import close_old_connections
        while not stop.is_set():
            close_old_connections()
            ran = pr.run_next_job()
            if options["once"] and not ran:
                break
            if not ran:
                stop.wait(POLL_SECONDS)
        self.stdout.write("Worker stopped.")
