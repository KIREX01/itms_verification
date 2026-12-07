"""
Central server host operations for CLOSE Backoffice.

Replaces routine SSH tasks (checking systemd status, restarting/stopping the web
service, reloading Nginx, viewing disk/RAM/CPU health, and tailing server logs)
with strictly whitelisted, step-up-authenticated operations.
"""
from __future__ import annotations

import logging
import os
import platform
import shutil
import subprocess
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, Dict, List

from django.conf import settings

logger = logging.getLogger(__name__)

# Strictly whitelisted systemd unit names (never interpolated from user input).
MONITORED_UNITS: Dict[str, str] = {
    "itms.service": "CLOSE Copilot Web",
    "nginx.service": "Nginx Reverse Proxy",
    "postgresql.service": "PostgreSQL Database",
}

# Strictly whitelisted host actions -> argv list.
HOST_ACTIONS: Dict[str, Dict[str, Any]] = {
    "restart_web": {
        "label": "Restart web service (itms.service)",
        "argv": ["systemctl", "restart", "itms.service"],
        "delayed": True,
        "requires_maintenance": False,
    },
    "reload_nginx": {
        "label": "Reload Nginx config",
        "argv": ["systemctl", "reload", "nginx.service"],
        "delayed": False,
        "requires_maintenance": False,
    },
    "stop_web": {
        "label": "Stop web service (itms.service)",
        "argv": ["systemctl", "stop", "itms.service"],
        "delayed": True,
        "requires_maintenance": True,
    },
}


def _log_sources() -> Dict[str, Dict[str, Any]]:
    base_dir = Path(settings.BASE_DIR)
    return {
        "web": {"label": "Web service log", "path": base_dir / "media" / "itms_web.log"},
        "app": {"label": "Application log", "path": base_dir / "logs" / "itms.log"},
        "nginx_error": {"label": "Nginx error log", "path": Path("/var/log/nginx/error.log")},
        "deploy": {"label": "Deploy log", "path": Path("/var/log/itms-deploy.log")},
    }


def _run_systemctl(argv: List[str], timeout: int = 5) -> tuple[bool, str]:
    """Run a whitelisted systemctl command without shell interpolation."""
    if os.name != "posix":
        return False, "systemd is only available on Linux hosts."
    if not shutil.which("systemctl"):
        return False, "systemctl binary not found on PATH."
    cmd = list(argv)
    if hasattr(os, "geteuid") and os.geteuid() != 0 and shutil.which("sudo"):
        cmd = ["sudo", "-n"] + cmd
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, shell=False)
        out = (proc.stdout or proc.stderr or "").strip()
        return proc.returncode == 0, out or f"exit={proc.returncode}"
    except Exception as exc:
        return False, str(exc)[:200]


def get_unit_statuses() -> List[Dict[str, Any]]:
    """Return active state for each whitelisted systemd unit."""
    rows: List[Dict[str, Any]] = []
    for unit, label in MONITORED_UNITS.items():
        if os.name != "posix":
            rows.append({"unit": unit, "label": label, "state": "unavailable", "ok": False, "detail": "Non-Linux host"})
            continue
        ok, out = _run_systemctl(["systemctl", "is-active", unit], timeout=3)
        state = (out.splitlines()[0].strip() if out else "unknown")
        rows.append({"unit": unit, "label": label, "state": state, "ok": ok and state == "active", "detail": out})
    return rows


def get_server_health() -> Dict[str, Any]:
    """Collect disk, memory, CPU load, and OS metadata for the central server."""
    base_dir = Path(settings.BASE_DIR)
    usage = shutil.disk_usage(base_dir)
    gb = 1024 ** 3
    disk = {
        "total_gb": round(usage.total / gb, 2),
        "used_gb": round(usage.used / gb, 2),
        "free_gb": round(usage.free / gb, 2),
        "percent_used": round((usage.used / usage.total) * 100.0, 1) if usage.total else 0.0,
    }

    mem: Dict[str, Any] = {"total_mb": None, "available_mb": None, "percent_used": None}
    meminfo = Path("/proc/meminfo")
    if meminfo.is_file():
        try:
            vals: Dict[str, int] = {}
            for line in meminfo.read_text(encoding="utf-8", errors="ignore").splitlines():
                parts = line.split(":")
                if len(parts) == 2:
                    num = parts[1].strip().split()[0]
                    if num.isdigit():
                        vals[parts[0].strip()] = int(num)
            total_kb = vals.get("MemTotal", 0)
            avail_kb = vals.get("MemAvailable", vals.get("MemFree", 0))
            if total_kb > 0:
                mem = {
                    "total_mb": round(total_kb / 1024, 1),
                    "available_mb": round(avail_kb / 1024, 1),
                    "percent_used": round(((total_kb - avail_kb) / total_kb) * 100.0, 1),
                }
        except Exception as exc:
            logger.debug("Failed reading /proc/meminfo: %s", exc)

    load_avg = None
    if hasattr(os, "getloadavg"):
        try:
            load_avg = [round(x, 2) for x in os.getloadavg()]
        except OSError:
            load_avg = None

    return {
        "platform": platform.platform(),
        "pid": os.getpid(),
        "disk": disk,
        "memory": mem,
        "load_avg": load_avg,
        "units": get_unit_statuses(),
    }


def read_log_tail(log_key: str = "web", lines: int = 120) -> Dict[str, Any]:
    """Read the last N lines of a whitelisted server log file."""
    sources = _log_sources()
    if log_key not in sources:
        raise ValueError(f"Unknown log source '{log_key}'.")
    spec = sources[log_key]
    path: Path = spec["path"]
    safe_lines = max(1, min(500, int(lines)))
    if not path.is_file():
        return {"key": log_key, "label": spec["label"], "path": str(path), "exists": False, "lines": []}
    try:
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            tail = list(deque(fh, maxlen=safe_lines))
        return {
            "key": log_key,
            "label": spec["label"],
            "path": str(path),
            "exists": True,
            "lines": [ln.rstrip("\r\n") for ln in tail],
        }
    except PermissionError:
        return {"key": log_key, "label": spec["label"], "path": str(path), "exists": True, "lines": ["[Permission denied reading log file]"]}
    except Exception as exc:
        return {"key": log_key, "label": spec["label"], "path": str(path), "exists": True, "lines": [f"[Error reading log: {exc}]"]}


def list_log_sources() -> List[Dict[str, str]]:
    return [{"key": k, "label": v["label"], "path": str(v["path"])} for k, v in _log_sources().items()]


def run_host_action(action: str) -> Dict[str, Any]:
    """Execute a whitelisted host service action (delayed for self-restarts)."""
    if action not in HOST_ACTIONS:
        raise ValueError(f"Unknown host action '{action}'.")
    spec = HOST_ACTIONS[action]
    if spec["requires_maintenance"]:
        from core.services import config_service
        if not config_service.is_maintenance_enabled():
            raise ValueError("Enable maintenance mode before stopping the web service.")

    if os.name != "posix":
        return {"ok": False, "action": action, "message": "Host service control is only available on Linux servers."}
    if not shutil.which("systemctl"):
        return {"ok": False, "action": action, "message": "systemctl is not available on this host."}

    if spec["delayed"]:
        def _delayed_exec() -> None:
            time.sleep(1.0)
            _run_systemctl(spec["argv"], timeout=15)

        t = threading.Thread(target=_delayed_exec, daemon=True, name=f"bo-{action}")
        t.start()
        return {"ok": True, "action": action, "message": f"{spec['label']} scheduled (takes effect in ~1s)."}

    ok, detail = _run_systemctl(spec["argv"], timeout=15)
    return {"ok": ok, "action": action, "message": f"{spec['label']}: {detail}"}
