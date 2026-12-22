"""
Central configuration service for CLOSE Copilot.

Manages system-wide settings persisted in `config.json` located at the project root.
Ensures zero-configuration portability on other machines (defaults to SQLite),
enforces operator vs developer command permissions, and provides dynamic configuration
for safety, vision pipeline, network timeouts, and storage lifecycle.
"""
from __future__ import annotations

import copy
import hashlib
import hmac
import html
import json
import logging
import os
import secrets
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

CONFIG_FILE_NAME = "config.json"

DEFAULT_CONFIG: Dict[str, Any] = {
    "system": {
        "app_title": "CLOSE Copilot",
        "developer_mode": False,       # When False, developer tests and tools are hidden
        "theme": "dark",
        "show_safety_guarantee": False, # When True, displays safety guarantee card in ITMS Hub based on loaded config
    },
    "sync": {
        "auto_sync_enabled": True,             # Background active queue & shift synchronization
        "auto_sync_interval_seconds": 60,      # Background sync cycle frequency (seconds)
        "order_sync_interval_seconds": 600,    # Background active installation orders sync cadence (seconds, default 600s / 10m)
        "shift_target_date_mode": "today",     # "today", "yesterday", or "manual"
        "manual_target_date": "",              # e.g. "30.09.2026" or "300926"
        "default_export_directory": "exports", # Shift reconciliation spreadsheet export folder
        "kit_sync_interval_seconds": 10800,    # Installation kit warehouse catalog background sync interval (3 hours = 10800s)
    },
    "crawl": {
        "max_active_pages": 25,                # Max pages to crawl for active orders (20 records/page)
        "max_archive_pages": 50,               # Max pages to crawl for archive orders
        "max_kit_pages": 100,                  # Max pages to crawl for installation kits (min 100 pages = 2000+ kits)
    },
    "database": {
        "engine": "sqlite",                    # "sqlite" (default for all machines) or "postgresql"
        "sqlite_file": "db.sqlite3",
        "sqlite_busy_timeout_ms": 30000,       # Milliseconds to wait for SQLite locks before timeout
        "batch_write_size": 200,               # Bulk atomic commit chunk size
        "postgres_host": "localhost",
        "postgres_port": "5432",
        "postgres_db": "itms_db",
        "postgres_user": "admin",
        "postgres_password": "",
    },
    "itms": {
        "enabled": True,                       # Master service switch: when False, remote ITMS network traffic is paused
        "page_timeout_seconds": 12,            # Read timeout during interactive page requests
        "paused_at": "",                       # ISO 8601 timestamp when paused
        "paused_by": "",                       # Username, 'CLI', or 'TUI' that paused the service
        "pause_reason": "",                    # Operational reason for the pause
    },
    "submission": {
        "dry_run_mode": True,                  # Safe simulation mode for ITMS submissions
        "submit_step3": True,                  # Auto-finalize Step 3 remote installation
        "batch_pacing_seconds": 2.0,           # Pause between consecutive live batch sends
        "request_timeout_seconds": 15,
        "circuit_breaker_threshold": 3,
        "max_retries": 3,
    },
    "queue": {
        "pairs_limit": 2500,                   # Max pairs returned by /api/pairs/ for the Review queue
        "render_chunk_size": 80,               # Initial pairs rendered per scroll chunk in Queue tab
    },
    "mobile": {
        "max_devices": 2,                      # Max concurrent mobile companion capture sessions
        "max_batch_photos": 200,               # Max photos per mobile capture batch (200 = 100 pairs)
    },
    "vision": {
        "use_direct_character_reader": True,   # Direct ALPR character reader bypassing generic OCR
        "character_model_weights": "models/plate_char_reader.onnx", # Path to direct character model (.onnx / .pt)
        "direct_char_min_confidence": 0.45,    # Minimum confidence to accept direct character reading
        "use_paddleocr": True,
        "adaptive_ensemble_voting": True,
        "positional_disambiguation": True,
        "auto_preprocess_ingest": True,
        "pipeline_in_subprocess": True,        # Run vision pipeline in isolated subprocess
        "min_ocr_confidence": 0.55,
        "detector_conf_threshold": 0.35,
        "yolo_weights": "models/license-plate-finetune-v1n.pt",  # Path to YOLOv8/YOLOv11 weights (.pt/.onnx)
    },
    "storage": {
        "vault_path": "media/vault",           # Root directory where photographic evidence is stored
        "prompt_vault_on_startup": True,      # Offer user choice of vault location on application launch
        "vault_retention_days": 7,
        "export_retention_days": 30,
        "crops_retention_days": 7,
    },
    "security": {
        "tui_master_pin_enabled": True,        # Prompt for master security PIN on TUI launch
        "tui_master_pin_hash": "",             # PBKDF2 hash of master PIN (empty = no PIN set; set with `itms pin set`)
        "tui_lockout_seconds": 60,             # Lockout duration after 3 failed attempts
        "tui_max_failed_attempts": 3,          # Max invalid attempts before temporary lockout
        "tui_auto_lock_minutes": 15,           # Inactivity timeout before re-prompting for Master PIN
    },
    "matcher": {
        "uturn_threshold_seconds": 1800,       # Turnaround time delta threshold (seconds) for U-Turn walk
    },
    "network": {
        "itms_base_url": "https://stock.itms.ug",
        "login_endpoint": "/site/login",
        "http_timeout_seconds": 15,            # Socket timeout for ITMS HTTP requests
        "pool_connections": 10,                # Persistent connection pool size
        "pool_maxsize": 20,                    # Maximum active connection pool size
        "itms_ssl_pin_sha256": "",             # Optional 64-hex SHA-256 cert pin when upstream ITMS cert expired
    },
    "compression": {
        "enabled": False,                      # Smart on-the-fly multipart photo compression (disabled: photos pre-compressed on client)
        "max_dimension": 1920,                 # Max dimension in px (LANCZOS downsampling)
        "jpeg_quality": 88,                    # JPEG quality for multipart stream
    },
    "outbox": {
        "enabled": True,                       # Auto-transition network failures to OFFLINE_OUTBOX
        "auto_sync_interval_seconds": 15,      # Background heartbeat ping and drain interval
    },
    "bond": {
        "active_bond_code": "AGM",
        "active_bond_name": "AGM (INSTALLATION) SOLUTIONS UGANDA LIMITED (SPIRO)",
        "strict_bond_scoping": True,
        "available_bonds": [
            {"code": "AGM", "name": "AGM (INSTALLATION) SOLUTIONS UGANDA LIMITED (SPIRO)", "warehouse_id": "24"},
            {"code": "NAGURU", "name": "Naguru Police HQ", "warehouse_id": "22"},
            {"code": "EAGLE", "name": "EAGLE (INSTALLATION) GENERAL TRADERS (HAOJUE)", "warehouse_id": "23"},
            {"code": "CFAO", "name": "CFAO MOBILITY (U) LTD (INSTALLATION)", "warehouse_id": "25"},
            {"code": "MOTOR_CENTER", "name": "MOTOR CENTER INSTALLATION CENTER", "warehouse_id": "26"},
            {"code": "MOWT", "name": "MOWT Inst Facility", "warehouse_id": "27"},
            {"code": "YUVRAJ", "name": "YUVRAJ INSTALLATION INTERNATIONAL (U) LTD", "warehouse_id": "28"},
            {"code": "KAWEMPE", "name": "KAWEMPE installation wh", "warehouse_id": "29"},
            {"code": "MARKH", "name": "MARKH INVESTMENTS LTD (INSTALLATION)", "warehouse_id": "30"},
            {"code": "MAYBACH", "name": "MAYBACH", "warehouse_id": "31"},
        ],
    },
    "maintenance": {
        "enabled": False,                       # When True, Web UI serves maintenance page (HTTP 503)
        "title": "CLOSE Copilot — Maintenance",
        "message": "The system is currently undergoing scheduled maintenance or updates. The service will resume shortly.",
        "estimated_duration": "15-30 minutes",
        "contact_support": "operations@kirex.online",
        "retry_after_seconds": 30,              # Meta refresh and countdown interval in seconds
    },
}

USER_SETTINGS_SCHEMA: Dict[str, Dict[str, Any]] = {
    "bond.active_bond_code": {
        "label": "Active Bond Facility",
        "description": "Selected warehouse facility for plate allocation, stock, and fitment operations.",
        "type": "select",
        "default": "AGM",
        "category": "Facility & Operations",
    },
    "bond.strict_bond_scoping": {
        "label": "Strict Bond Scoping",
        "description": "Filter inventory and shift reconciliation strictly to the selected bonded warehouse.",
        "type": "bool",
        "default": True,
        "category": "Facility & Operations",
    },
    "submission.dry_run_mode": {
        "label": "Dry-Run Safety Mode",
        "description": "Simulate ITMS uploads and approvals locally without executing remote mutating writes.",
        "type": "bool",
        "default": True,
        "category": "Safety & Submission",
    },
    "submission.submit_step3": {
        "label": "Auto-Submit Step 3 Confirmation",
        "description": "Automatically finalize remote installation record on ITMS when evidence photos upload.",
        "type": "bool",
        "default": True,
        "category": "Safety & Submission",
    },
    "sync.auto_sync_enabled": {
        "label": "Auto Shift Sync",
        "description": "Periodically poll ITMS active orders, morning installation kits, and shift archive in background.",
        "type": "bool",
        "default": True,
        "category": "Shift & Synchronization",
    },
    "sync.auto_sync_interval_seconds": {
        "label": "Sync Interval (seconds)",
        "description": "Time between automated background sync passes (default: 60s).",
        "type": "int",
        "default": 60,
        "category": "Shift & Synchronization",
    },
    "sync.order_sync_interval_seconds": {
        "label": "ITMS Order Sync Cadence (seconds)",
        "description": "Background interval for polling live active installation orders from ITMS portal (default: 600s = 10 minutes).",
        "type": "int",
        "default": 600,
        "category": "Shift & Synchronization",
    },
    "sync.shift_target_date_mode": {
        "label": "Shift Date Selection Mode",
        "description": "Target date rule for reconciliation ledgers: 'today', 'yesterday', 'manual', or 'all'.",
        "type": "select",
        "default": "today",
        "options": ["today", "yesterday", "manual", "all"],
        "category": "Shift & Synchronization",
    },
    "sync.manual_target_date": {
        "label": "Manual Shift Date",
        "description": "Specific calendar date to reconcile when mode is 'manual' (e.g. 30.09.2026 or 300926).",
        "type": "str",
        "default": "",
        "category": "Shift & Synchronization",
    },
    "sync.default_export_directory": {
        "label": "CSV Export Directory",
        "description": "Directory where shift reconciliation CSV reports and ledgers are generated.",
        "type": "str",
        "default": "exports",
        "category": "Shift & Synchronization",
    },
    "sync.kit_sync_interval_seconds": {
        "label": "Stock Kits Sync Interval (seconds)",
        "description": "Background interval for crawling ITMS installation kits into local database (default: 10800s = 3 hours).",
        "type": "int",
        "default": 10800,
        "category": "Shift & Synchronization",
    },
    "sync.archive_sync_interval_seconds": {
        "label": "Archive Sync Interval (seconds)",
        "description": "Background interval for fetching the day's completed ITMS archive orders (default: 1200s = 20 minutes).",
        "type": "int",
        "default": 1200,
        "category": "Shift & Synchronization",
    },
    "storage.vault_path": {
        "label": "Evidence Vault Folder",
        "description": "Local directory where photographic evidence and camera files are stored.",
        "type": "str",
        "default": "media/vault",
        "category": "Storage & Vault",
    },
    "storage.prompt_vault_on_startup": {
        "label": "Prompt for Vault on Startup",
        "description": "Display folder confirmation prompt whenever the application launches.",
        "type": "bool",
        "default": True,
        "category": "Storage & Vault",
    },
    "system.theme": {
        "label": "UI Theme",
        "description": "Terminal and display styling theme.",
        "type": "select",
        "default": "dark",
        "options": ["dark", "light", "high_contrast"],
        "category": "Display & Preferences",
    },
}

DEVELOPER_SETTINGS_SCHEMA: Dict[str, Dict[str, Any]] = {
    "system.developer_mode": {
        "label": "Developer Mode Enabled",
        "description": "Enables engineering diagnostic tools, raw telemetry, and advanced parameters.",
        "type": "bool",
        "default": False,
        "category": "Diagnostics",
    },
    "crawl.max_active_pages": {
        "label": "Max Active Orders Pages",
        "description": "Maximum pages crawled when fetching active installation orders (default: 25).",
        "type": "int",
        "default": 25,
        "category": "Crawl & Pagination",
    },
    "crawl.max_archive_pages": {
        "label": "Max Archive Orders Pages",
        "description": "Maximum pages crawled when scanning shift archive orders (default: 50).",
        "type": "int",
        "default": 50,
        "category": "Crawl & Pagination",
    },
    "crawl.max_kit_pages": {
        "label": "Max Kit Catalog Pages",
        "description": "Maximum pages crawled when scanning warehouse stock kits (min 100 pages = 2,000+ kits).",
        "type": "int",
        "default": 100,
        "category": "Crawl & Pagination",
    },
    "network.http_timeout_seconds": {
        "label": "HTTP Request Timeout (seconds)",
        "description": "Socket timeout before aborting and retrying ITMS requests (default: 15s).",
        "type": "int",
        "default": 15,
        "category": "Network & Sockets",
    },
    "network.pool_connections": {
        "label": "HTTP Pool Connections",
        "description": "Number of persistent connection pools to maintain (default: 10).",
        "type": "int",
        "default": 10,
        "category": "Network & Sockets",
    },
    "network.pool_maxsize": {
        "label": "HTTP Pool Max Sockets",
        "description": "Maximum connection pool socket capacity (default: 20).",
        "type": "int",
        "default": 20,
        "category": "Network & Sockets",
    },
    "submission.circuit_breaker_threshold": {
        "label": "Circuit Breaker Threshold",
        "description": "Consecutive network/server failures before pausing automated requests.",
        "type": "int",
        "default": 3,
        "category": "Network & Sockets",
    },
    "itms.enabled": {
        "label": "ITMS Remote Service Master Switch",
        "description": "Master switch to enable or pause remote ITMS network requests, sync polling, and uploads.",
        "type": "bool",
        "default": True,
        "category": "Submission & Network",
    },
    "itms.page_timeout_seconds": {
        "label": "ITMS time limit while a page loads (s)",
        "description": "An ITMS read made while a page is loading waits at most this long per attempt (2 attempts), "
                       "so a slow ITMS cannot tie up the server. Background sync and submissions keep their own limits.",
        "type": "int",
        "default": 12,
        "category": "Submission & Network",
    },
    "database.sqlite_busy_timeout_ms": {
        "label": "SQLite Busy Timeout (ms)",
        "description": "Lock contention timeout in milliseconds before raising OperationalError (default: 30000ms).",
        "type": "int",
        "default": 30000,
        "category": "Database Performance",
    },
    "database.batch_write_size": {
        "label": "Database Batch Write Chunk",
        "description": "Record batch size for chunked bulk updates and inserts (default: 200).",
        "type": "int",
        "default": 200,
        "category": "Database Performance",
    },
    "vision.use_direct_character_reader": {
        "label": "Direct Character Reader (Bypass OCR)",
        "description": "Direct ALPR character recognition on plate crops, bypassing generic OCR engines.",
        "type": "bool",
        "default": True,
        "category": "Vision Pipeline",
    },
    "vision.character_model_weights": {
        "label": "Character Model Weights Path",
        "description": "Local path to direct character recognition neural weights (.onnx / .pt).",
        "type": "string",
        "default": "models/plate_char_reader.onnx",
        "category": "Vision Pipeline",
    },
    "vision.direct_char_min_confidence": {
        "label": "Direct Character Min Confidence",
        "description": "Confidence threshold required to accept direct character reading before OCR fallback (0.0 to 1.0).",
        "type": "float",
        "default": 0.45,
        "category": "Vision Pipeline",
    },
    "vision.min_ocr_confidence": {
        "label": "Minimum OCR Confidence",
        "description": "Confidence threshold below which OCR detections are flagged for operator review (0.0 to 1.0).",
        "type": "float",
        "default": 0.55,
        "category": "Vision Pipeline",
    },
    "vision.detector_conf_threshold": {
        "label": "YOLO Detector Confidence",
        "description": "Bounding box threshold for YOLO vehicle plate detection (0.0 to 1.0).",
        "type": "float",
        "default": 0.35,
        "category": "Vision Pipeline",
    },
    "vision.yolo_weights": {
        "label": "YOLO Neural Weights (.pt / .onnx)",
        "description": "Local path or Hugging Face model ID for YOLOv8/YOLOv11 vehicle license plate detector weights.",
        "type": "string",
        "default": "models/license-plate-finetune-v1n.pt",
        "category": "Vision Pipeline",
    },
    "matcher.uturn_threshold_seconds": {
        "label": "U-Turn Threshold (seconds)",
        "description": "Turnaround time delta for Tier 2 reverse U-turn walk alignment (default: 1800s).",
        "type": "int",
        "default": 1800,
        "category": "Matcher",
    },
    "compression.enabled": {
        "label": "Multipart Compression",
        "description": "Downscale photos in-memory during HTTP upload (disabled by default; photos pre-compressed on mobile).",
        "type": "bool",
        "default": False,
        "category": "Compression & Media",
    },
    "compression.max_dimension": {
        "label": "Max Photo Dimension (px)",
        "description": "Maximum width/height in px for streamed photos (LANCZOS downsampling).",
        "type": "int",
        "default": 1920,
        "category": "Compression & Media",
    },
    "compression.jpeg_quality": {
        "label": "JPEG Compression Quality",
        "description": "JPEG encoding quality level (1 to 100).",
        "type": "int",
        "default": 88,
        "category": "Compression & Media",
    },
    "storage.vault_retention_days": {
        "label": "Vault Retention (Days)",
        "description": "Days to preserve evidence photos in local vault before pruning.",
        "type": "int",
        "default": 7,
        "category": "Lifecycle Policies",
    },
    "submission.backend": {
        "label": "ITMS Submission Backend",
        "description": "Switch between real API submissions or simulated stubs (live, stub).",
        "type": "string",
        "default": "live",
        "category": "Testing & Simulation",
    },
    "simulation.latency_ms": {
        "label": "Simulated Latency (ms)",
        "description": "Artificial delay for stub backend to simulate network lag.",
        "type": "int",
        "default": 0,
        "category": "Testing & Simulation",
    },
    "simulation.failure_rate": {
        "label": "Failure Injection Rate (%)",
        "description": "Percentage of stub requests that intentionally fail (0-100).",
        "type": "int",
        "default": 0,
        "category": "Testing & Simulation",
    },
    "storage.export_retention_days": {
        "label": "Export Retention (Days)",
        "description": "Days to retain CSV and Excel exports.",
        "type": "int",
        "default": 30,
        "category": "Lifecycle Policies",
    },
    "storage.crops_retention_days": {
        "label": "Crops Retention (Days)",
        "description": "Days to retain cropped plate images.",
        "type": "int",
        "default": 7,
        "category": "Lifecycle Policies",
    },
}


def _get_project_root() -> Path:
    """Resolves project root directory."""
    try:
        from django.conf import settings
        if getattr(settings, "BASE_DIR", None):
            return Path(settings.BASE_DIR)
    except Exception:
        pass
    # Fallback to grandparent directory of this file
    return Path(__file__).resolve().parent.parent.parent


def get_config_path(base_dir: Optional[Path] = None) -> Path:
    """Returns absolute path to config.json in secure storage directory."""
    from core.services.secure_storage import get_secure_config_path
    return get_secure_config_path(base_dir)


def _deep_merge(base: dict, update: dict) -> dict:
    """Recursively merges update into base, preserving defaults for missing keys."""
    res = copy.deepcopy(base)
    for k, v in update.items():
        if k in res and isinstance(res[k], dict) and isinstance(v, dict):
            res[k] = _deep_merge(res[k], v)
        else:
            res[k] = v
    return res


def load_config(base_dir: Optional[Path] = None) -> Dict[str, Any]:
    """
    Loads configuration from config.json.
    Creates default config.json if not present.
    Performs recursive merge to ensure any newly added keys are always populated.
    """
    cfg_path = get_config_path(base_dir)
    if not cfg_path.is_file():
        default_cfg = copy.deepcopy(DEFAULT_CONFIG)
        save_config(default_cfg, base_dir)
        return default_cfg

    try:
        with open(cfg_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        merged = _deep_merge(DEFAULT_CONFIG, data)
        return merged
    except Exception as exc:
        logger.warning("Error loading %s: %s. Returning defaults.", cfg_path, exc)
        return copy.deepcopy(DEFAULT_CONFIG)


def save_config(config_data: Dict[str, Any], base_dir: Optional[Path] = None) -> bool:
    """Saves configuration dictionary solely to secure/config.json."""
    import time
    cfg_path = get_config_path(base_dir)
    temp_path = None
    try:
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        target_gid = None
        if os.name == "posix":
            try:
                if cfg_path.exists():
                    target_gid = cfg_path.stat().st_gid
                elif cfg_path.parent.exists():
                    target_gid = cfg_path.parent.stat().st_gid
            except OSError:
                target_gid = None
        temp_path = cfg_path.parent / f"{cfg_path.stem}_{os.getpid()}_{time.time_ns()}.tmp"
        with open(temp_path, "w", encoding="utf-8") as f:
            json.dump(config_data, f, indent=2, ensure_ascii=False)
        if os.name == "posix" and target_gid is not None:
            try:
                os.chown(temp_path, -1, target_gid)
            except OSError:
                pass
        try:
            temp_path.replace(cfg_path)
        except OSError:
            import shutil
            shutil.move(str(temp_path), str(cfg_path))
        try:
            from core.services import platform_service
            platform_service.safe_chmod(cfg_path, 0o660)
        except Exception:
            pass
        logger.info("System configuration saved to %s", cfg_path)
        return True
    except Exception as exc:
        logger.error("Failed to save configuration to %s: %s", cfg_path, exc)
        return False
    finally:
        if temp_path and temp_path.is_file():
            try:
                temp_path.unlink()
            except OSError:
                pass


CONFIG_ALIASES: Dict[str, str] = {
    "shift.target_date_mode": "sync.shift_target_date_mode",
    "shift.manual_target_date": "sync.manual_target_date",
    "export.default_directory": "sync.default_export_directory",
    "sync.export_directory": "sync.default_export_directory",
    "network.http_timeout_seconds": "submission.request_timeout_seconds",
    "submission.smart_compression_enabled": "compression.enabled",
    "compression.smart_compression_enabled": "compression.enabled",
    "network.offline_outbox_enabled": "outbox.enabled",
    "submission.offline_outbox_enabled": "outbox.enabled",
    "network.auto_sync_interval_seconds": "outbox.auto_sync_interval_seconds",
    "yolo_weights": "vision.yolo_weights",
    "plate_yolo_weights": "vision.yolo_weights",
    "vision.weights": "vision.yolo_weights",
    "sync.kit_sync_interval_hours": "sync.kit_sync_interval_seconds",
    "crawl.kit_pages": "crawl.max_kit_pages",
}


def get_setting(key_path: str, default: Any = None, base_dir: Optional[Path] = None) -> Any:
    """
    Reads a dotted key path from config (e.g. 'system.developer_mode').
    Supports aliases for cross-version compatibility.
    """
    target_key = CONFIG_ALIASES.get(key_path, key_path)
    config = load_config(base_dir)
    keys = target_key.split(".")
    curr = config
    for k in keys:
        if isinstance(curr, dict) and k in curr:
            curr = curr[k]
        else:
            return default
    return curr


def set_setting(key_path: str, value: Any, base_dir: Optional[Path] = None) -> bool:
    """
    Updates a dotted key path in config.json.
    Supports aliases to maintain backward compatibility.
    """
    target_key = CONFIG_ALIASES.get(key_path, key_path)
    config = load_config(base_dir)
    keys = target_key.split(".")
    curr = config
    for k in keys[:-1]:
        if k not in curr or not isinstance(curr[k], dict):
            curr[k] = {}
        curr = curr[k]
    curr[keys[-1]] = value
    return save_config(config, base_dir)


def get_user_settings(base_dir: Optional[Path] = None) -> Dict[str, Any]:
    """Returns all operator-facing settings populated with current values and schema metadata."""
    result: Dict[str, Any] = {}
    for key, meta in USER_SETTINGS_SCHEMA.items():
        val = get_setting(key, meta.get("default"), base_dir)
        item = copy.deepcopy(meta)
        item["value"] = val
        result[key] = item
        # Provide underscore alias for seamless Django template variable resolution (e.g. user_settings.sync_auto_sync_enabled.value)
        result[key.replace(".", "_")] = item
    return result


def get_developer_settings(base_dir: Optional[Path] = None) -> Dict[str, Any]:
    """Returns all engineering-facing settings populated with current values and schema metadata."""
    result: Dict[str, Any] = {}
    for key, meta in DEVELOPER_SETTINGS_SCHEMA.items():
        val = get_setting(key, meta.get("default"), base_dir)
        item = copy.deepcopy(meta)
        item["value"] = val
        result[key] = item
        result[key.replace(".", "_")] = item
    return result


def set_user_setting(key_path: str, value: Any, base_dir: Optional[Path] = None) -> bool:
    """Updates an operator-facing setting key."""
    return set_setting(key_path, value, base_dir)


def set_developer_setting(key_path: str, value: Any, base_dir: Optional[Path] = None) -> bool:
    """Updates an engineering-facing setting key."""
    return set_setting(key_path, value, base_dir)


def get_active_bond(base_dir: Optional[Path] = None) -> Dict[str, str]:
    """Returns active bond code and human-readable bond name."""
    raw_code = get_setting("bond.active_bond_code", "AGM", base_dir)
    raw_name = get_setting("bond.active_bond_name", "AGM (INSTALLATION) SOLUTIONS UGANDA LIMITED (SPIRO)", base_dir)
    code_str = str(raw_code or "").strip().upper()
    if not code_str or "<" in code_str or "mock" in code_str.lower():
        code_str = "AGM"
    name_str = str(raw_name or "").strip()
    if not name_str or "<" in name_str or "mock" in name_str.lower() or name_str == "AGM Bonded Warehouse":
        name_str = "AGM (INSTALLATION) SOLUTIONS UGANDA LIMITED (SPIRO)"
    return {"code": code_str, "name": name_str}


def set_active_bond(code: str, name: Optional[str] = None, base_dir: Optional[Path] = None) -> bool:
    """Updates active operating bond warehouse in config.json."""
    if not code or "<" in str(code) or "mock" in str(code).lower():
        return False
    code_clean = str(code).strip().upper()
    name_clean = str(name or "").strip()
    if not name_clean:
        bonds = get_available_bonds(base_dir)
        for b in bonds:
            if b.get("code") == code_clean:
                name_clean = b.get("name", "")
                break
    if not name_clean:
        name_clean = f"{code_clean} Bonded Warehouse"

    set_setting("bond.active_bond_code", code_clean, base_dir)
    return set_setting("bond.active_bond_name", name_clean, base_dir)


def get_available_bonds(base_dir: Optional[Path] = None) -> List[Dict[str, Any]]:
    """Returns list of configured and available bonded warehouse facilities."""
    bonds = get_setting("bond.available_bonds", None, base_dir)
    if not bonds:
        bonds = copy.deepcopy(DEFAULT_CONFIG["bond"]["available_bonds"])
    return bonds


def is_developer_mode(base_dir: Optional[Path] = None) -> bool:
    """Returns True if developer mode is enabled."""
    return bool(get_setting("system.developer_mode", False, base_dir))


def is_itms_enabled(base_dir: Optional[Path] = None) -> bool:
    """Return whether remote ITMS interactions are currently enabled."""
    if base_dir is None:
        try:
            from governance.services import flags
            central = flags.get_flag("switch.itms.enabled", default=None)
            if central is False:
                return False
        except Exception:
            pass
    return bool(get_setting("itms.enabled", True, base_dir))


def is_dry_run_enforced_by_backoffice(base_dir: Optional[Path] = None) -> bool:
    """True when Backoffice has switched global Dry Run (simulate submissions) ON."""
    if base_dir is not None:
        return False
    try:
        from governance.services import flags
        central = flags.get_flag("switch.submission.dry_run_mode", default=None)
        return central is True
    except Exception:
        return False


def is_dry_run_mode(default: Optional[bool] = None, base_dir: Optional[Path] = None) -> bool:
    """Effective simulation / dry-run state; Backoffice Dry Run ON locks simulation globally."""
    if is_dry_run_enforced_by_backoffice(base_dir=base_dir):
        return True
    fallback = True if default is None else bool(default)
    return bool(get_setting("submission.dry_run_mode", fallback, base_dir))


def get_maintenance_config(base_dir: Optional[Path] = None) -> Dict[str, Any]:
    """Returns the maintenance configuration dictionary."""
    cfg = load_config(base_dir)
    m = cfg.get("maintenance", {})
    return {
        "enabled": bool(m.get("enabled", False)),
        "title": str(m.get("title", "CLOSE Copilot — Maintenance")),
        "message": str(m.get("message", "The system is currently undergoing scheduled maintenance or updates. The service will resume shortly.")),
        "estimated_duration": str(m.get("estimated_duration", "15-30 minutes")),
        "contact_support": str(m.get("contact_support", "operations@kirex.online")),
        "retry_after_seconds": int(m.get("retry_after_seconds", 30)),
    }


def get_maintenance_flag_path(base_dir: Optional[Path] = None) -> Path:
    """Returns the path to the secure maintenance flag file."""
    if base_dir:
        return Path(base_dir) / "secure" / "maintenance.flag"
    # Default: the secure storage dir (<BASE_DIR>/secure, or settings.SECURE_STORAGE_DIR in tests)
    from core.services.secure_storage import get_secure_dir
    return get_secure_dir() / "maintenance.flag"


def is_maintenance_enabled(base_dir: Optional[Path] = None) -> bool:
    """Return whether maintenance mode is currently enabled."""
    flag_file = get_maintenance_flag_path(base_dir)
    if flag_file.is_file():
        return True
    return bool(get_setting("maintenance.enabled", default=False, base_dir=base_dir))


def set_maintenance_mode(
    enabled: bool,
    title: str = "",
    message: str = "",
    estimated_duration: str = "",
    contact_support: str = "",
    retry_after_seconds: int = 30,
    base_dir: Optional[Path] = None,
) -> bool:
    """Toggle maintenance mode, update config, and generate static maintenance HTML."""
    # Pass base_dir through unchanged so the default config location (incl. the test
    # override settings.SECURE_STORAGE_DIR) is the same one get_setting() reads.
    cfg = load_config(base_dir)
    cfg.setdefault("maintenance", {})
    cfg["maintenance"]["enabled"] = bool(enabled)
    if title:
        cfg["maintenance"]["title"] = title
    if message:
        cfg["maintenance"]["message"] = message
    if estimated_duration:
        cfg["maintenance"]["estimated_duration"] = estimated_duration
    if contact_support:
        cfg["maintenance"]["contact_support"] = contact_support
    if retry_after_seconds:
        cfg["maintenance"]["retry_after_seconds"] = max(5, int(retry_after_seconds))

    saved = save_config(cfg, base_dir)

    flag_file = get_maintenance_flag_path(base_dir)
    flag_file.parent.mkdir(parents=True, exist_ok=True)
    if enabled:
        flag_file.write_text("maintenance_active\n", encoding="utf-8")
    else:
        if flag_file.is_file():
            try:
                flag_file.unlink()
            except OSError:
                pass

    # Generate standalone maintenance pages
    generate_maintenance_html(base_dir)
    return saved


def generate_maintenance_html(base_dir: Optional[Path] = None, write_files: bool = True) -> str:
    """
    Renders the standalone maintenance HTML page. When write_files is True (on toggle),
    also writes templates/maintenance.html and templates/503.html for Nginx/Django fallback.
    Per-request rendering passes write_files=False to avoid disk writes on every blocked hit.
    """
    b_dir = base_dir or _get_project_root()
    m_cfg = get_maintenance_config(base_dir)
    from datetime import datetime, timezone as dt_timezone
    now_str = datetime.now(dt_timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")

    title = m_cfg.get("title") or "CLOSE Copilot — Maintenance"
    message = m_cfg.get("message") or "The system is currently undergoing scheduled maintenance or updates. The service will resume shortly."
    estimated_duration = m_cfg.get("estimated_duration") or "15-30 minutes"
    contact_support = m_cfg.get("contact_support") or "operations@kirex.online"
    try:
        retry_after = max(5, int(m_cfg.get("retry_after_seconds", 30) or 30))
    except (TypeError, ValueError):
        retry_after = 30

    safe_title = html.escape(str(title), quote=True)
    safe_message = html.escape(str(message), quote=True)
    safe_duration = html.escape(str(estimated_duration), quote=True)
    safe_contact = html.escape(str(contact_support), quote=True)

    html_content = f"""<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <meta http-equiv="refresh" content="{retry_after}">
    <meta name="theme-color" content="#0E1013">
    <title>{safe_title}</title>

    <link rel="shortcut icon" href="/static/core/logos/favicon.ico">
    <link rel="icon" type="image/x-icon" href="/static/core/logos/favicon.ico">
    <link rel="icon" type="image/png" sizes="32x32" href="/static/core/logos/favicon-32x32.png">
    <link rel="icon" type="image/png" sizes="16x16" href="/static/core/logos/favicon-16x16.png">
    <link rel="apple-touch-icon" sizes="180x180" href="/static/core/logos/apple-touch-icon.png">

    <script>(function(){{try{{var t=localStorage.getItem("close-theme");var d=(t==="light"?"light":"dark");document.documentElement.dataset.theme=d;document.documentElement.style.colorScheme=d;}}catch(e){{document.documentElement.dataset.theme="dark";document.documentElement.style.colorScheme="dark";}}}})();</script>
    <link rel="stylesheet" href="/static/core/css/close.css">
    <style>
        @font-face {{ font-family: "Poppins"; font-style: normal; font-weight: 400; font-display: swap; src: url("/static/core/vendor/poppins/poppins-400-latin.woff2") format("woff2"); }}
        @font-face {{ font-family: "Poppins"; font-style: normal; font-weight: 600; font-display: swap; src: url("/static/core/vendor/poppins/poppins-600-latin.woff2") format("woff2"); }}
        @font-face {{ font-family: "Poppins"; font-style: normal; font-weight: 700; font-display: swap; src: url("/static/core/vendor/poppins/poppins-700-latin.woff2") format("woff2"); }}
        @font-face {{ font-family: "Poppins"; font-style: normal; font-weight: 800; font-display: swap; src: url("/static/core/vendor/poppins/poppins-800-latin.woff2") format("woff2"); }}

        :root,
        html[data-theme="dark"] {{
            color-scheme: dark;
            --c-ground: #0E1013;
            --c-surface: #16191E;
            --c-surface-tint: #1D2128;
            --c-sunken: #232831;
            --c-ink: #F2F4F7;
            --c-ink-on: #111317;
            --c-ink-hover: #FFFFFF;
            --c-muted: #98A2B3;
            --c-line: #2B313C;
            --c-line-soft: #20252E;
            --shadow-card: 0 1px 3px rgba(0, 0, 0, 0.32);
            --f-sans: "Poppins", system-ui, -apple-system, "Segoe UI", Roboto, Arial, sans-serif;
        }}
        html[data-theme="light"] {{
            color-scheme: light;
            --c-ground: #F2F3F0;
            --c-surface: #FFFFFF;
            --c-surface-tint: #F7F8F5;
            --c-sunken: #E6E8E3;
            --c-ink: #16181B;
            --c-ink-on: #FFFFFF;
            --c-ink-hover: #000000;
            --c-muted: #5B6067;
            --c-line: #DADDD6;
            --c-line-soft: #ECEEE9;
            --shadow-card: 0 1px 2px rgba(22, 24, 27, 0.04);
        }}

        * {{ box-sizing: border-box; }}
        body {{
            margin: 0;
            padding: 32px 16px;
            background-color: var(--c-ground);
            color: var(--c-ink);
            font-family: var(--f-sans);
            font-size: 15px;
            line-height: 1.45;
            min-height: 100vh;
            min-height: 100dvh;
            display: flex;
            flex-direction: column;
            justify-content: center;
            align-items: center;
            -webkit-font-smoothing: antialiased;
        }}
        :focus-visible {{
            outline: 2px solid var(--c-ink);
            outline-offset: 2px;
        }}
        .maintenance-card {{
            background: var(--c-surface);
            border: 1px solid var(--c-line);
            border-radius: 12px;
            box-shadow: var(--shadow-card);
            max-width: 480px;
            width: 100%;
            overflow: hidden;
        }}
        .m-head {{
            padding: 24px 24px 4px;
            display: flex;
            flex-direction: column;
            gap: 6px;
        }}
        .m-brand {{
            display: flex;
            align-items: center;
            gap: 10px;
            margin-bottom: 14px;
        }}
        .m-logo-img {{
            width: 34px;
            height: 34px;
            flex: none;
            border-radius: 8px;
            object-fit: contain;
            display: block;
        }}
        .m-name {{
            font-weight: 800;
            font-stretch: 115%;
            font-size: 17px;
            letter-spacing: 0.01em;
            color: var(--c-ink);
        }}
        .m-theme-btn {{
            margin-left: auto;
            display: inline-flex;
            align-items: center;
            justify-content: center;
            width: 36px;
            height: 36px;
            padding: 0;
            border: 1px solid transparent;
            border-radius: 8px;
            background: transparent;
            color: var(--c-muted);
            cursor: pointer;
            transition: background-color 0.14s ease, color 0.14s ease;
        }}
        .m-theme-btn:hover {{
            background: var(--c-line-soft);
            color: var(--c-ink);
        }}
        .m-theme-btn svg {{
            width: 18px;
            height: 18px;
            display: block;
        }}
        html[data-theme="dark"] .m-icon-moon,
        html[data-theme="light"] .m-icon-sun {{
            display: none;
        }}
        h1 {{
            margin: 0;
            font-size: 24px;
            font-weight: 760;
            font-stretch: 108%;
            line-height: 1.2;
            color: var(--c-ink);
        }}
        p.subtitle {{
            margin: 0;
            color: var(--c-muted);
            font-size: 15px;
        }}
        .m-body {{
            padding: 18px 24px 24px;
            display: flex;
            flex-direction: column;
            gap: 16px;
        }}
        .info-grid {{
            display: grid;
            grid-template-columns: max-content 1fr;
            gap: 6px 14px;
            margin: 0;
            padding: 12px 14px;
            background: var(--c-ground);
            border: 1px solid var(--c-line);
            border-radius: 8px;
            font-size: 14px;
        }}
        .info-label {{
            color: var(--c-muted);
        }}
        .info-value {{
            font-weight: 600;
            color: var(--c-ink);
            word-break: break-word;
        }}
        .countdown-container {{
            display: flex;
            flex-direction: column;
            gap: 8px;
        }}
        .countdown-text {{
            font-size: 14px;
            color: var(--c-muted);
        }}
        .countdown-number {{
            font-weight: 700;
            color: var(--c-ink);
            font-variant-numeric: tabular-nums;
        }}
        .progress-track {{
            width: 100%;
            height: 4px;
            background: var(--c-sunken);
            border-radius: 4px;
            overflow: hidden;
        }}
        .progress-bar {{
            width: 100%;
            height: 100%;
            background: var(--c-ink);
            transition: width 1s linear;
        }}
        .btn-retry {{
            display: inline-flex;
            align-items: center;
            justify-content: center;
            gap: 8px;
            min-height: 44px;
            padding: 0 16px;
            background: var(--c-ink);
            color: var(--c-ink-on);
            font-family: inherit;
            font-weight: 600;
            font-size: 15px;
            border-radius: 8px;
            border: 1px solid var(--c-ink);
            cursor: pointer;
            text-decoration: none;
            width: 100%;
            transition: background-color 0.14s ease, border-color 0.14s ease, color 0.14s ease;
        }}
        .btn-retry:hover {{
            background: var(--c-ink-hover);
            border-color: var(--c-ink-hover);
            color: var(--c-ink-on);
        }}
        .footer-note {{
            padding: 14px 24px;
            background: var(--c-surface-tint);
            border-top: 1px solid var(--c-line-soft);
            font-size: 13px;
            color: var(--c-muted);
            font-variant-numeric: tabular-nums;
        }}
    </style>
</head>
<body>
    <main class="maintenance-card">
        <div class="m-head">
            <div class="m-brand">
                <img src="/static/core/logos/android-chrome-192x192.png" alt="CLOSE Copilot logo" class="m-logo-img" width="34" height="34">
                <span class="m-name">CLOSE Copilot</span>
                <button type="button" class="m-theme-btn" id="m-theme-toggle" aria-pressed="true" aria-label="Switch to light theme" title="Switch to light theme">
                    <svg class="m-icon-sun" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M6.34 17.66l-1.41 1.41M19.07 4.93l-1.41 1.41"/></svg>
                    <svg class="m-icon-moon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"/></svg>
                </button>
            </div>
            <h1>{safe_title}</h1>
            <p class="subtitle">{safe_message}</p>
        </div>

        <div class="m-body">
            <div class="info-grid">
                <div class="info-label">Estimated time</div>
                <div class="info-value">{safe_duration}</div>
                <div class="info-label">Contact</div>
                <div class="info-value">{safe_contact}</div>
            </div>

            <div class="countdown-container">
                <div class="countdown-text">
                    Checking again in <span id="countdown" class="countdown-number">{retry_after}</span> seconds…
                </div>
                <div class="progress-track">
                    <div id="progress-bar" class="progress-bar"></div>
                </div>
            </div>

            <button class="btn-retry" type="button" onclick="window.location.reload();">
                Check again now
            </button>
        </div>

        <div class="footer-note">
            CLOSE Copilot · {now_str}
        </div>
    </main>

    <script>
        (function() {{
            var KEY = "close-theme";
            var btn = document.getElementById("m-theme-toggle");
            var meta = document.querySelector('meta[name="theme-color"]');

            function applyTheme(theme) {{
                var isDark = theme !== "light";
                var next = isDark ? "dark" : "light";
                document.documentElement.dataset.theme = next;
                document.documentElement.style.colorScheme = next;
                if (meta) meta.setAttribute("content", isDark ? "#0E1013" : "#F2F3F0");
                if (btn) {{
                    var label = isDark ? "Switch to light theme" : "Switch to dark theme";
                    btn.setAttribute("aria-pressed", isDark ? "true" : "false");
                    btn.setAttribute("aria-label", label);
                    btn.setAttribute("title", label);
                }}
            }}

            try {{
                applyTheme(localStorage.getItem(KEY) === "light" ? "light" : "dark");
            }} catch (e) {{
                applyTheme("dark");
            }}

            if (btn) {{
                btn.addEventListener("click", function() {{
                    var cur = document.documentElement.dataset.theme === "light" ? "light" : "dark";
                    var next = cur === "dark" ? "light" : "dark";
                    try {{ localStorage.setItem(KEY, next); }} catch (e) {{}}
                    applyTheme(next);
                }});
            }}

            var total = {retry_after};
            var remaining = total;
            var cd = document.getElementById("countdown");
            var bar = document.getElementById("progress-bar");
            var timer = setInterval(function() {{
                remaining--;
                if (cd) cd.textContent = Math.max(0, remaining);
                if (bar) bar.style.width = Math.max(0, (remaining / total) * 100) + "%";
                if (remaining <= 0) {{
                    clearInterval(timer);
                    window.location.reload();
                }}
            }}, 1000);
        }})();
    </script>
</body>
</html>
"""
    if not write_files:
        return html_content

    tpl_dir = b_dir / "templates"
    tpl_dir.mkdir(parents=True, exist_ok=True)
    try:
        (tpl_dir / "maintenance.html").write_text(html_content, encoding="utf-8")
        (tpl_dir / "503.html").write_text(html_content, encoding="utf-8")
    except Exception:
        pass

    static_dir = b_dir / "staticfiles"
    if static_dir.is_dir():
        try:
            (static_dir / "maintenance.html").write_text(html_content, encoding="utf-8")
        except Exception:
            pass

    return html_content


def get_itms_ssl_pin_sha256(base_dir: Optional[Path] = None) -> str:
    """
    Returns a normalized 64-hex lowercase SHA-256 certificate pin if configured by an admin
    for temporary fallback when upstream stock.itms.ug presents an expired TLS certificate.
    Returns "" (strict default CA + expiry verification) unless explicitly set.
    """
    import re

    raw = os.environ.get("ITMS_SSL_PIN_SHA256", "").strip()
    if not raw:
        try:
            from governance.services import flags
            flag_val = flags.get_flag("setting.network.itms_ssl_pin_sha256", default=None)
            if isinstance(flag_val, str) and flag_val.strip():
                raw = flag_val.strip()
        except Exception:
            pass
    if not raw:
        raw = str(get_setting("network.itms_ssl_pin_sha256", "", base_dir=base_dir) or "").strip()
    if not raw:
        return ""
    cleaned = re.sub(r"[:\s-]+", "", raw).lower()
    if re.fullmatch(r"[0-9a-f]{64}", cleaned):
        return cleaned
    return ""


def set_itms_enabled(
    enabled: bool,
    paused_by: str = "",
    reason: str = "",
    base_dir: Optional[Path] = None,
) -> bool:
    """Toggle the ITMS master service switch with audit metadata."""
    from django.utils import timezone

    cfg = load_config(base_dir)
    cfg.setdefault("itms", {})
    cfg["itms"]["enabled"] = bool(enabled)
    if not enabled:
        cfg["itms"]["paused_at"] = timezone.now().isoformat()
        cfg["itms"]["paused_by"] = paused_by or "operator"
        cfg["itms"]["pause_reason"] = reason or "Manual pause via master switch"
    else:
        cfg["itms"]["paused_at"] = ""
        cfg["itms"]["paused_by"] = ""
        cfg["itms"]["pause_reason"] = ""
    return save_config(cfg, base_dir)


def _load_env_file(base_dir: Optional[Path] = None) -> None:
    """Populates os.environ from .env if present and not already defined."""
    root = base_dir or PROJECT_ROOT
    env_file = root / ".env"
    if env_file.is_file():
        try:
            with open(env_file, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    k, v = line.split("=", 1)
                    k = k.strip()
                    v = v.strip().strip("'\"")
                    if k and k not in os.environ:
                        os.environ[k] = v
        except Exception:
            pass


def get_database_config(base_dir: Path) -> Dict[str, Any]:
    """
    Returns Django DATABASES['default'] dictionary.
    Defaults to SQLite (db.sqlite3) for instant portability on other machines.
    Supports PostgreSQL if explicitly configured in config.json or environment variables.
    """
    config = load_config(base_dir)
    db_cfg = config.get("database", {})

    # Check environment variable overrides
    env_engine = os.getenv("DB_ENGINE")
    use_pg_env = os.getenv("USE_POSTGRES", "").lower() in ("1", "true", "yes")

    engine = "sqlite"
    if env_engine:
        engine = env_engine.lower()
    elif use_pg_env:
        engine = "postgresql"
    else:
        engine = db_cfg.get("engine", "sqlite").lower()

    if engine in ("postgres", "postgresql"):
        _load_env_file(base_dir)
        pg_db = os.getenv("POSTGRES_DB") or db_cfg.get("postgres_db") or "itms_db"
        if pg_db == "itms":
            pg_db = "itms_db"
        pg_user = os.getenv("POSTGRES_USER") or db_cfg.get("postgres_user") or "admin"
        if pg_user == "postgres" and os.getenv("POSTGRES_USER"):
            pg_user = os.getenv("POSTGRES_USER")
        pg_pwd = os.getenv("POSTGRES_PASSWORD") or db_cfg.get("postgres_password") or ""
        pg_host = os.getenv("POSTGRES_HOST") or db_cfg.get("postgres_host") or "127.0.0.1"
        pg_port = os.getenv("POSTGRES_PORT") or str(db_cfg.get("postgres_port", "5432"))

        # If not running in a test suite, verify reachability so offline boots gracefully fallback to SQLite
        import sys
        is_test_run = any("test" in arg for arg in sys.argv)
        if not is_test_run:
            reach = test_postgres_connection(
                host=pg_host,
                port=pg_port,
                dbname=pg_db,
                user=pg_user,
                password=pg_pwd,
                timeout=2,
            )
            if not reach.get("success") and os.environ.get("DEPLOYMENT_ROLE", "edge").strip().lower() == "central":
                # The central server must never run on a different (empty) database because PostgreSQL
                # was slow to start: that splits everyone's data. Wait briefly, then refuse to start
                # (systemd restarts the service until the database is back).
                import time
                for _ in range(15):
                    time.sleep(2)
                    reach = test_postgres_connection(host=pg_host, port=pg_port, dbname=pg_db,
                                                     user=pg_user, password=pg_pwd, timeout=2)
                    if reach.get("success"):
                        break
                else:
                    raise RuntimeError(
                        f"PostgreSQL ({pg_db}@{pg_host}:{pg_port}) is unreachable: {reach.get('error')}. "
                        "The central server does not start on a fallback database.")
            if not reach.get("success"):
                logger.warning(
                    "PostgreSQL configured in last session (%s@%s:%s) is unreachable: %s. Falling back to local SQLite.",
                    pg_db, pg_host, pg_port, reach.get("error")
                )
                os.environ["ITMS_DB_FALLBACK_WARNING"] = (
                    f"PostgreSQL ({pg_db}@{pg_host}:{pg_port}) was unreachable on startup. "
                    f"Falling back to local SQLite offline vault ({reach.get('error')})."
                )
                sqlite_file = db_cfg.get("sqlite_file", "db.sqlite3")
                sqlite_path = Path(sqlite_file) if Path(sqlite_file).is_absolute() else base_dir / sqlite_file
                return {
                    "ENGINE": "django.db.backends.sqlite3",
                    "NAME": sqlite_path,
                    "OPTIONS": {
                        "timeout": 60,
                    },
                }

        return {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": pg_db,
            "USER": pg_user,
            "PASSWORD": pg_pwd,
            "HOST": pg_host,
            "PORT": str(pg_port),
            "CONN_MAX_AGE": 600,
        }
    else:
        sqlite_file = db_cfg.get("sqlite_file", "db.sqlite3")
        sqlite_path = Path(sqlite_file) if Path(sqlite_file).is_absolute() else base_dir / sqlite_file
        return {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": sqlite_path,
            "OPTIONS": {
                "timeout": 60,
            },
        }


def test_postgres_connection(
    host: str = "localhost",
    port: Any = 5432,
    dbname: str = "itms",
    user: str = "postgres",
    password: str = "",
    timeout: int = 5,
) -> Dict[str, Any]:
    """Tests connection to PostgreSQL without modifying Django runtime state."""
    import time
    try:
        import psycopg2
    except ImportError:
        return {
            "success": False,
            "error": "psycopg2 driver not installed",
            "message": "Missing psycopg2 driver in Python environment.",
        }

    start = time.time()
    try:
        conn = psycopg2.connect(
            host=host,
            port=int(port),
            dbname=dbname,
            user=user,
            password=password,
            connect_timeout=timeout,
        )
        cur = conn.cursor()
        cur.execute("SELECT version();")
        version_str = cur.fetchone()[0]
        cur.close()
        conn.close()
        latency_ms = int((time.time() - start) * 1000)
        ver_short = version_str.split(",")[0] if version_str else "PostgreSQL"
        return {
            "success": True,
            "latency_ms": latency_ms,
            "version": ver_short,
            "message": f"Connected ({latency_ms}ms) to {dbname}@{host}:{port} ({ver_short})",
        }
    except Exception as exc:
        return {
            "success": False,
            "error": str(exc),
            "message": f"PostgreSQL connection failed: {exc}",
        }


def ensure_migrations_applied(database: str = "default") -> bool:
    """
    Safely applies any pending migrations to the active database on startup.
    Ensures newly added columns (like account_email) exist in tables before queries run.
    """
    import io
    from django.core.management import call_command
    try:
        out_buf = io.StringIO()
        err_buf = io.StringIO()
        call_command(
            "migrate",
            verbosity=0,
            interactive=False,
            database=database,
            stdout=out_buf,
            stderr=err_buf,
        )
        return True
    except Exception as exc:
        logger.warning("Auto-migration check on database '%s': %s", database, exc)
        return False


def ensure_operator_accounts_synced(base_dir: Optional[Path] = None) -> int:
    """
    Ensures operator user accounts exist in the currently active database.
    If the active database is empty of users (e.g. freshly switched or connected to PostgreSQL),
    this replicates existing operator accounts from the local SQLite database file (db.sqlite3).
    Returns the number of synced accounts.
    """
    from django.contrib.auth.models import User
    try:
        if User.objects.exists():
            return 0
    except Exception:
        return 0

    root_dir = base_dir or _get_project_root()
    sqlite_path = root_dir / "db.sqlite3"
    if not sqlite_path.is_file():
        return 0

    import sqlite3
    synced = 0
    try:
        conn = sqlite3.connect(str(sqlite_path))
        cur = conn.cursor()
        # Verify auth_user table exists
        cur.execute("SELECT count(*) FROM sqlite_master WHERE type='table' AND name='auth_user';")
        if cur.fetchone()[0] == 0:
            conn.close()
            return 0

        cur.execute(
            "SELECT username, password, email, first_name, last_name, is_staff, is_superuser, is_active FROM auth_user"
        )
        rows = cur.fetchall()
        conn.close()

        for row in rows:
            uname, pwd, email, fname, lname, is_staff, is_super, is_active = row
            if not User.objects.filter(username=uname).exists():
                User.objects.create(
                    username=uname,
                    password=pwd,  # Preserves identical PBKDF2 hash!
                    email=email or "",
                    first_name=fname or "",
                    last_name=lname or "",
                    is_staff=bool(is_staff),
                    is_superuser=bool(is_super),
                    is_active=bool(is_active),
                )
                synced += 1
        if synced > 0:
            logger.info("Automatically synced %d operator account(s) from SQLite to active database.", synced)
    except Exception as exc:
        logger.warning("Could not auto-sync operator accounts from SQLite: %s", exc)

    return synced


def switch_database(
    engine: str,
    host: str = "localhost",
    port: Any = 5432,
    dbname: str = "itms",
    user: str = "postgres",
    password: str = "",
    sqlite_file: str = "db.sqlite3",
    base_dir: Optional[Path] = None,
    run_migrations: bool = True,
    persist_config: bool = True,
) -> Dict[str, Any]:
    """
    Dynamically switches Django's active default database connection at runtime and persists to config.json.
    Supports seamless switching between SQLite 3 and PostgreSQL while safely migrating operator accounts.
    """
    import io
    from datetime import datetime
    from asgiref.local import Local
    from django.conf import settings
    from django.db import connections
    from django.core.management import call_command

    root_dir = base_dir or _get_project_root()
    clean_engine = engine.lower().strip()

    if clean_engine in ("postgres", "postgresql"):
        # Pre-flight reachability test
        test_res = test_postgres_connection(
            host=host, port=port, dbname=dbname, user=user, password=password, timeout=5
        )
        if not test_res.get("success"):
            return {
                "success": False,
                "error": test_res.get("error", "Database connection test failed"),
                "message": test_res.get("message", "Unable to connect to PostgreSQL"),
            }

        new_dict = {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": dbname,
            "USER": user,
            "PASSWORD": password,
            "HOST": host,
            "PORT": str(port),
            "CONN_MAX_AGE": 0,
        }
    else:
        clean_engine = "sqlite"
        sqlite_path = Path(sqlite_file) if Path(sqlite_file).is_absolute() else root_dir / sqlite_file
        new_dict = {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": sqlite_path,
            "OPTIONS": {"timeout": 60},
            "CONN_MAX_AGE": 0,
        }

    # Snapshot existing operator accounts from current database before disconnecting
    source_users = []
    try:
        from django.contrib.auth.models import User
        source_users = list(User.objects.all().values(
            "username", "password", "email", "first_name", "last_name",
            "is_staff", "is_superuser", "is_active"
        ))
    except Exception as u_exc:
        logger.debug("Could not snapshot users prior to switch: %s", u_exc)

    try:
        # 1. Close current connection pool
        try:
            connections.close_all()
        except Exception:
            pass

        # 2. Update global settings.DATABASES
        settings.DATABASES["default"] = new_dict

        # 3. Reset ConnectionHandler cached settings and connections safely across threads
        try:
            del connections["default"]
        except (KeyError, AttributeError):
            pass

        connections._settings = None
        if "settings" in connections.__dict__:
            del connections.__dict__["settings"]

        # Reset thread-local container so all worker and UI threads obtain new connection wrappers
        connections._connections = Local(connections.thread_critical)

        # 4. Ensure connection is active
        connections["default"].ensure_connection()

        # 5. Apply migrations if requested
        if run_migrations:
            try:
                out_buf = io.StringIO()
                err_buf = io.StringIO()
                call_command(
                    "migrate",
                    verbosity=0,
                    interactive=False,
                    database="default",
                    stdout=out_buf,
                    stderr=err_buf,
                )
            except Exception as mig_exc:
                logger.warning("Auto-migration note on switch: %s", mig_exc)

        # Replicate operator accounts to the new database to prevent needing new user creation
        synced_accounts = 0
        try:
            from django.contrib.auth.models import User
            for u in source_users:
                if not User.objects.filter(username=u["username"]).exists():
                    User.objects.create(
                        username=u["username"],
                        password=u["password"],  # Preserves identical PBKDF2 hash!
                        email=u.get("email", ""),
                        first_name=u.get("first_name", ""),
                        last_name=u.get("last_name", ""),
                        is_staff=u.get("is_staff", False),
                        is_superuser=u.get("is_superuser", False),
                        is_active=u.get("is_active", True),
                    )
                    synced_accounts += 1

            # In case source was empty but SQLite db.sqlite3 has users, sync them
            if not User.objects.exists():
                synced_accounts += ensure_operator_accounts_synced(root_dir)
        except Exception as sync_exc:
            logger.warning("Operator account replication note on switch: %s", sync_exc)

        # 6. Persist to config.json (unless persist_config=False in testing)
        active_name = dbname if clean_engine in ("postgres", "postgresql") else Path(sqlite_file).name
        if persist_config:
            cfg = load_config(root_dir)
            cfg.setdefault("database", {})
            cfg["database"]["engine"] = "postgresql" if clean_engine in ("postgres", "postgresql") else "sqlite"
            cfg["database"]["last_session_engine"] = clean_engine
            cfg["database"]["last_session_db"] = str(active_name)
            cfg["database"]["last_session_at"] = datetime.now().isoformat()
            if clean_engine in ("postgres", "postgresql"):
                cfg["database"]["postgres_host"] = host
                cfg["database"]["postgres_port"] = str(port)
                cfg["database"]["postgres_db"] = dbname
                cfg["database"]["postgres_user"] = user
                cfg["database"]["postgres_password"] = password
            else:
                cfg["database"]["sqlite_file"] = sqlite_file
            save_config(cfg, root_dir)

            # Persist to operator UI preferences
            try:
                from core.services import auth_service
                auth_service.save_operator_preferences({
                    "last_database_engine": clean_engine,
                    "last_database_name": str(active_name),
                    "last_database_host": host if clean_engine in ("postgres", "postgresql") else "localhost",
                })
            except Exception:
                pass

        # Clear fallback warning if active
        if "ITMS_DB_FALLBACK_WARNING" in os.environ:
            del os.environ["ITMS_DB_FALLBACK_WARNING"]

        return {
            "success": True,
            "engine": clean_engine,
            "database_name": str(active_name),
            "synced_users": synced_accounts,
            "message": f"Successfully switched active database to {clean_engine.upper()} ({active_name}).",
        }
    except Exception as exc:
        logger.error("Failed to switch database: %s", exc)
        return {
            "success": False,
            "error": str(exc),
            "message": f"Failed to switch database: {exc}",
        }


def get_direct_character_reader_config(base_dir: Optional[Path] = None) -> Dict[str, Any]:
    """Returns direct character reader configuration dictionary."""
    cfg = load_config(base_dir).get("vision", {})
    return {
        "enabled": bool(cfg.get("use_direct_character_reader", True)),
        "weights_path": str(cfg.get("character_model_weights", "models/plate_char_reader.onnx")),
        "min_confidence": float(cfg.get("direct_char_min_confidence", 0.65)),
    }


def get_active_database_info() -> Dict[str, Any]:
    """Returns vendor and connection metadata for the currently active default database."""
    from django.db import connection
    vendor = connection.vendor
    if vendor == "sqlite":
        name = Path(connection.settings_dict.get("NAME", "db.sqlite3")).name
        display = f"[bold green]SQLite 3[/bold green] (File: [cyan]{name}[/cyan])"
        badge = "[bold green]● SQLite[/bold green]"
        host = "localhost"
        port = ""
    else:
        name = connection.settings_dict.get("NAME", "itms")
        host = connection.settings_dict.get("HOST", "localhost")
        port = connection.settings_dict.get("PORT", "5432")
        display = f"[bold cyan]PostgreSQL[/bold cyan] ([cyan]{name}[/cyan] @ {host}:{port})"
        badge = f"[bold cyan]● PG:{name}[/bold cyan]"

    return {
        "vendor": vendor,
        "name": name,
        "host": host,
        "port": port,
        "display": display,
        "badge": badge,
    }


def _hash_tui_pin(pin: str, salt: Optional[str] = None) -> str:
    """Hashes a numeric master PIN using PBKDF2 HMAC-SHA256 with 100,000 iterations."""
    if not salt:
        salt = secrets.token_hex(16)
    clean_pin = str(pin).strip()
    dk = hashlib.pbkdf2_hmac("sha256", clean_pin.encode("utf-8"), salt.encode("utf-8"), 100_000)
    return f"{salt}${dk.hex()}"


def _verify_tui_pin_hash(pin: str, stored_hash: str) -> bool:
    """Verifies entered PIN against stored salt$hash using constant-time comparison."""
    if not stored_hash or "$" not in stored_hash:
        return False
    try:
        salt, hash_val = stored_hash.split("$", 1)
        clean_pin = str(pin).strip()
        test_dk = hashlib.pbkdf2_hmac("sha256", clean_pin.encode("utf-8"), salt.encode("utf-8"), 100_000).hex()
        return hmac.compare_digest(hash_val, test_dk)
    except Exception:
        return False


def get_tui_master_pin_hash(base_dir: Optional[Path] = None) -> str:
    """Returns stored PIN hash from config.json or empty string if not explicitly set."""
    return str(get_setting("security.tui_master_pin_hash", "", base_dir)).strip()


def verify_tui_master_pin(entered_pin: str, base_dir: Optional[Path] = None) -> bool:
    """
    Verifies entered PIN against:
    1. TUI_MASTER_PIN environment variable (if explicitly set)
    2. Stored hash in secure/config.json
    There is no default PIN: until one is set (bootstrap generates one; `itms pin set`), nothing verifies.
    """
    if not entered_pin:
        return False
    clean_pin = str(entered_pin).strip()

    # 1. Environment variable override
    env_pin = os.getenv("TUI_MASTER_PIN", "").strip()
    if env_pin:
        return hmac.compare_digest(clean_pin, env_pin)

    # 2. Configured persistent hash
    stored_hash = get_tui_master_pin_hash(base_dir)
    if stored_hash:
        return _verify_tui_pin_hash(clean_pin, stored_hash)

    return False


def is_tui_master_pin_set(base_dir: Optional[Path] = None) -> bool:
    return bool(os.getenv("TUI_MASTER_PIN", "").strip() or get_tui_master_pin_hash(base_dir))


def ensure_tui_master_pin(base_dir: Optional[Path] = None) -> Optional[str]:
    """Bootstrap: if no PIN exists, generate a random 6-digit one, store its hash and return it (shown once)."""
    if is_tui_master_pin_set(base_dir):
        return None
    pin = f"{secrets.randbelow(10 ** 6):06d}"
    set_tui_master_pin(pin, base_dir)
    return pin


def set_tui_master_pin(new_pin: str, base_dir: Optional[Path] = None) -> bool:
    """Hashes and persists a new TUI master PIN in secure/config.json."""
    clean_pin = str(new_pin).strip()
    if len(clean_pin) < 4:
        raise ValueError("TUI Master PIN must be at least 4 digits")
    hashed = _hash_tui_pin(clean_pin)
    return set_setting("security.tui_master_pin_hash", hashed, base_dir)


class ConfigService:
    """Convenience wrapper for OOP access to central configuration."""

    @staticmethod
    def verify_tui_master_pin(entered_pin: str, base_dir: Optional[Path] = None) -> bool:
        return verify_tui_master_pin(entered_pin, base_dir)

    @staticmethod
    def set_tui_master_pin(new_pin: str, base_dir: Optional[Path] = None) -> bool:
        return set_tui_master_pin(new_pin, base_dir)

    @staticmethod
    def get_tui_master_pin_hash(base_dir: Optional[Path] = None) -> str:
        return get_tui_master_pin_hash(base_dir)

    @staticmethod
    def get_setting(key_path: str, default: Any = None, base_dir: Optional[Path] = None) -> Any:
        return get_setting(key_path, default, base_dir)

    @staticmethod
    def set_setting(key_path: str, value: Any, base_dir: Optional[Path] = None) -> bool:
        return set_setting(key_path, value, base_dir)

    @staticmethod
    def is_developer_mode(base_dir: Optional[Path] = None) -> bool:
        return is_developer_mode(base_dir)

    @staticmethod
    def is_itms_enabled(base_dir: Optional[Path] = None) -> bool:
        return is_itms_enabled(base_dir)

    @staticmethod
    def get_itms_ssl_pin_sha256(base_dir: Optional[Path] = None) -> str:
        return get_itms_ssl_pin_sha256(base_dir)

    @staticmethod
    def set_itms_enabled(
        enabled: bool,
        paused_by: str = "",
        reason: str = "",
        base_dir: Optional[Path] = None,
    ) -> bool:
        return set_itms_enabled(enabled, paused_by, reason, base_dir)

    @staticmethod
    def get_maintenance_config(base_dir: Optional[Path] = None) -> Dict[str, Any]:
        return get_maintenance_config(base_dir)

    @staticmethod
    def is_maintenance_enabled(base_dir: Optional[Path] = None) -> bool:
        return is_maintenance_enabled(base_dir)

    @staticmethod
    def set_maintenance_mode(
        enabled: bool,
        title: str = "",
        message: str = "",
        estimated_duration: str = "",
        contact_support: str = "",
        retry_after_seconds: int = 30,
        base_dir: Optional[Path] = None,
    ) -> bool:
        return set_maintenance_mode(
            enabled, title, message, estimated_duration, contact_support, retry_after_seconds, base_dir
        )

    @staticmethod
    def generate_maintenance_html(base_dir: Optional[Path] = None, write_files: bool = True) -> str:
        return generate_maintenance_html(base_dir, write_files=write_files)

    @staticmethod
    def get_database_config(base_dir: Optional[Path] = None) -> Dict[str, Any]:
        return get_database_config(base_dir or Path("."))

    @staticmethod
    def load_config(base_dir: Optional[Path] = None) -> Dict[str, Any]:
        return load_config(base_dir)

    @staticmethod
    def save_config(config: Dict[str, Any], base_dir: Optional[Path] = None) -> bool:
        return save_config(config, base_dir)

    @staticmethod
    def test_postgres_connection(
        host: str = "localhost",
        port: Any = 5432,
        dbname: str = "itms",
        user: str = "postgres",
        password: str = "",
        timeout: int = 5,
    ) -> Dict[str, Any]:
        return test_postgres_connection(host, port, dbname, user, password, timeout)

    @staticmethod
    def switch_database(
        engine: str,
        host: str = "localhost",
        port: Any = 5432,
        dbname: str = "itms",
        user: str = "postgres",
        password: str = "",
        sqlite_file: str = "db.sqlite3",
        base_dir: Optional[Path] = None,
        run_migrations: bool = True,
        persist_config: bool = True,
    ) -> Dict[str, Any]:
        return switch_database(
            engine, host, port, dbname, user, password, sqlite_file, base_dir, run_migrations, persist_config
        )

    @staticmethod
    def ensure_migrations_applied(database: str = "default") -> bool:
        return ensure_migrations_applied(database)

    @staticmethod
    def ensure_operator_accounts_synced(base_dir: Optional[Path] = None) -> int:
        return ensure_operator_accounts_synced(base_dir)

    @staticmethod
    def get_direct_character_reader_config(base_dir: Optional[Path] = None) -> Dict[str, Any]:
        return get_direct_character_reader_config(base_dir)

    @staticmethod
    def get_active_database_info() -> Dict[str, Any]:
        return get_active_database_info()


_service_instance = ConfigService()


def get_config_service() -> ConfigService:
    """Returns singleton ConfigService instance."""
    return _service_instance

