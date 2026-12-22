"""
Thread-safe background pipeline runner for the Web Operator UI.

Runs long-running commands (e.g. process_vision, associate_pairs, fetch_itms_orders)
in background threads while allowing web clients to poll progress, status, and activity logs.
"""
import io
import logging
import threading
from datetime import datetime
from typing import Any, Dict, List, Optional

from django.core.management import call_command

logger = logging.getLogger(__name__)


class _InMemoryLogStream(io.StringIO):
    """Captures stream output and appends to runner logs in real-time."""

    def __init__(self, callback):
        super().__init__()
        self.callback = callback

    def write(self, s: str):
        super().write(s)
        stripped = s.strip()
        if stripped:
            for line in stripped.splitlines():
                if line.strip():
                    self.callback(line.strip())
        return len(s)


def _python_executable() -> str:
    """The project's interpreter (a Windows service's sys.executable may be pythonservice.exe)."""
    import sys
    from pathlib import Path
    from django.conf import settings

    base = Path(settings.BASE_DIR)
    for cand in (base / ".venv" / "Scripts" / "python.exe", base / ".venv" / "bin" / "python"):
        if cand.is_file():
            return str(cand)
    exe = Path(sys.executable)
    if exe.name.lower().startswith("pythonservice"):
        alt = exe.with_name("python.exe")
        if alt.is_file():
            return str(alt)
    return sys.executable


def _use_subprocess() -> bool:
    from django.conf import settings
    from core.services import config_service

    if getattr(settings, "IS_TESTING", False):
        return False
    import os
    if os.environ.get("CLOSE_WORKER_PROCESS") == "1":
        return False   # the background worker reads plates itself: models stay loaded between jobs
    return bool(config_service.get_setting("vision.pipeline_in_subprocess", True))


def run_management_command(args, out_stream, err_stream) -> None:
    """
    Runs a heavy management command (vision / pairing). By default in a separate process with lowered CPU
    priority, so YOLO / OCR never hold the web server's GIL: the web UI and phone uploads stay responsive.
    Output lines stream into the runner log as before. Raises RuntimeError when the command fails.
    """
    if not _use_subprocess():
        call_command(*args, stdout=out_stream, stderr=err_stream)
        return

    import os
    import subprocess
    import sys
    from django.conf import settings

    env = dict(os.environ, PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8")
    kwargs = {}
    if sys.platform == "win32":
        BELOW_NORMAL_PRIORITY_CLASS, CREATE_NO_WINDOW = 0x00004000, 0x08000000
        kwargs["creationflags"] = BELOW_NORMAL_PRIORITY_CLASS | CREATE_NO_WINDOW
    else:
        kwargs["preexec_fn"] = lambda: os.nice(10)
    cmd = [_python_executable(), str(Path_(settings.BASE_DIR) / "manage.py"), *args]
    proc = subprocess.Popen(cmd, cwd=str(settings.BASE_DIR), env=env, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace", **kwargs)
    tail = []
    assert proc.stdout is not None
    for line in proc.stdout:
        line = line.rstrip()
        if line:
            out_stream.write(line + "\n")
            tail = (tail + [line])[-5:]
    code = proc.wait()
    if code != 0:
        err_stream.write(f"{args[0]} exited with code {code}\n")
        raise RuntimeError(f"{args[0]} failed (exit {code}): {tail[-1] if tail else 'no output'}")


def Path_(p):
    from pathlib import Path
    return Path(p)


class PipelineRunner:
    """Manages background task execution for the web dashboard."""

    def __init__(self):
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        # Batches asked for while the reader was busy: read next, in order, never dropped.
        # (task_type, batch_id, light) -> None; dict keeps order and drops duplicates.
        self._pending: Dict[tuple, None] = {}
        self._status: Dict[str, Any] = {
            "running": False,
            "task_type": "",
            "batch_id": None,
            "queued": 0,
            "stage": "IDLE",
            "progress_pct": 0,
            "message": "System ready.",
            "started_at": None,
            "completed_at": None,
            "success": True,
            "logs": [],
        }

    def get_status(self) -> Dict[str, Any]:
        with self._lock:
            return dict(self._status)

    def _append_log(self, message: str, level: str = "INFO"):
        with self._lock:
            entry = {
                "time": datetime.now().strftime("%H:%M:%S"),
                "level": level,
                "text": message,
            }
            self._status["logs"].append(entry)
            # Keep last 150 log entries
            if len(self._status["logs"]) > 150:
                self._status["logs"] = self._status["logs"][-150:]
            stage = self._status.get("stage")
            batch_id = self._status.get("batch_id")

        try:
            import logging as _py_logging
            from core.services import app_logging
            lvl_map = {
                "ERROR": _py_logging.ERROR,
                "WARNING": _py_logging.WARNING,
                "START": _py_logging.INFO,
                "SUCCESS": _py_logging.INFO,
                "VISION": _py_logging.INFO,
                "MATCHER": _py_logging.INFO,
                "SYNC": _py_logging.INFO,
            }
            py_lvl = lvl_map.get(str(level).upper(), _py_logging.INFO)
            app_logging.event("PIPELINE", message, level=py_lvl, stage=stage, batch=batch_id)
        except Exception:
            pass

    def start_pipeline(self, task_type: str = "full_pipeline", batch_id: Optional[str] = None,
                       user_id: Optional[int] = None) -> bool:
        """Starts a background pipeline task if not already running."""
        with self._lock:
            if self._status["running"]:
                return False
            self._begin(task_type, batch_id)
            self._status["user_id"] = user_id
        self._launch(task_type, batch_id, light=False)
        return True

    def request_batch(self, batch_id: str, task_type: str = "vision", light: bool = True) -> str:
        """Reads this batch now, or right after the current job if the reader is busy.
        Returns "started" or "queued". `light` skips re-reading photos already marked for review."""
        key = (task_type, batch_id, light)
        with self._lock:
            if self._status["running"]:
                self._pending[key] = None
                self._status["queued"] = len(self._pending)
                return "queued"
            self._begin(task_type, batch_id)
        self._launch(task_type, batch_id, light=light)
        return "started"

    def is_waiting(self, batch_id: str) -> bool:
        with self._lock:
            running_it = self._status["running"] and self._status.get("batch_id") == batch_id
            return running_it or any(k[1] == batch_id for k in self._pending)

    def _begin(self, task_type: str, batch_id: Optional[str]) -> None:
        """Marks a job as running (caller holds the lock)."""
        self._status = {
            "running": True,
            "task_type": task_type,
            "batch_id": batch_id,
            "queued": len(self._pending),
            "stage": "INITIALIZING",
            "progress_pct": 5,
            "message": f"Starting {task_type}...",
            "started_at": datetime.now().isoformat(),
            "completed_at": None,
            "success": True,
            "logs": [],
        }

    def _launch(self, task_type: str, batch_id: Optional[str], light: bool) -> None:
        self._append_log(f"Initiated {task_type} in background...", "START")
        self._thread = threading.Thread(target=self._run_jobs, args=(task_type, batch_id, light), daemon=True)
        self._thread.start()

    def _run_jobs(self, task_type: str, batch_id: Optional[str], light: bool) -> None:
        """Runs this job, then every job queued meanwhile, without letting `running` drop in between."""
        from django.db import close_old_connections
        from core.services import app_logging
        while True:
            close_old_connections()
            tokens = app_logging.set_log_context(req_id=f"job:{batch_id or task_type}")
            try:
                self._run_worker(task_type, batch_id, light=light)
            finally:
                app_logging.reset_log_context(tokens)
                close_old_connections()
            with self._lock:
                if not self._pending:
                    self._status["queued"] = 0
                    return
                (task_type, batch_id, light) = next(iter(self._pending))
                del self._pending[(task_type, batch_id, light)]
                self._begin(task_type, batch_id)
            self._append_log(f"Reading queued batch {batch_id}...", "START")

    def _run_worker(self, task_type: str, batch_id: Optional[str] = None, light: bool = False):
        """Worker thread executing management commands."""
        def _handle_log_line(msg: str, level: str = "INFO"):
            self._append_log(msg, level)
            if "Phase 1:" in msg:
                with self._lock:
                    self._status["stage"] = "PRE_PAIRING"
                    self._status["message"] = "Phase 1: Establishing physical pairs..."
            elif "Phase 2:" in msg:
                with self._lock:
                    self._status["stage"] = "JOINT_VISION"
                    self._status["message"] = "Phase 2: Running Dual-Stream Joint Vision..."
            elif "Phase 3:" in msg:
                with self._lock:
                    self._status["stage"] = "SINGLE_VISION"
                    self._status["message"] = "Phase 3: Running Single-Stream OCR..."

        out_stream = _InMemoryLogStream(lambda msg: _handle_log_line(msg, "INFO"))
        err_stream = _InMemoryLogStream(lambda msg: _handle_log_line(msg, "ERROR"))

        try:
            if task_type in ("full_pipeline", "vision"):
                with self._lock:
                    self._status["stage"] = "PRE_PAIRING"
                    self._status["progress_pct"] = 25
                    self._status["message"] = "Starting Vision Pipeline..."

                self._append_log("Executing vision detection & OCR pipeline...", "VISION")
                vision_args = ["process_vision", "--save-crops", "--reprocess-failed"]
                if not light:
                    vision_args.append("--include-needs-review")
                if batch_id:
                    vision_args.append(f"--batch={batch_id}")

                run_management_command(vision_args, out_stream, err_stream)

            if task_type in ("full_pipeline", "matcher"):
                with self._lock:
                    self._status["stage"] = "ORDER_MATCHING"
                    self._status["progress_pct"] = 70
                    self._status["message"] = "Running pair association and order matching..."

                self._append_log("Running pair association and order matching...", "MATCHER")
                run_management_command(["associate_pairs"], out_stream, err_stream)

            if task_type == "sync_orders":
                with self._lock:
                    self._status["stage"] = "ORDER_SYNC"
                    self._status["progress_pct"] = 30
                    self._status["message"] = "Syncing active orders and shift archive from ITMS..."

                self._append_log("Starting unified shift synchronization (active queue + shift archive)...", "SYNC")
                try:
                    from core.services.order_sync import OrderSyncService
                    from core.services.itms_web_client import background_sync_clients, get_web_client
                    with self._lock:
                        uid = self._status.get("user_id")
                    user = None
                    if uid:
                        from django.contrib.auth.models import User
                        user = User.objects.filter(pk=uid).first()
                    # The person who pressed sync uses their own ITMS session; otherwise every account.
                    clients = [get_web_client(user=user)] if user is not None else background_sync_clients()
                    res = {"message": "No connected ITMS account to sync with."}
                    for client in clients:
                        res = OrderSyncService(client=client).sync_shift_scoped(force=True)
                    self._append_log(res.get("message", "Shift synchronization complete."), "SUCCESS")
                except Exception as sync_err:
                    self._append_log(f"Live sync note ({sync_err}), checking local orders...", "WARNING")

            with self._lock:
                self._status["running"] = bool(self._pending)   # a queued job follows at once
                self._status["stage"] = "COMPLETED"
                self._status["progress_pct"] = 100
                self._status["message"] = f"{task_type.replace('_', ' ').title()} finished successfully."
                self._status["completed_at"] = datetime.now().isoformat()
                self._status["success"] = True

            self._append_log("Background task finished successfully.", "SUCCESS")

        except Exception as exc:
            logger.error("Pipeline runner error: %s", exc, exc_info=True)
            with self._lock:
                self._status["running"] = bool(self._pending)   # a queued job follows at once
                self._status["stage"] = "FAILED"
                self._status["progress_pct"] = 100
                self._status["message"] = f"Error: {exc}"
                self._status["completed_at"] = datetime.now().isoformat()
                self._status["success"] = False

            self._append_log(f"Execution failed: {exc}", "ERROR")

        finally:
            try:
                from django.db import connection
                connection.close()
            except Exception:
                pass


class DbPipelineRunner:
    """Same interface as PipelineRunner, for the separate background worker: jobs are VisionJob rows
    (they survive restarts), the worker runs them (`run_next_job`), and status is read from the rows."""

    ACTIVE = ("QUEUED", "RUNNING")

    @staticmethod
    def _jobs():
        from core.models import VisionJob
        return VisionJob.objects

    def request_batch(self, batch_id: str, task_type: str = "vision", light: bool = True) -> str:
        jobs = self._jobs()
        busy = jobs.filter(status__in=self.ACTIVE).exists()
        if not jobs.filter(status="QUEUED", task_type=task_type, batch_id=batch_id, light=light).exists():
            jobs.create(task_type=task_type, batch_id=batch_id, light=light)
        return "queued" if busy else "started"

    def start_pipeline(self, task_type: str = "full_pipeline", batch_id: Optional[str] = None,
                       user_id: Optional[int] = None) -> bool:
        jobs = self._jobs()
        if jobs.filter(status__in=self.ACTIVE).exists():
            return False
        jobs.create(task_type=task_type, batch_id=batch_id or "", user_id=user_id)
        return True

    def is_waiting(self, batch_id: str) -> bool:
        return self._jobs().filter(status__in=self.ACTIVE, batch_id=batch_id).exists()

    def get_status(self) -> Dict[str, Any]:
        jobs = self._jobs()
        queued = jobs.filter(status="QUEUED").count()
        job = jobs.filter(status="RUNNING").first() or jobs.filter(status="QUEUED").first()             or jobs.exclude(status__in=self.ACTIVE).order_by("-finished_at", "-id").first()
        if job is None:
            return {"running": False, "task_type": "", "batch_id": None, "queued": 0, "stage": "IDLE",
                    "progress_pct": 0, "message": "System ready.", "started_at": None, "completed_at": None,
                    "success": True, "logs": []}
        active = job.status in self.ACTIVE
        return {
            "running": active, "task_type": job.task_type, "batch_id": job.batch_id or None,
            "queued": queued, "user_id": job.user_id,
            "stage": job.stage or ("INITIALIZING" if active else ("COMPLETED" if job.success else "FAILED")),
            "progress_pct": job.progress_pct, "message": job.message or ("Waiting for the plate reader..." if job.status == "QUEUED" else ""),
            "started_at": job.started_at.isoformat() if job.started_at else None,
            "completed_at": job.finished_at.isoformat() if job.finished_at else None,
            "success": job.success, "logs": list(job.logs or [])[-150:],
        }


def requeue_interrupted_jobs() -> int:
    """Worker start: a job left RUNNING by a crash or restart goes back to the queue."""
    from core.models import VisionJob
    return VisionJob.objects.filter(status="RUNNING").update(status="QUEUED", stage="", progress_pct=0)


def run_next_job() -> bool:
    """Worker: claims the oldest queued job and runs it here. Returns False when the queue is empty."""
    from django.utils import timezone
    from core.models import VisionJob
    job = VisionJob.objects.filter(status="QUEUED").order_by("created_at", "id").first()
    if job is None:
        return False
    if not VisionJob.objects.filter(pk=job.pk, status="QUEUED").update(status="RUNNING", started_at=timezone.now()):
        return True   # another worker took it
    local = PipelineRunner()
    with local._lock:
        local._begin(job.task_type, job.batch_id or None)
        local._status["user_id"] = job.user_id
    done = threading.Event()

    def _mirror():
        while not done.wait(1.0):
            _save_job_status(job.pk, local.get_status(), final=False)
    mirror = threading.Thread(target=_mirror, daemon=True, name="CLOSE-JobStatus")
    mirror.start()
    try:
        from core.services import app_logging
        tokens = app_logging.set_log_context(req_id=f"job:{job.batch_id or job.task_type}")
        try:
            local._run_worker(job.task_type, job.batch_id or None, light=job.light)
        finally:
            app_logging.reset_log_context(tokens)
    finally:
        done.set()
        mirror.join(timeout=5)
        _save_job_status(job.pk, local.get_status(), final=True)
    return True


def _save_job_status(job_id: int, st: Dict[str, Any], final: bool) -> None:
    from django.utils import timezone
    from core.models import VisionJob
    fields = {"stage": str(st.get("stage") or "")[:32], "progress_pct": int(st.get("progress_pct") or 0),
              "message": str(st.get("message") or "")[:500], "logs": list(st.get("logs") or [])[-150:],
              "success": bool(st.get("success", True))}
    if final:
        fields.update(status="DONE" if fields["success"] else "FAILED", finished_at=timezone.now())
    try:
        VisionJob.objects.filter(pk=job_id).update(**fields)
    except Exception as exc:
        logger.warning("Could not save plate job %s status: %s", job_id, exc)


def _make_runner():
    from core.services import background
    return DbPipelineRunner() if background.external() else PipelineRunner()


# Global singleton instance (in-process on laptops; a queue for the separate worker on the server)
runner = _make_runner()
