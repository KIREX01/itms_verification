"""
Django settings for itms_project.

All secrets/config are read from environment variables (.env) via django-environ.
See .env.example for the full list of variables this project expects.
"""
import os
import sys
from pathlib import Path
import environ

BASE_DIR = Path(__file__).resolve().parent.parent

env = environ.Env(
    DJANGO_DEBUG=(bool, False),
)
# Load .env if present (silently ignored if missing, e.g. in CI)
environ.Env.read_env(BASE_DIR / ".env")


def safe_env_float(var_name: str, default: float) -> float:
    try:
        val = env(var_name, default=None)
        if val is None or val == "":
            return default
        return float(val)
    except Exception:
        return default


def safe_env_int(var_name: str, default: int) -> int:
    try:
        val = env(var_name, default=None)
        if val is None or val == "":
            return default
        return int(val)
    except Exception:
        return default


def safe_env_bool(var_name: str, default: bool) -> bool:
    try:
        val = env(var_name, default=None)
        if val is None or val == "":
            return default
        if isinstance(val, bool):
            return val
        s = str(val).strip().lower()
        if s in ("true", "1", "yes", "on", "t"):
            return True
        if s in ("false", "0", "no", "off", "f"):
            return False
        return default
    except Exception:
        return default


def get_or_create_secret_key(base_dir: Path) -> str:
    """
    Returns a cryptographically secure secret key.
    If DJANGO_SECRET_KEY is unset, empty, or a known placeholder,
    automatically generates a high-entropy 50+ character random key,
    persists it into secure/secret_key.txt and .env, and returns it.
    """
    key = env("DJANGO_SECRET_KEY", default="").strip()
    placeholder_keys = (
        "change-me-to-a-random-50-char-string",
        "insecure-dev-key-change-me",
        "django-insecure-itms-verification-cloud-key-928472918471",
    )
    if key and key not in placeholder_keys and not key.startswith("django-insecure"):
        return key

    secret_file = base_dir / "secure" / "secret_key.txt"
    secret_file.parent.mkdir(parents=True, exist_ok=True)
    if secret_file.exists():
        try:
            stored = secret_file.read_text(encoding="utf-8").strip()
            if stored and len(stored) >= 40 and stored not in placeholder_keys:
                return stored
        except Exception:
            pass

    import secrets
    new_key = secrets.token_urlsafe(50)
    try:
        secret_file.write_text(new_key, encoding="utf-8")
    except Exception:
        pass

    env_path = base_dir / ".env"
    if env_path.exists():
        try:
            import re
            content = env_path.read_text(encoding="utf-8")
            if re.search(r"^DJANGO_SECRET_KEY=.*", content, flags=re.MULTILINE):
                content = re.sub(r"^DJANGO_SECRET_KEY=.*", f"DJANGO_SECRET_KEY={new_key}", content, flags=re.MULTILINE)
            else:
                content += f"\nDJANGO_SECRET_KEY={new_key}\n"
            env_path.write_text(content, encoding="utf-8")
        except Exception:
            pass

    return new_key


SECRET_KEY = get_or_create_secret_key(BASE_DIR)
DEBUG = safe_env_bool("DJANGO_DEBUG", default=False)

# Allowed Hosts: strictly bounded when DEBUG=False, allows local and configured domain
configured_hosts = env.list("DJANGO_ALLOWED_HOSTS", default=[])
server_ip = os.environ.get("SERVER_PUBLIC_IP", "").strip()
default_hosts = ["close.kirex.online", "127.0.0.1", "localhost"]
if server_ip:
    default_hosts.append(server_ip)
ALLOWED_HOSTS = list(set(default_hosts + configured_hosts))
if DEBUG and "*" not in ALLOWED_HOSTS:
    ALLOWED_HOSTS.append("*")

# --- Security & SSL Hardening ---
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
CSRF_TRUSTED_ORIGINS = env.list(
    "CSRF_TRUSTED_ORIGINS",
    default=["https://close.kirex.online", "http://127.0.0.1:8000"],
)

# Cookies over HTTPS
SESSION_COOKIE_SECURE = safe_env_bool("SESSION_COOKIE_SECURE", default=not DEBUG)
CSRF_COOKIE_SECURE = safe_env_bool("CSRF_COOKIE_SECURE", default=not DEBUG)
SESSION_COOKIE_HTTPONLY = True
CSRF_COOKIE_HTTPONLY = True
CSRF_FAILURE_VIEW = "governance.csrf_views.csrf_failure"
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_SAMESITE = "Lax"

# SSL Redirect & HSTS
IS_TESTING = "test" in sys.argv or any("test" in arg for arg in sys.argv)
SECURE_SSL_REDIRECT = False if IS_TESTING else safe_env_bool("SECURE_SSL_REDIRECT", default=not DEBUG)
if not DEBUG and not IS_TESTING:
    SECURE_HSTS_SECONDS = safe_env_int("SECURE_HSTS_SECONDS", default=31536000)  # 1 year
    SECURE_HSTS_INCLUDE_SUBDOMAINS = safe_env_bool("SECURE_HSTS_INCLUDE_SUBDOMAINS", default=True)
    SECURE_HSTS_PRELOAD = safe_env_bool("SECURE_HSTS_PRELOAD", default=True)
else:
    SECURE_HSTS_SECONDS = 0
    SECURE_HSTS_INCLUDE_SUBDOMAINS = False
    SECURE_HSTS_PRELOAD = False

# Browser Security Headers
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_BROWSER_XSS_FILTER = True
X_FRAME_OPTIONS = "DENY"
SECURE_REFERRER_POLICY = "same-origin"

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django_extensions",
    "core.apps.CoreConfig",
    "governance.apps.GovernanceConfig",
    "backoffice.apps.BackofficeConfig",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    # Laptop installs: only this computer's browser and QR-paired phones get in.
    "governance.install_middleware.LocalAccessMiddleware",
    # Ask browsers for detailed device client hints (OS version, phone model, CPU architecture).
    "core.middleware.client_hints_middleware.ClientHintsMiddleware",
    # Every device must be approved by the administrator; unknown devices see only a blocked page.
    "governance.device_gate.DeviceAdmissionMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "core.middleware.working_day_middleware.WorkingDayMiddleware",
    # After AuthenticationMiddleware so superusers can be recognised during maintenance.
    "core.middleware.maintenance_middleware.MaintenanceModeMiddleware",
    # Laptop installs must be enrolled with the central server and run on the enrolled computer.
    "governance.install_middleware.InstallGateMiddleware",
    # Django admin: off on laptops; 2-step sign-in on the central server.
    "governance.admin_guard.AdminSiteGuardMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "core.middleware.envelope_middleware.EnvelopeTracingMiddleware",
    "core.middleware.api_auth_middleware.ApiAuthMiddleware",
    # Audited, time-boxed support sessions (Platform Admin viewing/assisting an operator).
    "governance.support_session.SupportSessionMiddleware",
    # The bond this request works in (after support sessions, which may switch it): stock rows never mix bonds.
    "core.middleware.bond_scope_middleware.BondScopeMiddleware",
    "core.middleware.account_scope_middleware.AccountScopeMiddleware",
    # Role/capability enforcement (after authentication + device checks).
    "governance.middleware.GovernanceMiddleware",
    # Correlated activity, API error, and unhandled exception logging to logs/itms.log.
    "core.middleware.activity_log_middleware.ActivityLogMiddleware",
]

# --- Governance ---------------------------------------------------------------
# Every sign-in (web, TUI, Django admin) is recorded and password guessing is locked out.
AUTHENTICATION_BACKENDS = ["governance.auth_backend.LockoutModelBackend"]
# Reverse proxies whose X-Forwarded-For header is trusted (the server's own nginx).
TRUSTED_PROXY_IPS = [ip.strip() for ip in os.environ.get("TRUSTED_PROXY_IPS", "127.0.0.1,::1").split(",") if ip.strip()]
# Role/capability enforcement. Always on in production; off by default only inside test runs
# (legacy suites predate roles) - governance tests switch it on explicitly.
# Strict test detection (not the loose IS_TESTING substring match, which a server installed
# under a path containing "test" would trip and silently disable enforcement).
_STRICT_TEST_RUN = (len(sys.argv) > 1 and sys.argv[1] == "test") or "pytest" in sys.modules
GOVERNANCE_ENFORCE = safe_env_bool("GOVERNANCE_ENFORCE", default=not _STRICT_TEST_RUN)
# "central" = the backoffice server (close.kirex.online); "edge" = laptop / workstation install.
DEPLOYMENT_ROLE = os.environ.get("DEPLOYMENT_ROLE", "edge").strip().lower() or "edge"
# Edge installs refuse to run until enrolled with the central server (and lock if copied to another
# computer). Developers working on a local checkout can set CLOSE_REQUIRE_ENROLLMENT=0 in .env.
CLOSE_REQUIRE_ENROLLMENT = safe_env_bool("CLOSE_REQUIRE_ENROLLMENT", default=not _STRICT_TEST_RUN)
CLOSE_CENTRAL_URL = os.environ.get("CLOSE_CENTRAL_URL", "https://close.kirex.online").strip()
# Device admission: only administrator-approved devices may open the app (off only in test runs).
CLOSE_DEVICE_ADMISSION = safe_env_bool("CLOSE_DEVICE_ADMISSION", default=not _STRICT_TEST_RUN)
# Who may open a laptop install's web pages: "pc_and_paired" (this computer + QR-paired phones) or "open".
CLOSE_LOCAL_ACCESS = os.environ.get(
    "CLOSE_LOCAL_ACCESS", "open" if _STRICT_TEST_RUN else "pc_and_paired").strip().lower()

ROOT_URLCONF = "itms_project.urls"

LOGIN_URL = "/login/"
LOGIN_REDIRECT_URL = "/"
LOGOUT_REDIRECT_URL = "/login/"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "governance.support_session.support_context_processor",
            ],
        },
    },
]

WSGI_APPLICATION = "itms_project.wsgi.application"
ASGI_APPLICATION = "itms_project.asgi.application"

# --- System Configuration & Database Provider ---
from core.services.config_service import get_database_config, get_setting

# Database: defaults to SQLite (db.sqlite3) for portable zero-setup operation on other machines
DATABASES = {
    "default": get_database_config(BASE_DIR)
}

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "en-us"
TIME_ZONE = env("DJANGO_TIME_ZONE", default="Africa/Kampala")
USE_I18N = True
USE_TZ = True

STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"

# --- Evidence vault / media ---
_media_root_env = env("MEDIA_ROOT", default="media").strip() or "media"
MEDIA_ROOT = BASE_DIR / _media_root_env
MEDIA_URL = "/media/"
VAULT_SUBDIR = env("VAULT_SUBDIR", default="vault").strip() or "vault"
_vault_cfg = get_setting("storage.vault_path", "media/vault")
_vault_p = Path(_vault_cfg)
VAULT_ROOT = _vault_p if _vault_p.is_absolute() else (BASE_DIR / _vault_p)
CROPS_SUBDIR = env("CROPS_SUBDIR", default="crops").strip() or "crops"
CROPS_ROOT = MEDIA_ROOT / CROPS_SUBDIR

# --- Secure Storage (Configuration & Credentials) ---
SECURE_ROOT = BASE_DIR / env("SECURE_ROOT", default="secure")
SECURE_AUTH_ROOT = SECURE_ROOT / "auth"

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# --- Resend 2FA Email Service ---
RESEND_API_KEY = env("RESEND_API_KEY", default="").strip()
RESEND_FROM_EMAIL = env("RESEND_FROM_EMAIL", default="CLOSE Copilot <notifications@info.kirex.online>").strip()
SIGNUP_2FA_ENABLED = safe_env_bool("SIGNUP_2FA_ENABLED", default=True)

# --- Operator vs Developer Permissions ---
DEVELOPER_MODE = safe_env_bool("DEVELOPER_MODE", default=get_setting("system.developer_mode", False))

# --- Vision pipeline config (read by core/vision modules) ---
PLATE_YOLO_WEIGHTS = env("PLATE_YOLO_WEIGHTS", default="models/license-plate-finetune-v1n.pt")
PLATE_DETECTOR_CONF_THRESHOLD = safe_env_float("PLATE_DETECTOR_CONF_THRESHOLD", default=get_setting("vision.detector_conf_threshold", 0.35))
OCR_MIN_CONFIDENCE = safe_env_float("OCR_MIN_CONFIDENCE", default=get_setting("vision.min_ocr_confidence", 0.55))
USE_PADDLEOCR = safe_env_bool("USE_PADDLEOCR", default=get_setting("vision.use_paddleocr", True))

# --- Fuzzy matcher thresholds ---
FUZZY_EXACT_THRESHOLD = safe_env_int("FUZZY_EXACT_THRESHOLD", default=100)
FUZZY_ACCEPT_THRESHOLD = safe_env_int("FUZZY_ACCEPT_THRESHOLD", default=85)
FUZZY_REJECT_THRESHOLD = safe_env_int("FUZZY_REJECT_THRESHOLD", default=75)

# --- Simulated ITMS ---
ITMS_SIMULATED_LATENCY_MS = safe_env_int("ITMS_SIMULATED_LATENCY_MS", default=150)
ITMS_FAILURE_INJECTION_RATE = safe_env_float("ITMS_FAILURE_INJECTION_RATE", default=0.0)

# --- ITMS Web App Live Integration (stock.itms.ug) ---
_raw_backend = env("ITMS_SUBMISSION_BACKEND", default="web")
ITMS_SUBMISSION_BACKEND = _raw_backend.strip().lower() if (_raw_backend and _raw_backend.strip()) else "web"
ITMS_WEB_DRY_RUN = safe_env_bool("ITMS_WEB_DRY_RUN", default=get_setting("submission.dry_run_mode", True))
ITMS_SUBMIT_STEP3 = safe_env_bool("ITMS_SUBMIT_STEP3", default=get_setting("submission.submit_step3", True))
ITMS_API_BASE_URL = env("ITMS_API_BASE_URL", default=get_setting("network.itms_base_url", "https://stock.itms.ug")).rstrip("/")
ITMS_LOGIN_ENDPOINT = env("ITMS_LOGIN_ENDPOINT", default=get_setting("network.login_endpoint", "/site/login"))
ITMS_REFRESH_ENDPOINT = env("ITMS_REFRESH_ENDPOINT", default="/api/auth/refresh")
ITMS_ORDER_LOOKUP_ENDPOINT = env("ITMS_ORDER_LOOKUP_ENDPOINT", default="/api/orders/lookup")
ITMS_SERIAL_VERIFY_ENDPOINT = env("ITMS_SERIAL_VERIFY_ENDPOINT", default="/api/orders/verify-serial")
ITMS_UPLOAD_FRONT_ENDPOINT = env("ITMS_UPLOAD_FRONT_ENDPOINT", default="/api/orders/upload-front")
ITMS_UPLOAD_REAR_ENDPOINT = env("ITMS_UPLOAD_REAR_ENDPOINT", default="/api/orders/upload-rear")
ITMS_FINALIZE_ENDPOINT = env("ITMS_FINALIZE_ENDPOINT", default="/api/orders/finalize")
ITMS_USERNAME = env("ITMS_USERNAME", default="")
ITMS_PASSWORD = env("ITMS_PASSWORD", default="")
ITMS_REQUEST_TIMEOUT_SECONDS = safe_env_int("ITMS_REQUEST_TIMEOUT_SECONDS", default=get_setting("submission.request_timeout_seconds", 30))
ITMS_TOKEN_STORAGE_FILE = env("ITMS_TOKEN_STORAGE_FILE", default=str(SECURE_AUTH_ROOT / "itms_tokens.json"))
CIRCUIT_BREAKER_THRESHOLD = safe_env_int("CIRCUIT_BREAKER_THRESHOLD", default=get_setting("submission.circuit_breaker_threshold", 3))

# Evidence vault retention lifecycle (prunes submitted photos older than N days)
VAULT_RETENTION_DAYS = safe_env_int("VAULT_RETENTION_DAYS", default=get_setting("storage.vault_retention_days", 7))
EXPORT_RETENTION_DAYS = safe_env_int("EXPORT_RETENTION_DAYS", default=get_setting("storage.export_retention_days", 30))
CROPS_RETENTION_DAYS = safe_env_int("CROPS_RETENTION_DAYS", default=get_setting("storage.crops_retention_days", 7))

# Mobile Companion Device Connection Limits (Protects Server and Laptop from Overload)
MAX_MOBILE_COMPANION_DEVICES = safe_env_int("MAX_MOBILE_COMPANION_DEVICES", default=get_setting("mobile.max_devices", 2))
MOBILE_DEVICE_SESSION_TTL_SECONDS = safe_env_float("MOBILE_DEVICE_SESSION_TTL_SECONDS", default=20.0)

# Mobile Companion Batch Limits (200 photos per batch = 100 motorcycles: 100 Front + 100 Rear)
MAX_MOBILE_BATCH_PHOTOS = safe_env_int("MAX_MOBILE_BATCH_PHOTOS", default=get_setting("mobile.max_batch_photos", 200))
MAX_MOBILE_BATCH_PAIRS = MAX_MOBILE_BATCH_PHOTOS // 2

# Active Bond Facility Configuration (Guarantees Strict Scoping to AGM Bonded Warehouse)
ACTIVE_BOND_CODE = env("ACTIVE_BOND_CODE", default=get_setting("bond.active_bond_code", "AGM"))
ACTIVE_BOND_NAME = env("ACTIVE_BOND_NAME", default=get_setting("bond.active_bond_name", "AGM Bonded Warehouse"))

# --- Application Logging (logs/itms.log -> viewable via Backoffice Technical -> Application log) ---
LOG_DIR = BASE_DIR / "logs"
if not _STRICT_TEST_RUN:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
APP_LOG_FILE = LOG_DIR / "itms.log"
APP_LOG_LEVEL = os.environ.get("ITMS_LOG_LEVEL", "INFO").strip().upper() or "INFO"

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "filters": {
        "app_context": {
            "()": "core.services.app_logging.AppContextFilter",
        },
    },
    "formatters": {
        "itms_detailed": {
            "format": "%(asctime)s [%(levelname)s] [req:%(req_id)s op:%(actor)s bond:%(bond)s] %(name)s: %(message)s",
            "datefmt": "%Y-%m-%d %H:%M:%S",
        },
        "console_compact": {
            "format": "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
            "datefmt": "%H:%M:%S",
        },
    },
    "handlers": {
        "app_file": {
            "()": "core.services.app_logging.SafeRotatingFileHandler",
            "filename": str(APP_LOG_FILE),
            "maxBytes": 10 * 1024 * 1024,  # 10 MB per file, 5 backups (~60 MB max)
            "backupCount": 5,
            "encoding": "utf-8",
            "delay": True,
            "filters": ["app_context"],
            "formatter": "itms_detailed",
        },
        "console": {
            "class": "logging.StreamHandler",
            "filters": ["app_context"],
            "formatter": "console_compact",
        },
    },
    "root": {
        "handlers": ["app_file"] if _STRICT_TEST_RUN else ["app_file", "console"],
        "level": "WARNING",
    },
    "loggers": {
        "itms": {
            "handlers": ["app_file"] if _STRICT_TEST_RUN else ["app_file", "console"],
            "level": APP_LOG_LEVEL,
            "propagate": False,
        },
        "core": {
            "handlers": ["app_file"] if _STRICT_TEST_RUN else ["app_file", "console"],
            "level": APP_LOG_LEVEL,
            "propagate": False,
        },
        "governance": {
            "handlers": ["app_file"] if _STRICT_TEST_RUN else ["app_file", "console"],
            "level": APP_LOG_LEVEL,
            "propagate": False,
        },
        "backoffice": {
            "handlers": ["app_file"] if _STRICT_TEST_RUN else ["app_file", "console"],
            "level": APP_LOG_LEVEL,
            "propagate": False,
        },
        "django.request": {
            "handlers": ["app_file"] if _STRICT_TEST_RUN else ["app_file", "console"],
            "level": "WARNING",
            "propagate": False,
        },
        "django.security": {
            "handlers": ["app_file"] if _STRICT_TEST_RUN else ["app_file", "console"],
            "level": "WARNING",
            "propagate": False,
        },
    },
}



