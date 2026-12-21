"""
Central server host operations for CLOSE Backoffice.

Replaces routine SSH tasks (checking systemd status, restarting/stopping the web
service, reloading Nginx, viewing disk/RAM/CPU health, and tailing server logs)
with strictly whitelisted, step-up-authenticated operations.
"""
from __future__ import annotations

import ctypes
import logging
import os
import platform
import shutil
import signal
import subprocess
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, Dict, List

from django.conf import settings
from django.db import connection

logger = logging.getLogger(__name__)

# Candidate web service unit names across deploy_user_data.sh and deploy/linux/itms-gunicorn.service.
WEB_UNIT_CANDIDATES = ("itms-gunicorn.service", "itms.service")

# Strictly whitelisted auxiliary systemd unit names (never interpolated from user input).
AUX_MONITORED_UNITS: Dict[str, str] = {
    "nginx.service": "Nginx Reverse Proxy",
    "postgresql.service": "PostgreSQL Database",
}


def _is_nt() -> bool:
    return os.name == "nt"


def _is_posix() -> bool:
    return os.name == "posix"


def detect_web_unit() -> str:
    """Detect whether the host uses itms-gunicorn.service or itms.service."""
    for unit in WEB_UNIT_CANDIDATES:
        if Path(f"/etc/systemd/system/{unit}").is_file() or Path(f"/lib/systemd/system/{unit}").is_file():
            return unit
    if _is_posix() and shutil.which("systemctl"):
        for unit in WEB_UNIT_CANDIDATES:
            ok, out = _run_systemctl(["systemctl", "is-active", unit], timeout=2, privileged=False)
            if ok or (out and out.splitlines()[0].strip() in ("active", "activating", "reloading", "failed")):
                return unit
    return "itms-gunicorn.service"


# Strictly whitelisted host actions.
HOST_ACTIONS: Dict[str, Dict[str, Any]] = {
    "restart_web": {
        "label": "Restart / reload web service",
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
        "label": "Stop web service",
        "delayed": True,
        "requires_maintenance": True,
    },
}


def _log_sources() -> Dict[str, Dict[str, Any]]:
    base_dir = Path(settings.BASE_DIR)
    sources: Dict[str, Dict[str, Any]] = {
        "web": {"label": "Web service log", "path": base_dir / "media" / "itms_web.log"},
        "app": {"label": "Application log", "path": base_dir / "logs" / "itms.log"},
    }
    if _is_posix():
        sources["nginx_error"] = {"label": "Nginx error log", "path": Path("/var/log/nginx/error.log")}
        sources["deploy"] = {"label": "Deploy log", "path": Path("/var/log/itms-deploy.log")}
    return sources


def _probe_database_unit() -> Dict[str, Any]:
    """Inspect active Django database engine and verify connectivity."""
    vendor = connection.vendor
    settings_dict = connection.settings_dict or {}
    ok = False
    detail = ""
    try:
        connection.ensure_connection()
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
        ok = True
    except Exception as exc:
        detail = str(exc)[:120]

    if vendor == "sqlite":
        db_name = str(settings_dict.get("NAME", "db.sqlite3"))
        unit = ":memory:" if db_name == ":memory:" else Path(db_name).name
        label = "SQLite 3 Database"
    else:
        db_name = str(settings_dict.get("NAME", "itms"))
        host = str(settings_dict.get("HOST") or "localhost")
        port = str(settings_dict.get("PORT") or "5432")
        unit = f"{db_name}@{host}:{port}"
        label = "PostgreSQL Database"
    return {
        "unit": unit,
        "label": label,
        "state": "active" if ok else "error",
        "state_label": "Running" if ok else "Error",
        "ok": ok,
        "detail": detail or f"{vendor} reachable",
    }


def _windows_service_status(service_name: str, label: str) -> Dict[str, Any]:
    """Query a Windows service state via `sc query` without shell interpolation."""
    try:
        proc = subprocess.run(
            ["sc", "query", service_name],
            capture_output=True,
            text=True,
            timeout=2,
            shell=False,
        )
        out = (proc.stdout or proc.stderr or "").strip()
        upper = out.upper()
        if proc.returncode == 0:
            if "RUNNING" in upper:
                return {"unit": service_name, "label": label, "state": "active", "state_label": "Running", "ok": True, "detail": out[:200]}
            for st in ("STOP_PENDING", "START_PENDING", "PAUSED", "STOPPED"):
                if st in upper:
                    pretty = st.replace("_", " ").title()
                    return {"unit": service_name, "label": label, "state": st.lower(), "state_label": pretty, "ok": False, "detail": out[:200]}
            return {"unit": service_name, "label": label, "state": "unknown", "state_label": "Unknown", "ok": False, "detail": out[:200]}
        if "1060" in upper or "DOES NOT EXIST" in upper:
            return {"unit": service_name, "label": label, "state": "unavailable", "state_label": "Not installed", "ok": False, "detail": "Service not installed"}
        return {"unit": service_name, "label": label, "state": "unavailable", "state_label": "Unavailable", "ok": False, "detail": out[:200]}
    except Exception as exc:
        return {"unit": service_name, "label": label, "state": "unavailable", "state_label": "Unavailable", "ok": False, "detail": str(exc)[:120]}


def _windows_memory_stats() -> Dict[str, Any]:
    """Read physical RAM statistics on Windows via GlobalMemoryStatusEx."""
    if os.name != "nt":
        return {"total_mb": None, "available_mb": None, "percent_used": None}

    class _MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [
            ("dwLength", ctypes.c_ulong),
            ("dwMemoryLoad", ctypes.c_ulong),
            ("ullTotalPhys", ctypes.c_ulonglong),
            ("ullAvailPhys", ctypes.c_ulonglong),
            ("ullTotalPageFile", ctypes.c_ulonglong),
            ("ullAvailPageFile", ctypes.c_ulonglong),
            ("ullTotalVirtual", ctypes.c_ulonglong),
            ("ullAvailVirtual", ctypes.c_ulonglong),
            ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
        ]

    try:
        stat = _MEMORYSTATUSEX()
        stat.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
            return {"total_mb": None, "available_mb": None, "percent_used": None}
        total_phys = int(stat.ullTotalPhys)
        avail_phys = int(stat.ullAvailPhys)
        if total_phys <= 0:
            return {"total_mb": None, "available_mb": None, "percent_used": None}
        mb = 1024 * 1024
        return {
            "total_mb": round(total_phys / mb, 1),
            "available_mb": round(avail_phys / mb, 1),
            "percent_used": round(((total_phys - avail_phys) / total_phys) * 100.0, 1),
        }
    except Exception as exc:
        logger.debug("Failed reading Windows memory status: %s", exc)
        return {"total_mb": None, "available_mb": None, "percent_used": None}


def _windows_cpu_percent(interval: float = 0.08) -> float | None:
    """Measure live CPU utilization % on Windows using GetSystemTimes."""
    if os.name != "nt":
        return None

    class _FILETIME(ctypes.Structure):
        _fields_ = [("dwLowDateTime", ctypes.c_ulong), ("dwHighDateTime", ctypes.c_ulong)]

    def _to_int(ft: _FILETIME) -> int:
        return (int(ft.dwHighDateTime) << 32) | int(ft.dwLowDateTime)

    def _sample() -> tuple[int, int, int]:
        idle, kernel, user = _FILETIME(), _FILETIME(), _FILETIME()
        ok = ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user))
        if not ok:
            raise OSError("GetSystemTimes failed")
        return _to_int(idle), _to_int(kernel), _to_int(user)

    try:
        i1, k1, u1 = _sample()
        time.sleep(max(0.02, interval))
        i2, k2, u2 = _sample()
        total = (k2 - k1) + (u2 - u1)
        idle_delta = i2 - i1
        if total <= 0:
            return None
        busy = max(0.0, min(100.0, ((total - idle_delta) / total) * 100.0))
        return round(busy, 1)
    except Exception as exc:
        logger.debug("Failed reading Windows CPU utilization: %s", exc)
        return None


def _run_systemctl(argv: List[str], timeout: int = 5, privileged: bool = False) -> tuple[bool, str]:
    """Run a whitelisted systemctl command without shell interpolation."""
    if os.name != "posix":
        return False, "systemd is only available on Linux hosts."
    if not shutil.which("systemctl"):
        return False, "systemctl binary not found on PATH."
    cmd = list(argv)
    if privileged and hasattr(os, "geteuid") and os.geteuid() != 0 and shutil.which("sudo"):
        cmd = ["sudo", "-n"] + cmd
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, shell=False)
        out = (proc.stdout or proc.stderr or "").strip()
        return proc.returncode == 0, out or f"exit={proc.returncode}"
    except Exception as exc:
        return False, str(exc)[:200]


def _parent_is_gunicorn() -> bool:
    """Return True if our parent process on Linux is the Gunicorn master."""
    if os.name != "posix" or not hasattr(os, "getppid"):
        return False
    ppid = os.getppid()
    if ppid <= 1:
        return False
    cmdline = Path(f"/proc/{ppid}/cmdline")
    if not cmdline.is_file():
        return False
    try:
        raw = cmdline.read_bytes().decode("utf-8", errors="ignore").lower()
        return "gunicorn" in raw
    except Exception:
        return False


def get_unit_statuses() -> List[Dict[str, Any]]:
    """Return active state for OS-appropriate web, proxy/service, and database units."""
    if _is_nt():
        return [
            {
                "unit": f"python.exe (PID {os.getpid()})",
                "label": "CLOSE Copilot Web",
                "state": "active",
                "state_label": "Running",
                "ok": True,
                "detail": f"Active web process (PID {os.getpid()})",
            },
            _windows_service_status("ITMSVerificationService", "Windows Background Service"),
            _probe_database_unit(),
        ]

    web_unit = detect_web_unit()
    units_map: Dict[str, str] = {web_unit: "CLOSE Copilot Web", "nginx.service": "Nginx Reverse Proxy"}
    if connection.vendor != "sqlite":
        units_map["postgresql.service"] = "PostgreSQL Database"
    rows: List[Dict[str, Any]] = []
    for unit, label in units_map.items():
        if not _is_posix():
            rows.append({"unit": unit, "label": label, "state": "unavailable", "state_label": "Not on this host", "ok": False, "detail": "Non-Linux host"})
            continue
        ok, out = _run_systemctl(["systemctl", "is-active", unit], timeout=3, privileged=False)
        state = (out.splitlines()[0].strip() if out else "unknown")
        is_ok = ok and state == "active"
        rows.append({
            "unit": unit,
            "label": label,
            "state": state,
            "state_label": "Running" if is_ok else state.replace("-", " ").title(),
            "ok": is_ok,
            "detail": out,
        })
    if connection.vendor == "sqlite":
        rows.append(_probe_database_unit())
    return rows


def get_server_health() -> Dict[str, Any]:
    """Collect disk, memory, CPU load/utilization, and OS metadata for the host."""
    base_dir = Path(settings.BASE_DIR)
    usage = shutil.disk_usage(base_dir)
    gb = 1024 ** 3
    mount = os.path.splitdrive(str(base_dir.resolve()))[0] or "/"
    disk = {
        "total_gb": round(usage.total / gb, 2),
        "used_gb": round(usage.used / gb, 2),
        "free_gb": round(usage.free / gb, 2),
        "percent_used": round((usage.used / usage.total) * 100.0, 1) if usage.total else 0.0,
        "mount": mount,
    }

    os_name = platform.system() or os.name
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
    elif _is_nt():
        mem = _windows_memory_stats()

    memory_sub = (
        f"{mem['available_mb']:.0f} of {mem['total_mb']:.0f} MB free ({os_name})"
        if mem.get("total_mb")
        else f"Memory figures are unavailable on {os_name}."
    )

    cpu_cores = os.cpu_count() or 1
    load_avg = None
    cpu_percent = None
    if hasattr(os, "getloadavg"):
        try:
            load_avg = [round(x, 2) for x in os.getloadavg()]
        except OSError:
            load_avg = None
    elif _is_nt():
        cpu_percent = _windows_cpu_percent()

    if load_avg:
        load_display = ", ".join(str(x) for x in load_avg)
        load_sub = f"Average load over 1, 5 and 15 min ({cpu_cores} cores)"
    elif cpu_percent is not None:
        load_display = f"{cpu_percent}% used"
        load_sub = f"Live CPU utilization ({cpu_cores} cores)"
    else:
        load_display = "Unavailable"
        load_sub = f"Processor telemetry unavailable ({cpu_cores} cores)"

    return {
        "platform": platform.platform(),
        "os_name": os_name,
        "python_version": platform.python_version(),
        "pid": os.getpid(),
        "cpu_cores": cpu_cores,
        "cpu_percent": cpu_percent,
        "load_avg": load_avg,
        "load_display": load_display,
        "load_sub": load_sub,
        "disk": disk,
        "memory": mem,
        "memory_sub": memory_sub,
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
    """Execute a whitelisted host service action (with Gunicorn SIGHUP fallback under NoNewPrivileges)."""
    if action not in HOST_ACTIONS:
        raise ValueError(f"Unknown host action '{action}'.")
    spec = HOST_ACTIONS[action]
    if spec["requires_maintenance"]:
        from core.services import config_service
        if not config_service.is_maintenance_enabled():
            raise ValueError("Enable maintenance mode before stopping the web service.")

    if os.name != "posix":
        return {"ok": False, "action": action, "message": "Host service control is only available on Linux servers."}

    web_unit = detect_web_unit()
    if action == "restart_web":
        argv = ["systemctl", "restart", web_unit]
    elif action == "stop_web":
        argv = ["systemctl", "stop", web_unit]
    else:
        argv = list(spec["argv"])

    if spec["delayed"]:
        def _delayed_exec() -> None:
            time.sleep(1.0)
            ok, _ = _run_systemctl(argv, timeout=15, privileged=True)
            if not ok and action == "restart_web":
                # Under NoNewPrivileges=yes (User=www-data), sudo is blocked; signal Gunicorn master to reload.
                try:
                    if _parent_is_gunicorn() and hasattr(signal, "SIGHUP"):
                        os.kill(os.getppid(), signal.SIGHUP)
                    else:
                        os.kill(os.getpid(), signal.SIGTERM)
                except Exception as sig_exc:
                    logger.warning("Fallback reload signal failed: %s", sig_exc)

        t = threading.Thread(target=_delayed_exec, daemon=True, name=f"bo-{action}")
        t.start()
        return {"ok": True, "action": action, "message": f"{spec['label']} ({web_unit}) scheduled (takes effect in ~1s)."}

    ok, detail = _run_systemctl(argv, timeout=15, privileged=True)
    return {"ok": ok, "action": action, "message": f"{spec['label']}: {detail}"}
