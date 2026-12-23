"""
ITMS (Intelligent Transport Management System) Web Application Client.

Connects to the ITMS web application using standard session & CSRF cookie authentication.

Architecture & Safety Principles:
---------------------------------
1. Yii2 Session Authentication:
   - Initial GET /site/login fetches CSRF cookie & token.
   - Form-encoded POST /site/login transmits credentials & CSRF token.
   - Success (HTTP 302 Found) yields persistent session cookies:
       * `_identity-frontend` (30-day operator identity & UUID)
       * `advanced-frontend` (session state)
       * `_csrf-frontend` (cross-site request forgery token)
   - Cookies are persisted locally in `media/vault/.itms_web_session.json`.

2. Rate-Limiting & API Conservation:
   - Verification requests are cached with an operator cooldown (default 5 minutes).
   - Prohibits automated loops or polling against `stock.itms.ug`.
   - Single, lightweight HEAD/GET reachability checks with strict timeouts.

3. Strict Read-Only Safety:
   - NEVER sends live registration/fitment modification requests until authorized.
   - Read-only inspection methods (dashboard, orders preview) perform pure GET requests.

4. Credential & Privacy Protection:
   - Sensitive credentials are never logged to console or persisted in plaintext.
"""
from __future__ import annotations

import json
import logging
import os
import re
import ssl
import threading
import time
import urllib.parse
from dataclasses import asdict, dataclass, field
from pathlib import Path
import html as html_lib
from html.parser import HTMLParser
from typing import Any, Dict, Iterable, List, Optional, Tuple

from core.services import platform_service

import requests
from requests.adapters import HTTPAdapter
from urllib3.util import Retry
from django.conf import settings

logger = logging.getLogger(__name__)

DEFAULT_ITMS_BASE_URL: str = "https://stock.itms.ug"
SCHEME_HTTP: str = f"{'http'}://"
SCHEME_HTTPS: str = "https://"
URL_PATH_LOGIN: str = "/site/login"
URL_PATH_LOGOUT: str = "/site/logout"


def normalize_itms_url(raw_url: Optional[str]) -> str:
    """
    Normalizes any provided ITMS URL to ensure:
    1. It always has an http:// or https:// scheme (defaults to https://).
    2. Any trailing paths like /site/login or /site/logout are stripped to form the proper base URL.
    3. Handles inputs like 'site/login', '/site/login', 'stock.itms.ug', 'https://stock.itms.ug/site/login'.
    4. Empty or invalid values safely default to 'https://stock.itms.ug'.
    """
    if not raw_url or not str(raw_url).strip():
        return DEFAULT_ITMS_BASE_URL

    clean = str(raw_url).strip().rstrip("/")

    # If the user literally typed 'site/login' or '/site/login' or 'site/logout':
    if clean.lstrip("/") in ("site/login", "site/logout", "site", "login", "logout"):
        return DEFAULT_ITMS_BASE_URL

    # Add scheme if missing (e.g. 'stock.itms.ug' or 'stock.itms.ug/site/login')
    if not clean.startswith((SCHEME_HTTP, SCHEME_HTTPS)):
        clean = f"{SCHEME_HTTPS}{clean.lstrip('/')}"

    # Strip subpaths like /site/login or /site/logout from base_url
    for suffix in (URL_PATH_LOGIN, URL_PATH_LOGOUT, "/site", "/login"):
        if clean.endswith(suffix):
            clean = clean[:-len(suffix)].rstrip("/")

    parsed = urllib.parse.urlparse(clean)
    if not parsed.netloc:
        return DEFAULT_ITMS_BASE_URL

    return clean


def get_itms_base_url() -> str:
    try:
        if settings.configured:
            configured = getattr(settings, "ITMS_API_BASE_URL", DEFAULT_ITMS_BASE_URL)
            return normalize_itms_url(configured)
    except Exception:
        pass
    return DEFAULT_ITMS_BASE_URL

def get_default_session_file() -> Path:
    from core.services.secure_storage import get_secure_auth_path
    return get_secure_auth_path("itms_web_session.json", legacy_vault_file=".itms_web_session.json")

def resolve_dry_run(explicit_dry_run: Optional[bool] = None) -> bool:
    """
    Returns True if Backoffice forces Dry Run ON, else explicit dry_run if supplied,
    else dynamically queries config_service (or Django settings fallback).
    """
    try:
        from core.services import config_service
        if config_service.is_dry_run_enforced_by_backoffice():
            return True
        if explicit_dry_run is not None:
            return bool(explicit_dry_run)
        return config_service.is_dry_run_mode(getattr(settings, "ITMS_WEB_DRY_RUN", True))
    except Exception:
        if explicit_dry_run is not None:
            return bool(explicit_dry_run)
        try:
            return getattr(settings, "ITMS_WEB_DRY_RUN", True)
        except Exception:
            return True

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/134.0.0.0 Safari/537.36 Edg/134.0.0.0"
)

BROWSER_BASE_HEADERS: Dict[str, str] = {
    "User-Agent": USER_AGENT,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.7",
    "Accept-Language": "en-US,en;q=0.9,en-GB;q=0.8",
    "Connection": "keep-alive",
    "sec-ch-ua": '"Chromium";v="134", "Not:A-Brand";v="24", "Microsoft Edge";v="134"',
    "sec-ch-ua-mobile": "?0",
    "sec-ch-ua-platform": '"Windows"',
}


class _PinnedFingerprintHTTPAdapter(HTTPAdapter):
    """
    HTTPS adapter that pins a specific SHA-256 leaf certificate fingerprint for a single host.
    Used ONLY when standard CA/expiry verification rejects an expired cert on `allowed_host`
    and an administrator explicitly configured `network.itms_ssl_pin_sha256`.
    """

    def __init__(self, pinned_sha256: str, allowed_host: str, **kwargs: Any) -> None:
        self._pinned_sha256 = re.sub(r"[:\s-]+", "", str(pinned_sha256 or "")).lower()
        self._allowed_host = (allowed_host or "").strip().lower()
        super().__init__(**kwargs)

    def _matches_host(self, url: str) -> bool:
        try:
            return (urllib.parse.urlparse(url).hostname or "").strip().lower() == self._allowed_host
        except Exception:
            return False

    def init_poolmanager(self, connections: int, maxsize: int, block: bool = False, **pool_kwargs: Any) -> Any:
        pool_kwargs["cert_reqs"] = ssl.CERT_NONE
        pool_kwargs["assert_fingerprint"] = self._pinned_sha256
        pool_kwargs["assert_hostname"] = False
        return super().init_poolmanager(connections, maxsize, block=block, **pool_kwargs)

    def cert_verify(self, conn: Any, url: str, verify: Any, cert: Any) -> None:
        if url.lower().startswith("https") and self._matches_host(url):
            conn.cert_reqs = "CERT_NONE"
            conn.ca_certs = None
            conn.ca_cert_dir = None
            conn.assert_fingerprint = self._pinned_sha256
            conn.assert_hostname = False
            if cert:
                super().cert_verify(conn, url, False, cert)
            return
        super().cert_verify(conn, url, verify, cert)


def prepare_multipart_image_bytes(
    file_path: Any,
    max_dimension: Optional[int] = None,
    jpeg_quality: Optional[int] = None,
    enabled: Optional[bool] = None,
) -> Tuple[bytes, Dict[str, Any]]:
    """
    Downsamples photos on-the-fly ONLY when preparing the HTTP multipart stream.
    
    SAFETY GUARANTEE:
      The master photos stored on disk in the vault (media/vault) are
      IMMUTABLE and NEVER modified or overwritten. Compression is performed
      strictly in-memory (io.BytesIO) and streamed directly to requests.
    """
    import io
    from pathlib import Path
    from core.services import config_service

    if enabled is None:
        enabled = bool(config_service.get_setting("compression.enabled", False))
    if max_dimension is None:
        try:
            max_dimension = int(config_service.get_setting("compression.max_dimension", 1920))
        except (ValueError, TypeError):
            max_dimension = 1920
    if jpeg_quality is None:
        try:
            jpeg_quality = int(config_service.get_setting("compression.jpeg_quality", 88))
        except (ValueError, TypeError):
            jpeg_quality = 88

    p = Path(file_path)
    if not p.is_file():
        return b"", {
            "compressed": False,
            "error": f"File not found: {file_path}",
            "original_size": 0,
            "compressed_size": 0,
            "saved_bytes": 0,
            "ratio_pct": 0.0,
            "display_str": "File not found",
        }

    try:
        orig_bytes = p.read_bytes()
    except Exception as exc:
        return b"", {
            "compressed": False,
            "error": str(exc),
            "original_size": 0,
            "compressed_size": 0,
            "saved_bytes": 0,
            "ratio_pct": 0.0,
            "display_str": f"Read error: {exc}",
        }

    orig_size = len(orig_bytes)
    orig_mb = orig_size / (1024 * 1024)

    # If disabled or non-image file, return raw original bytes
    ext = p.suffix.lower()
    if not enabled or ext not in (".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tiff"):
        return orig_bytes, {
            "compressed": False,
            "original_size": orig_size,
            "compressed_size": orig_size,
            "saved_bytes": 0,
            "ratio_pct": 0.0,
            "display_str": f"{orig_mb:.2f}MB (Uncompressed)",
        }

    try:
        from PIL import Image, ImageOps
        with Image.open(io.BytesIO(orig_bytes)) as img:
            # Respect EXIF orientation tag from camera
            try:
                img = ImageOps.exif_transpose(img) or img
            except Exception:
                pass

            orig_w, orig_h = img.size
            final_w, final_h = orig_w, orig_h
            needs_resize = (orig_w > max_dimension or orig_h > max_dimension)

            if needs_resize:
                scale = min(max_dimension / float(orig_w), max_dimension / float(orig_h))
                final_w = max(1, int(round(orig_w * scale)))
                final_h = max(1, int(round(orig_h * scale)))
                resample_filter = getattr(Image, "Resampling", Image).LANCZOS
                img = img.resize((final_w, final_h), resample=resample_filter)

            # Convert RGBA/P palette modes to RGB for JPEG multipart stream
            if img.mode in ("RGBA", "LA", "P"):
                rgb_img = Image.new("RGB", img.size, (255, 255, 255))
                if img.mode == "P":
                    img = img.convert("RGBA")
                rgb_img.paste(img, mask=img.split()[-1] if "A" in img.mode else None)
                img = rgb_img
            elif img.mode != "RGB":
                img = img.convert("RGB")

            out_buf = io.BytesIO()
            img.save(out_buf, format="JPEG", quality=jpeg_quality, optimize=True)
            comp_bytes = out_buf.getvalue()
            comp_size = len(comp_bytes)

            # Use compressed bytes if space saved or dimensions reduced
            if comp_size < orig_size or needs_resize:
                saved = max(0, orig_size - comp_size)
                ratio = round((saved / orig_size) * 100.0, 1) if orig_size > 0 else 0.0
                comp_kb = comp_size / 1024
                comp_mb = comp_size / (1024 * 1024)
                comp_size_str = f"{comp_kb:.0f}KB" if comp_mb < 1.0 else f"{comp_mb:.2f}MB"
                disp = f"{orig_mb:.1f}MB -> {comp_size_str} (-{ratio}%) [{final_w}x{final_h} Q{jpeg_quality}]"
                return comp_bytes, {
                    "compressed": True,
                    "original_size": orig_size,
                    "compressed_size": comp_size,
                    "saved_bytes": saved,
                    "ratio_pct": ratio,
                    "original_dims": (orig_w, orig_h),
                    "final_dims": (final_w, final_h),
                    "quality": jpeg_quality,
                    "display_str": disp,
                }
            else:
                return orig_bytes, {
                    "compressed": False,
                    "original_size": orig_size,
                    "compressed_size": orig_size,
                    "saved_bytes": 0,
                    "ratio_pct": 0.0,
                    "display_str": f"{orig_mb:.2f}MB (Original retained)",
                }
    except Exception as exc:
        logger.warning("Compression fallback for %s: %s", p.name, exc)
        return orig_bytes, {
            "compressed": False,
            "error": str(exc),
            "original_size": orig_size,
            "compressed_size": orig_size,
            "saved_bytes": 0,
            "ratio_pct": 0.0,
            "display_str": f"{orig_mb:.2f}MB (Fallback)",
        }



@dataclass
class ITMSWebSessionData:
    base_url: str = DEFAULT_ITMS_BASE_URL
    user_email: str = ""
    user_uuid: str = ""
    user_display_name: str = ""
    cookies: Dict[str, str] = field(default_factory=dict)
    csrf_token: str = ""
    is_authenticated: bool = False
    saved_at: float = 0.0
    expires_at: float = 0.0  # Unix timestamp (default: 30 days)
    last_verified_at: float = 0.0
    last_status_message: str = ""

    def is_cookie_valid(self, buffer_seconds: int = 120) -> bool:
        """Return True if session cookies exist and have not expired."""
        if not self.cookies or not self.cookies.get("_identity-frontend"):
            return False
        if self.expires_at <= 0:
            return True
        return time.time() < (self.expires_at - buffer_seconds)

    def is_recently_verified(self, max_age_seconds: int = 300) -> bool:
        """Rate-limiting check: return True if verified within the cooldown window."""
        if self.last_verified_at <= 0:
            return False
        return (time.time() - self.last_verified_at) < max_age_seconds

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ITMSWebSessionData":
        filtered = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
        return cls(**filtered)



# ---------------------------------------------------------------- page-time budget
# The web server has a few request threads. A slow (not down) ITMS must not hold them for minutes, so an
# ITMS read made while a page is loading gets at most 2 attempts of `itms.page_timeout_seconds` each and
# never waits out a "slow down" (429). Writes (submissions) and background work keep the full retries.
from contextvars import ContextVar as _ContextVar

_page_request: "_ContextVar[bool]" = _ContextVar("close_itms_page_request", default=False)
PAGE_MAX_ATTEMPTS = 2
PAGE_MAX_SLEEP_SECONDS = 2.0


def set_page_request(on: bool):
    return _page_request.set(bool(on))


def reset_page_request(token) -> None:
    _page_request.reset(token)


def in_page_request() -> bool:
    return _page_request.get()


def page_timeout_seconds() -> float:
    try:
        from core.services import config_service
        return max(3.0, float(config_service.get_setting("itms.page_timeout_seconds", 12) or 12))
    except Exception:
        return 12.0

def _is_central_server() -> bool:
    return getattr(settings, "DEPLOYMENT_ROLE", "edge") == "central"


class _SkipDbSave(Exception):
    pass


class ITMSWebSessionStore:
    """Manages database (OperatorITMSSession) and disk persistence/loading of ITMS WebApp cookies."""

    def __init__(self, storage_path: Optional[Path] = None, user: Optional[Any] = None):
        self.storage_path = Path(storage_path) if storage_path else get_default_session_file()
        self.user = user
        self._session: ITMSWebSessionData = ITMSWebSessionData()
        self.expired_email = ""   # the account whose sign-in expired (shown as "sign in again")
        self.load()

    def _query_session_record(self) -> Optional[Any]:
        from core.models import OperatorITMSSession
        if self.user and getattr(self.user, "is_authenticated", False):
            sess = OperatorITMSSession.objects.filter(user=self.user).first()
            if sess:
                return sess
            return None
        # The central server never lends one operator's ITMS sign-in to work that isn't theirs:
        # background work uses background_sync_clients() (each operator's own session).
        if _is_central_server():
            return None
        # Laptop (one operator): CLI / background use the machine's session.
        return (
            OperatorITMSSession.objects.filter(is_authenticated=True).order_by("-saved_at").first()
            or OperatorITMSSession.objects.order_by("-saved_at").first()
        )

    def _load_from_db(self) -> Optional[ITMSWebSessionData]:
        """Attempts to load session from the database (OperatorITMSSession)."""
        try:
            session_obj = self._query_session_record()
            if not session_obj:
                return None

            saved_ts = session_obj.saved_at.timestamp() if session_obj.saved_at else 0.0
            exp_ts = session_obj.expires_at.timestamp() if session_obj.expires_at else 0.0
            ver_ts = session_obj.last_verified_at.timestamp() if session_obj.last_verified_at else 0.0
            return ITMSWebSessionData(
                base_url=session_obj.base_url or DEFAULT_ITMS_BASE_URL,
                user_email=session_obj.itms_email or "",
                user_uuid=session_obj.itms_user_uuid or "",
                user_display_name=session_obj.itms_display_name or "",
                cookies=dict(session_obj.cookies or {}),
                csrf_token=session_obj.csrf_token or "",
                is_authenticated=bool(session_obj.is_authenticated),
                saved_at=saved_ts,
                expires_at=exp_ts,
                last_verified_at=ver_ts,
                last_status_message=session_obj.last_status_message or "",
            )
        except Exception as exc:
            logger.debug("Database load note for ITMS session: %s", exc)
            return None

    def _load_from_disk(self) -> Optional[ITMSWebSessionData]:
        """Attempts to load session from disk JSON cache (CLI / background mode only)."""
        if not self.storage_path.is_file():
            return None
        try:
            with open(self.storage_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            return ITMSWebSessionData.from_dict(data)
        except Exception as exc:
            logger.warning("Failed to load ITMS web session from %s: %s", self.storage_path, exc)
            return None

    def load(self) -> ITMSWebSessionData:
        # User session resolution:
        if self.user and getattr(self.user, "is_authenticated", False):
            loaded = self._load_from_db()
            if loaded is not None and loaded.is_authenticated:
                self._session = loaded
                return self._session
            if loaded is not None and loaded.last_status_message != "Logged out":
                self.expired_email = loaded.user_email or ""
            self._session = ITMSWebSessionData()
            return self._session

        # Central server: no operator, no ITMS sign-in (not even the server's session file, which an
        # earlier operator may have left). Background work uses background_sync_clients().
        if _is_central_server() and self.storage_path == get_default_session_file():
            self._session = ITMSWebSessionData()
            return self._session

        # For unauthenticated CLI or system daemon mode or fallback:
        loaded = self._load_from_db() or self._load_from_disk()
        self._session = loaded if loaded is not None else ITMSWebSessionData()
        return self._session

    def save(self, session_data: ITMSWebSessionData) -> ITMSWebSessionData:
        self._session = session_data

        # 1. Persist to database if Django models are available
        try:
            from datetime import datetime, timezone as dt_tz
            from core.models import OperatorITMSSession

            exp_dt = datetime.fromtimestamp(session_data.expires_at, tz=dt_tz.utc) if session_data.expires_at > 0 else None
            ver_dt = datetime.fromtimestamp(session_data.last_verified_at, tz=dt_tz.utc) if session_data.last_verified_at > 0 else None

            target_user = self.user if (self.user and getattr(self.user, "is_authenticated", False)) else None
            if not target_user and _is_central_server():
                raise _SkipDbSave()   # never write a userless session into an operator's row
            if not target_user and not getattr(settings, "TESTING", False):
                existing_sess = OperatorITMSSession.objects.select_related("user").order_by("-saved_at").first()
                if existing_sess and existing_sess.user:
                    target_user = existing_sess.user
                else:
                    from django.contrib.auth import get_user_model
                    User = get_user_model()
                    target_user = (
                        User.objects.filter(is_superuser=True).order_by("id").first()
                        or User.objects.order_by("id").first()
                    )

            if target_user:
                from core.models import OperatorProfile
                profile, _ = OperatorProfile.objects.get_or_create(
                    user=target_user,
                    defaults={"active_facility": "AGM", "allowed_facilities": ["AGM"]},
                )
                bond_code = (profile.active_facility or "AGM").strip().upper()
                OperatorITMSSession.objects.update_or_create(
                    user=target_user,
                    defaults={
                        "base_url": session_data.base_url,
                        "itms_email": session_data.user_email,
                        "itms_user_uuid": session_data.user_uuid,
                        "itms_display_name": session_data.user_display_name,
                        "cookies": session_data.cookies or {},
                        "csrf_token": session_data.csrf_token,
                        "is_authenticated": session_data.is_authenticated,
                        "expires_at": exp_dt,
                        "last_verified_at": ver_dt,
                        "last_status_message": session_data.last_status_message,
                        "active_bond_code": bond_code,
                    },
                )
            else:
                existing = OperatorITMSSession.objects.order_by("-saved_at").first()
                if existing:
                    existing.base_url = session_data.base_url
                    existing.itms_email = session_data.user_email
                    existing.itms_user_uuid = session_data.user_uuid
                    existing.itms_display_name = session_data.user_display_name
                    existing.cookies = session_data.cookies or {}
                    existing.csrf_token = session_data.csrf_token
                    existing.is_authenticated = session_data.is_authenticated
                    existing.expires_at = exp_dt
                    existing.last_verified_at = ver_dt
                    existing.last_status_message = session_data.last_status_message
                    existing.save()
        except _SkipDbSave:
            pass
        except Exception as exc:
            logger.debug("Database save note for ITMS session: %s", exc)

        # 2. Persist to local disk ONLY for standalone CLI (no web user bound)
        if not (self.user and getattr(self.user, "is_authenticated", False)):
            try:
                self.storage_path.parent.mkdir(parents=True, exist_ok=True)
                with open(self.storage_path, "w", encoding="utf-8") as f:
                    json.dump(session_data.to_dict(), f, indent=2)
                platform_service.safe_chmod(self.storage_path, 0o600)
            except Exception as exc:
                logger.warning("Failed to write ITMS web session to %s: %s", self.storage_path, exc)

        return self._session

    def clear(self) -> None:
        self._session = ITMSWebSessionData()
        try:
            from core.models import OperatorITMSSession
            if self.user and getattr(self.user, "is_authenticated", False):
                OperatorITMSSession.objects.filter(user=self.user).update(
                    is_authenticated=False,
                    cookies={},
                    csrf_token="",
                    last_status_message="Logged out",
                )
            elif not _is_central_server():
                # Laptop: one operator, so signing out the machine signs out its session. The central
                # server never signs every operator out of ITMS because a userless client signed out.
                OperatorITMSSession.objects.all().update(
                    is_authenticated=False,
                    cookies={},
                    csrf_token="",
                    last_status_message="Logged out",
                )
        except Exception as exc:
            logger.debug("Database clear note for ITMS session: %s", exc)

        if self.storage_path.is_file():
            try:
                self.storage_path.unlink()
            except OSError:
                pass

    @property
    def session(self) -> ITMSWebSessionData:
        return self._session


class _WarehouseHTMLParser(HTMLParser):
    """Event-driven parser to extract warehouse dropdown options and table cells without regex backtracking."""

    def __init__(self):
        super().__init__()
        self.in_select = False
        self.in_option = False
        self.in_td = False
        self.current_val = ""
        self.current_text: list[str] = []
        self.extracted_facilities: list[tuple[str, str]] = []
        self.is_selected = False
        self.selected_facility: Optional[tuple[str, str]] = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, Optional[str]]]):
        attr_dict = {k.lower(): (v or "") for k, v in attrs}
        if tag == "select":
            name = attr_dict.get("name", "").lower()
            elem_id = attr_dict.get("id", "").lower()
            if any(k in name or k in elem_id for k in ("warehouse", "bond", "facility", "center", "installation")):
                self.in_select = True
        elif tag == "option" and self.in_select:
            self.in_option = True
            self.current_val = attr_dict.get("value", "").strip()
            self.is_selected = "selected" in attr_dict or attr_dict.get("selected") in ("selected", "true")
            self.current_text = []
        elif tag == "li" and "select2-results__option" in attr_dict.get("class", ""):
            # ITMS uses Select2 for dynamic warehouse/facility selection
            val = attr_dict.get("data-select2-id", "").strip() or attr_dict.get("id", "").strip()
            self.in_option = True
            self.current_val = val
            self.is_selected = "selected" in attr_dict.get("class", "") or attr_dict.get("aria-selected") == "true"
            self.current_text = []
        elif tag == "td":
            self.in_td = True
            self.current_text = []

    def handle_endtag(self, tag: str):
        if tag == "select":
            self.in_select = False
        elif tag in ("option", "li") and self.in_option:
            text = "".join(self.current_text).strip()
            if self.current_val and text and text.lower() not in ("all", "select warehouse", "any", "prompt", "--"):
                self.extracted_facilities.append((text, self.current_val))
                if getattr(self, "is_selected", False):
                    self.selected_facility = (text, self.current_val)
            self.in_option = False
            self.current_val = ""
            self.current_text = []
            self.is_selected = False
        elif tag == "td" and self.in_td:
            cell_text = "".join(self.current_text).strip()
            if "BOND" in cell_text.upper():
                self.extracted_facilities.append((cell_text, ""))
            self.in_td = False
            self.current_text = []

    def handle_data(self, data: str):
        if self.in_option or self.in_td:
            self.current_text.append(data)


def _named_bond_code(name_clean: str) -> str:
    """Fixed codes for known companies, checked BEFORE generic role words (INSTALLATION / STORAGE).

    MUST_FIX 2: "EAGLE GENERAL TRADERS (HAOJUE) - INSTALLATION" was once filed under AGM (SPIRO)
    because the generic "INSTALLATION" check ran first.
    """
    words = set(re.split(r"[^A-Z0-9]+", name_clean.upper()))  # whole words: "EAGLES LTD" is another company
    storage = "STORAGE" in words
    if words & {"EAGLE", "HAOJUE"}:
        return "EAGLE_STORAGE" if storage else "EAGLE"
    if words & {"SPIRO", "AGM"}:
        return "AGM_STORAGE" if storage else "AGM"
    return ""


def _derive_facility_code(name_clean: str, existing_codes: Iterable[str]) -> str:
    """Derives a clean, deterministic short facility code from an ITMS warehouse name."""
    upper_name = name_clean.upper()
    is_storage = "STORAGE" in upper_name
    code = _named_bond_code(name_clean)
    if not code:
        noise = {
            "SOLUTIONS", "SOLUTION", "UGANDA", "LIMITED", "LTD", "BONDED",
            "WAREHOUSE", "INSTALLATION", "INSTALLATIONS", "STORAGE", "MAIN",
            "BRANCH", "DEPOT", "CO", "COMPANY", "INC", "PLC", "SMC",
            "THE", "AND", "OF", "FOR", "SPIRO",
        }
        tokens = [w for w in re.split(r"[^A-Z0-9]+", upper_name) if w and w not in noise]
        if not tokens:
            tokens = [w for w in re.split(r"[^A-Z0-9]+", upper_name) if w]
        if len(tokens) == 1:
            code = tokens[0][:16]
        elif len(tokens) >= 2:
            joined = "_".join(tokens[:2])
            code = joined if len(joined) <= 16 else "".join(w[0] for w in tokens)[:8]
        else:
            code = upper_name[:6] or "BOND"
        # "- STORAGE" is the kit store of the same bond: keep it beside its parent as <CODE>_STORAGE.
        if is_storage and not code.endswith("_STORAGE"):
            code = f"{code}_STORAGE"

    original_code = code
    suffix = 2
    while code in existing_codes:
        code = f"{original_code}_{suffix}"
        suffix += 1
    return code



def facility_code_for_warehouse_name(name: str, _cache: Optional[Dict[str, str]] = None) -> str:
    """Bond code for a kit's ITMS warehouse name (MUST_FIX 6: EAGLE kits land in EAGLE / EAGLE_STORAGE).

    The synced Warehouse row's code wins (it is what bond memberships use); otherwise the same
    derivation as warehouse sync. "" when the name is empty.
    """
    clean = html_lib.unescape(str(name or "")).strip()
    if not clean:
        return ""
    key = clean.upper()
    if _cache is not None and key in _cache:
        return _cache[key]
    code = ""
    try:
        from core.models import Warehouse
        code = (Warehouse.objects.filter(name__iexact=clean).values_list("code", flat=True).first() or "").strip().upper()
    except Exception:
        code = ""
    if not code:
        code = _derive_facility_code(clean, [])
    if _cache is not None:
        _cache[key] = code
    return code


def _parse_kits_query_parameters(page: int, search_params: Optional[Any]) -> tuple[dict, int]:
    query_params = {}
    resolved_page = page
    if resolved_page > 1:
        query_params["page"] = resolved_page

    if isinstance(search_params, str):
        raw_str = search_params.strip()
        if raw_str.startswith((f"{'http'}://", "https://")) or "?" in raw_str or "=" in raw_str:
            parsed = urllib.parse.urlparse(raw_str)
            qs = urllib.parse.parse_qs(parsed.query if parsed.query else raw_str)
            for k, v in qs.items():
                query_params[k] = v[0] if isinstance(v, list) and len(v) == 1 else v
            if "page" in query_params:
                try:
                    resolved_page = int(query_params["page"])
                except (ValueError, TypeError):
                    pass
        elif raw_str:
            query_params["InstallationKitSearchFieldSearch[search]"] = raw_str
    elif isinstance(search_params, dict):
        for k, v in search_params.items():
            if v is not None and v != "":
                query_params[k] = str(v).strip()

    return query_params, resolved_page



def _records_for_session(kind: str):
    """Sync writers: run with every record visible (unique keys must never miss a hidden row), then
    record that this session's ITMS account saw the orders / kits it wrote (core.services.account_scope)."""
    def deco(fn):
        import functools

        @functools.wraps(fn)
        def run(self, *args, **kwargs):
            from core.services import account_scope
            with account_scope.unscoped():
                result = fn(self, *args, **kwargs)
                try:
                    account = account_scope.norm(getattr(getattr(self.session_store, "session", None), "user_email", ""))
                    payload = args[0] if args else (kwargs.get("orders") or kwargs.get("kits") or kwargs.get("order_info")
                                                    or kwargs.get("step1_data") or kwargs.get("step3_data"))
                    rows = payload if isinstance(payload, list) else [payload or {}]
                    if account and kind == "kits":
                        account_scope.grant_kits(
                            [(k.get("kit_code") or k.get("number") or "") for k in rows if isinstance(k, dict)], account)
                    elif account:
                        numbers = [(o.get("order_number") or "").strip() for o in rows if isinstance(o, dict)]
                        uuid = kwargs.get("order_uuid") or (args[1] if len(args) > 1 else "")
                        if uuid:
                            from core.models import InstallationOrder
                            numbers += list(InstallationOrder.all_accounts.filter(itms_order_uuid=uuid)
                                            .values_list("order_number", flat=True))
                        account_scope.grant_orders(numbers, account)
                except Exception as exc:  # access bookkeeping must never fail a sync
                    logger.warning("Could not record ITMS account access (%s): %s", kind, exc)
            return result
        return run
    return deco

class ITMSWebClient:
    """
    Client for interacting with the ITMS Web Application (https://stock.itms.ug).
    Provides safe session management, login/logout, rate-limit safe verification,
    and read-only preview of ITMS modules.
    """

    _global_kit_crawl_lock = threading.Lock()

    # Process-level connection reachability cache (cooldown for heartbeat pings)
    _connection_cache: Dict[str, Any] = {}
    _connection_cache_time: float = 0.0
    _connection_cache_lock = threading.Lock()
    _CONNECTION_CACHE_TTL: float = 120.0  # 2 minutes default cache cooldown

    # Circuit breaker: shared "itms" breaker (core/services/circuit_breaker.py). These wrappers keep
    # the old method names. Disabled under the test runner unless a test turns it on explicitly.
    _breaker_in_tests: bool = False

    @classmethod
    def _breaker_active(cls) -> bool:
        import sys
        if cls._breaker_in_tests:
            return True
        return not (getattr(settings, "TESTING", False) or any("test" in arg for arg in sys.argv))

    @staticmethod
    def breaker():
        from core.services import circuit_breaker
        return circuit_breaker.get("itms")

    @classmethod
    def is_circuit_open(cls) -> bool:
        """True while ITMS calls are being refused (read-only: does not take the test call)."""
        return cls._breaker_active() and cls.breaker().is_open()

    @classmethod
    def record_timeout(cls, reason: Any = "timeout") -> None:
        """One failed ITMS call (after its own retries)."""
        if cls._breaker_active():
            cls.breaker().record_failure(reason)

    @classmethod
    def record_success(cls) -> None:
        if cls._breaker_active():
            cls.breaker().record_success()

    @classmethod
    def reset_circuit(cls) -> None:
        cls.breaker().reset()

    def __init__(
        self,
        base_url: Optional[str] = None,
        session_store: Optional[ITMSWebSessionStore] = None,
        timeout: Optional[int] = None,
        user: Optional[Any] = None,
    ):
        self.user = user
        self.session_store = session_store or ITMSWebSessionStore(user=user)
        self.base_url = normalize_itms_url(base_url or getattr(self.session_store.session, "base_url", None) or get_itms_base_url())
        configured_timeout = getattr(settings, "ITMS_REQUEST_TIMEOUT_SECONDS", 20)
        self.timeout = timeout if timeout is not None else (configured_timeout or 20)
        self._session: Optional[requests.Session] = None
        self._session_lock = threading.Lock()

    def _sync_session_cookies(self, s: requests.Session) -> None:
        """Injects stored session cookies into the requests session."""
        try:
            stored_cookies = self.session_store.session.cookies
            domain = urllib.parse.urlparse(self.base_url).hostname
            for name, val in stored_cookies.items():
                s.cookies.set(name, val, domain=domain)
        except Exception as exc:
            logger.debug("Cookie synchronization note: %s", exc)

    def _build_standard_https_adapter(self) -> HTTPAdapter:
        retry_strategy = Retry(
            total=2,
            connect=2,
            read=0,
            backoff_factor=0.5,
            status_forcelist=[502, 503, 504],
            raise_on_status=False,
        )
        return HTTPAdapter(
            max_retries=retry_strategy,
            pool_connections=10,
            pool_maxsize=20,
        )

    def _create_requests_session(self) -> requests.Session:
        """Creates a newly configured requests.Session with connection pooling and retries."""
        s = requests.Session()
        s.headers.update(BROWSER_BASE_HEADERS)

        # Avoid compounding read timeouts inside urllib3 (read=0); _request_with_retry handles retries
        adapter = self._build_standard_https_adapter()
        s.mount(SCHEME_HTTPS, adapter)
        s.mount(SCHEME_HTTP, adapter)

        self._sync_session_cookies(s)
        return s

    @staticmethod
    def _is_expired_cert_error(exc: Exception) -> bool:
        msg = str(exc or "").lower()
        return "certificate has expired" in msg or "cert_has_expired" in msg

    @staticmethod
    def _clear_expired_ssl_pin() -> None:
        from core.services import app_logging, config_service

        if not config_service.get_itms_ssl_pin_sha256():
            return
        try:
            config_service.set_setting("network.itms_ssl_pin_sha256", "")
        except Exception:
            pass
        try:
            from governance.models import FeatureFlag
            FeatureFlag.objects.filter(key="setting.network.itms_ssl_pin_sha256").update(value="")
        except Exception:
            pass
        app_logging.event(
            "SSL",
            "Upstream ITMS certificate renewed and verified via trusted CA; cleared temporary SHA-256 pin",
            level=logging.INFO,
        )

    def _call_with_ssl_recovery(self, s: requests.Session, call_fn: Any) -> Any:
        """
        Execute an HTTP call on `s` with automatic handling for:
        1. Pinned cert rotated -> fall back to standard CA verification and clear stale pin on success.
        2. Expired upstream cert + configured admin pin -> mount pinned adapter and retry once.
        """
        try:
            return call_fn(s)
        except requests.exceptions.SSLError as ssl_exc:
            if isinstance(s.adapters.get(SCHEME_HTTPS), _PinnedFingerprintHTTPAdapter):
                s.mount(SCHEME_HTTPS, self._build_standard_https_adapter())
                logger.info("Pinned SSL cert changed for %s; testing standard CA verification.", self.base_url)
                resp = call_fn(s)
                self._clear_expired_ssl_pin()
                return resp
            if self._mount_pinned_ssl_if_configured(s, ssl_exc):
                return call_fn(s)
            raise

    def _mount_pinned_ssl_if_configured(self, s: requests.Session, exc: Exception) -> bool:
        """
        If TLS failed strictly due to an expired upstream certificate and an administrator
        explicitly configured a matching SHA-256 fingerprint pin, re-mount HTTPS on `s`
        with `_PinnedFingerprintHTTPAdapter` so identity remains cryptographically pinned.
        """
        if not self._is_expired_cert_error(exc):
            return False
        from core.services import app_logging, config_service

        pin = config_service.get_itms_ssl_pin_sha256()
        if not pin:
            return False
        host = (urllib.parse.urlparse(self.base_url).hostname or "").strip().lower()
        if not host:
            return False
        # Avoid recursion if this session is already pinned to this exact fingerprint.
        current_adapter = s.adapters.get(SCHEME_HTTPS)
        if isinstance(current_adapter, _PinnedFingerprintHTTPAdapter) and current_adapter._pinned_sha256 == pin:
            return False

        retry_strategy = Retry(
            total=2,
            connect=2,
            read=0,
            backoff_factor=0.5,
            status_forcelist=[502, 503, 504],
            raise_on_status=False,
        )
        pinned_adapter = _PinnedFingerprintHTTPAdapter(
            pinned_sha256=pin,
            allowed_host=host,
            max_retries=retry_strategy,
            pool_connections=10,
            pool_maxsize=20,
        )
        s.mount(SCHEME_HTTPS, pinned_adapter)
        logger.warning(
            "Upstream ITMS certificate expired on %s; switched session to admin-pinned SHA-256 (%s...)",
            host,
            pin[:12],
        )
        app_logging.event(
            "SSL",
            "Using admin-pinned SHA-256 certificate fallback for expired ITMS TLS cert",
            level=logging.WARNING,
            host=host,
            pin_prefix=pin[:12],
        )
        return True

    def get_session(self) -> requests.Session:
        """Returns the persistent pooled requests.Session, creating or refreshing it if needed."""
        with self._session_lock:
            if self._session is None:
                self._session = self._create_requests_session()
            else:
                self._sync_session_cookies(self._session)
            return self._session

    def reset_session(self) -> None:
        """Closes and resets the pooled session, freeing sockets and connection state."""
        with self._session_lock:
            if self._session is not None:
                try:
                    self._session.close()
                except Exception:
                    pass
                self._session = None

    def close(self) -> None:
        """Cleanly closes active pooled HTTP connections."""
        self.reset_session()

    def _request_with_retry(
        self,
        method: str,
        url: str,
        max_attempts: int = 4,
        idempotency_key: Optional[str] = None,
        **kwargs
    ) -> requests.Response:
        """
        Executes an HTTP request using persistent connection pooling with automatic
        exponential backoff + jitter against TCP resets, transient network drops, and server errors.
        Optionally attaches a deterministic X-Idempotency-Key header.
        """
        from core.services import config_service

        if not config_service.is_itms_enabled():
            raise requests.RequestException("ITMS Master Switch is PAUSED. Remote network request aborted.")

        if self._breaker_active():
            self.breaker().check()  # raises CircuitOpenError (a ConnectionError) while ITMS is down

        if in_page_request() and method.upper() == "GET":
            max_attempts = min(max_attempts, PAGE_MAX_ATTEMPTS)
            page_limit = page_timeout_seconds()
            current = kwargs.get("timeout", self.timeout)
            kwargs["timeout"] = page_limit if not isinstance(current, (int, float)) else min(float(current), page_limit)

        try:
            resp = self._send_with_retries(method, url, max_attempts, idempotency_key, **kwargs)
        except requests.exceptions.SSLError:
            if self._breaker_active():
                self.breaker().release_probe()
            raise
        except (requests.exceptions.ConnectionError, ConnectionResetError,
                requests.exceptions.ChunkedEncodingError, requests.exceptions.Timeout) as exc:
            from core.services.circuit_breaker import CircuitOpenError
            if not isinstance(exc, CircuitOpenError):
                self.record_timeout(exc)
            raise
        except BaseException:
            # Not an outage (bad request, programming error...): free a half-open test slot.
            if self._breaker_active():
                self.breaker().release_probe()
            raise
        from core.services.circuit_breaker import OUTAGE_STATUS_CODES
        if resp.status_code in OUTAGE_STATUS_CODES:
            self.record_timeout(f"HTTP {resp.status_code} from {url}")
        else:
            self.record_success()
        self._note_if_signed_out(url, resp)
        return resp

    def _note_if_signed_out(self, url: str, resp) -> None:
        """ITMS sent a signed-in request to its login page: the sign-in has expired. Recorded on the
        session so the person is asked to sign in again and background sync stops using it."""
        try:
            final_url = str(getattr(resp, "url", "") or "")
            if URL_PATH_LOGIN in url or URL_PATH_LOGIN not in final_url:
                return
            session_data = self.session_store.session
            if not session_data.is_authenticated:
                return
            session_data.is_authenticated = False
            session_data.last_status_message = "Session expired on ITMS server. Please sign in again."
            self.session_store.save(session_data)
            logger.warning("ITMS sign-in expired for %s.", session_data.user_email or "this session")
        except Exception as exc:  # bookkeeping must never fail the request
            logger.debug("Could not record ITMS sign-out: %s", exc)

    def _send_with_retries(self, method: str, url: str, max_attempts: int,
                           idempotency_key: Optional[str], **kwargs) -> requests.Response:
        import random
        last_exc = None
        headers = kwargs.setdefault("headers", {})
        if idempotency_key:
            headers.setdefault("X-Idempotency-Key", idempotency_key)
        if headers.get("X-Requested-With") == "XMLHttpRequest":
            headers.setdefault("Sec-Fetch-Dest", "empty")
            headers.setdefault("Sec-Fetch-Mode", "cors")
            headers.setdefault("Sec-Fetch-Site", "same-origin")
        else:
            headers.setdefault("Sec-Fetch-Dest", "document")
            headers.setdefault("Sec-Fetch-Mode", "navigate")
            headers.setdefault("Sec-Fetch-Site", "same-origin")
            headers.setdefault("Sec-Fetch-User", "?1")
            headers.setdefault("Upgrade-Insecure-Requests", "1")

        s = self.get_session()

        for attempt in range(1, max_attempts + 1):
            try:
                if "timeout" not in kwargs:
                    kwargs["timeout"] = self.timeout
                verb = method.lower()
                resp = self._call_with_ssl_recovery(
                    s,
                    lambda sess: (getattr(sess, verb, None) or (lambda u, **kw: sess.request(method, u, **kw)))(url, **kwargs),
                )

                # Retry on transient server errors or rate limits
                if resp.status_code == 429 and attempt < max_attempts:
                    retry_after = resp.headers.get("Retry-After")
                    sleep_time = None
                    if retry_after:
                        try:
                            sleep_time = float(retry_after)
                        except (ValueError, TypeError):
                            pass
                    if sleep_time is None:
                        sleep_time = min(30.0, (2 ** attempt) * 2.0 + random.uniform(0.5, 1.5))
                    else:
                        sleep_time = min(60.0, max(1.0, sleep_time))
                    if in_page_request() and method.upper() == "GET" and sleep_time > PAGE_MAX_SLEEP_SECONDS:
                        return resp   # a page never waits out ITMS's "slow down": answer now
                    logger.warning(
                        "ITMS WebApp rate limit reached (HTTP 429) on %s (attempt %d/%d). Backing off for %.2fs...",
                        url, attempt, max_attempts, sleep_time
                    )
                    time.sleep(sleep_time)
                    continue

                if resp.status_code in (502, 503, 504) and attempt < max_attempts:
                    sleep_time = min(10.0, (2 ** (attempt - 1)) + random.uniform(0.1, 0.5))
                    if in_page_request() and method.upper() == "GET":
                        sleep_time = min(sleep_time, PAGE_MAX_SLEEP_SECONDS)
                    logger.warning(
                        "ITMS WebApp server error HTTP %d on %s (attempt %d/%d). Retrying in %.2fs...",
                        resp.status_code, url, attempt, max_attempts, sleep_time
                    )
                    time.sleep(sleep_time)
                    continue

                return resp
            except requests.exceptions.SSLError:
                # Never sleep/retry on broken TLS certificates; _call_with_ssl_recovery already handled pin/CA transitions.
                raise
            except (requests.exceptions.ConnectionError, ConnectionResetError, requests.exceptions.ChunkedEncodingError, requests.exceptions.Timeout) as exc:
                last_exc = exc
                # Reset connection pool on socket drop/reset before retrying
                self.reset_session()
                s = self.get_session()
                import sys
                is_test_runner = getattr(settings, "TESTING", False) or any("test" in arg for arg in sys.argv)
                if is_test_runner and isinstance(s, requests.Session):
                    raise
                # Do not compound 4x full read timeouts when upstream is hanging
                if isinstance(exc, requests.exceptions.Timeout) and attempt >= 2:
                    raise
                sleep_time = min(10.0, (2 ** (attempt - 1)) + random.uniform(0.1, 0.5))
                logger.warning(
                    "ITMS WebApp connection issue (attempt %d/%d) on %s: %s. Re-pooling session and retrying in %.2fs...",
                    attempt, max_attempts, url, exc, sleep_time
                )
                if attempt < max_attempts:
                    time.sleep(sleep_time)
                    continue
                raise
            except requests.exceptions.RequestException:
                raise
        if last_exc:
            raise last_exc

    # ──────────────────────────────────────────────────────────────────────────
    # Diagnostic / Connectivity (Rate-Limit Friendly)
    # ──────────────────────────────────────────────────────────────────────────

    def test_connection(
        self,
        force: bool = False,
        max_age_seconds: Optional[float] = None,
    ) -> Dict[str, Any]:
        """
        Performs a lightweight reachability check against the ITMS base URL.
        Rate-limited with a cooldown (default: 120s) to prevent spamming upstream ITMS
        with rapid HTTP pings from client heartbeat intervals.
        """
        ttl = max_age_seconds if max_age_seconds is not None else self._CONNECTION_CACHE_TTL

        # 1. Master Switch Protection Guard
        from core.services import config_service
        if not config_service.is_itms_enabled():
            return {
                "success": True,
                "cached": True,
                "paused": True,
                "status_code": 200,
                "latency_ms": 0.0,
                "server": "offline-cache",
                "url": self.base_url,
                "message": "ITMS Master Switch is PAUSED. Upstream reachability probes skipped.",
                "error": "",
            }

        # 2. Return cached reachability if valid and not forced
        now = time.time()
        if not force and ttl > 0:
            with self._connection_cache_lock:
                if self._connection_cache and (now - self._connection_cache_time) < ttl:
                    cached = dict(self._connection_cache)
                    cached["cached"] = True
                    cached["cache_age_seconds"] = round(now - self._connection_cache_time, 1)
                    return cached

        # 3. Circuit breaker check
        if self.is_circuit_open():
            with self._connection_cache_lock:
                if self._connection_cache:
                    cached = dict(self._connection_cache)
                    cached["cached"] = True
                    cached["circuit_open"] = True
                    return cached
            return {
                "success": False,
                "status_code": 0,
                "error": self.breaker().message(),
                "url": self.base_url,
                "circuit_open": True,
                "cached": False,
            }

        # 4. Live reachability probe
        start = time.time()
        probe_url = f"{self.base_url}{URL_PATH_LOGIN}"
        try:
            s = self.get_session()
            resp = self._call_with_ssl_recovery(
                s,
                lambda sess: sess.get(probe_url, timeout=self.timeout, allow_redirects=False),
            )
            elapsed_ms = round((time.time() - start) * 1000, 1)
            is_ok = resp.status_code in (200, 301, 302, 303, 307, 308)
            server = resp.headers.get("Server", "nginx")
            result = {
                "success": is_ok,
                "status_code": resp.status_code,
                "latency_ms": elapsed_ms,
                "server": server,
                "url": self.base_url,
                "message": f"Server reached in {elapsed_ms}ms (HTTP {resp.status_code}, {server})",
                "error": "" if is_ok else f"HTTP Status {resp.status_code}",
                "cached": False,
            }
            with self._connection_cache_lock:
                ITMSWebClient._connection_cache = dict(result)
                ITMSWebClient._connection_cache_time = time.time()
            if is_ok:
                self.record_success()
            return result
        except requests.exceptions.SSLError as exc:
            err_result = {
                "success": False,
                "status_code": 0,
                "error": f"SSL Certificate Error: {exc}",
                "url": self.base_url,
                "cached": False,
            }
            with self._connection_cache_lock:
                ITMSWebClient._connection_cache = dict(err_result)
                ITMSWebClient._connection_cache_time = time.time()
            return err_result
        except requests.exceptions.RequestException as exc:
            # Fallback probe directly to base_url without following heavy redirects
            try:
                s = self.get_session()
                resp = s.get(self.base_url, timeout=min(self.timeout, 10), allow_redirects=False)
                elapsed_ms = round((time.time() - start) * 1000, 1)
                is_ok = resp.status_code in (200, 301, 302, 303, 307, 308)
                if is_ok:
                    fb_result = {
                        "success": True,
                        "status_code": resp.status_code,
                        "latency_ms": elapsed_ms,
                        "server": resp.headers.get("Server", "nginx"),
                        "url": self.base_url,
                        "message": f"Server reached in {elapsed_ms}ms (HTTP {resp.status_code})",
                        "error": "",
                        "cached": False,
                    }
                    with self._connection_cache_lock:
                        ITMSWebClient._connection_cache = dict(fb_result)
                        ITMSWebClient._connection_cache_time = time.time()
                    self.record_success()
                    return fb_result
            except Exception:
                pass
            conn_err = {
                "success": False,
                "status_code": 0,
                "error": f"Connection Error: {exc}",
                "url": self.base_url,
                "cached": False,
            }
            with self._connection_cache_lock:
                ITMSWebClient._connection_cache = dict(conn_err)
                ITMSWebClient._connection_cache_time = time.time()
            self.record_timeout(exc)
            return conn_err

    # ──────────────────────────────────────────────────────────────────────────
    # Session Verification (With Rate-Limit Cooldown)
    # ──────────────────────────────────────────────────────────────────────────

    def verify_session(self, force: bool = False, max_age_seconds: int = 300) -> Dict[str, Any]:
        """
        Validates the active session against ITMS WebApp.
        Uses rate-limiting cooldown to avoid reaching API/request limits:
        if verified within `max_age_seconds` and not `force`, returns cached status.
        """
        session_data = self.session_store.session

        if not session_data.is_cookie_valid():
            return {
                "valid": False,
                "cached": False,
                "error": "No active session cookies found. Please sign in.",
                "session": session_data.to_dict(),
            }

        # Rate-limiting check
        if not force and session_data.is_recently_verified(max_age_seconds=max_age_seconds):
            return {
                "valid": session_data.is_authenticated,
                "cached": True,
                "message": f"Session verified (cached {int(time.time() - session_data.last_verified_at)}s ago).",
                "session": session_data.to_dict(),
            }

        from core.services import config_service
        if not config_service.is_itms_enabled():
            return {
                "valid": session_data.is_authenticated,
                "cached": True,
                "paused": True,
                "message": "ITMS Master Switch is PAUSED. Remote reachability check skipped; using offline session state.",
                "session": session_data.to_dict(),
            }

        s = self.get_session()
        try:
            # Fast lightweight probe: /site/login responds 302 in ~200ms when session is authenticated,
            # avoiding the heavy 13+ second dashboard render on https://stock.itms.ug/
            login_probe = s.get(f"{self.base_url}{URL_PATH_LOGIN}", timeout=self.timeout, allow_redirects=False)
            if login_probe.status_code in (301, 302) and URL_PATH_LOGIN not in login_probe.headers.get("Location", ""):
                session_data.is_authenticated = True
                session_data.last_verified_at = time.time()
                session_data.last_status_message = "Session successfully verified against ITMS WebApp."
                self.session_store.save(session_data)
                return {
                    "valid": True,
                    "cached": False,
                    "message": "Session successfully verified against ITMS WebApp.",
                    "session": session_data.to_dict(),
                }
            elif login_probe.status_code == 200 and ("login-form" in login_probe.text or "Login" in login_probe.text):
                session_data.is_authenticated = False
                session_data.last_status_message = "Session has expired on ITMS server."
                self.session_store.save(session_data)
                return {
                    "valid": False,
                    "cached": False,
                    "error": "Session has expired on ITMS WebApp. Please sign in again.",
                    "session": session_data.to_dict(),
                }

            # Fallback to full root index check if login probe was inconclusive
            resp = s.get(f"{self.base_url}/", timeout=self.timeout, allow_redirects=True)
            # If redirected to /site/login, session is expired
            if URL_PATH_LOGIN in resp.url or ("Login" in resp.text and "login-form" in resp.text):
                session_data.is_authenticated = False
                session_data.last_status_message = "Session has expired on ITMS server."
                self.session_store.save(session_data)
                return {
                    "valid": False,
                    "cached": False,
                    "error": "Session has expired on ITMS WebApp. Please sign in again.",
                    "session": session_data.to_dict(),
                }

            if resp.status_code == 200:
                # Extract fresh CSRF token if present
                csrf_token = self._extract_csrf_from_html(resp.text)
                if csrf_token:
                    session_data.csrf_token = csrf_token

                # Extract user UUID if present in profile link
                user_uuid = self._extract_user_uuid_from_html(resp.text)
                if user_uuid:
                    session_data.user_uuid = user_uuid

                # Update cookies from response
                new_cookies = s.cookies.get_dict()
                if new_cookies:
                    session_data.cookies.update(new_cookies)

                session_data.is_authenticated = True
                session_data.last_verified_at = time.time()
                session_data.last_status_message = "Session is active and valid."
                self.session_store.save(session_data)

                return {
                    "valid": True,
                    "cached": False,
                    "message": "Session successfully verified against ITMS WebApp.",
                    "session": session_data.to_dict(),
                }

            return {
                "valid": False,
                "cached": False,
                "error": f"Verification received unexpected HTTP status {resp.status_code}",
                "session": session_data.to_dict(),
            }

        except requests.exceptions.RequestException as exc:
            return {
                "valid": False,
                "cached": False,
                "error": f"Failed to reach ITMS WebApp for verification: {exc}",
                "session": session_data.to_dict(),
            }

    # ──────────────────────────────────────────────────────────────────────────
    # Authentication (Login & Logout)
    # ──────────────────────────────────────────────────────────────────────────

    def login(
        self,
        email: str,
        password: str,
        remember_me: bool = True,
    ) -> Tuple[bool, str, Dict[str, Any]]:
        """
        Executes Yii2 form login against /site/login.
        Flow:
          1. GET /site/login to acquire CSRF cookie and form token.
          2. POST /site/login with form payload.
          3. Inspect response: HTTP 302 Found = Success; HTTP 200 = Parse validation error.
        """
        email = (email or "").strip()
        password = password or ""

        from core.services import config_service
        if not config_service.is_itms_enabled():
            return False, "ITMS Master Switch is PAUSED. Remote login suspended.", {"paused": True}

        if not email or not password:
            return False, "Email and password are required.", {}

        safe_base = normalize_itms_url(self.base_url)
        parsed_base = urllib.parse.urlsplit(safe_base)
        host = (parsed_base.hostname or "").lower()
        if not host or not re.match(r"^[a-zA-Z0-9.-]+$", host):
            return False, "Invalid ITMS base URL specified.", {}
        port = f":{parsed_base.port}" if parsed_base.port else ""
        scheme = "https" if parsed_base.scheme == "https" else "http"
        safe_origin = f"{scheme}://{host}{port}"
        login_url = f"{safe_origin}/site/login" 

        s = self._create_requests_session()
        s.cookies.clear()

        try:
            # Step 1: Initial GET to acquire CSRF token
            get_resp = self._call_with_ssl_recovery(
                s,
                lambda sess: sess.get(login_url, timeout=self.timeout),
            )
            if get_resp.status_code != 200:
                return False, f"Could not load login page (HTTP {get_resp.status_code}).", {}

            csrf_token = self._extract_csrf_from_html(get_resp.text)
            if not csrf_token:
                # Fallback to cookie if present
                csrf_token = s.cookies.get("_csrf-frontend", "")

            # Step 2: POST form login
            post_headers = {
                "Content-Type": "application/x-www-form-urlencoded",
                "Referer": login_url,
                "Origin": safe_origin,
            }
            form_data = {
                "_csrf-frontend": csrf_token,
                "LoginForm[email]": email,
                "LoginForm[password]": password,
            }
            if remember_me:
                form_data["LoginForm[rememberMe]"] = "on"

            post_resp = s.post(
                login_url,
                data=form_data,
                headers=post_headers,
                timeout=self.timeout,
                allow_redirects=False,  # Don't auto-follow so we can catch 302
            )

            # Step 3: Evaluate response
            if post_resp.status_code == 302:
                # Login succeeded!
                cookies_dict = s.cookies.get_dict()
                identity_cookie = cookies_dict.get("_identity-frontend", "")

                # Extract user UUID from cookie
                user_uuid = self._extract_uuid_from_cookie(identity_cookie)

                # Save session
                expires_at = time.time() + (2592000 if remember_me else 86400)
                session_data = ITMSWebSessionData(
                    base_url=self.base_url,
                    user_email=email,
                    user_uuid=user_uuid,
                    cookies=cookies_dict,
                    csrf_token=csrf_token,
                    is_authenticated=True,
                    saved_at=time.time(),
                    expires_at=expires_at,
                    last_verified_at=time.time(),
                    last_status_message=f"Connected as {email}",
                )
                self.session_store.save(session_data)
                self.reset_session()
                logger.info("Successfully authenticated to ITMS WebApp as %s", email)
                try:
                    self.fetch_warehouses_from_itms()
                except Exception as wh_err:
                    logger.warning("Auto-sync warehouses on login notice: %s", wh_err)
                return True, f"Successfully authenticated as {email}.", session_data.to_dict()

            elif post_resp.status_code == 200:
                # Login failed: extract error from response HTML
                err_match = re.search(r'<div class="invalid-feedback">([^<]+)</div>', post_resp.text)
                if err_match and err_match.group(1).strip():
                    err_msg = err_match.group(1).strip()
                elif "Incorrect username or password" in post_resp.text:
                    err_msg = "Incorrect username or password."
                elif "Email cannot be blank" in post_resp.text:
                    err_msg = "Email cannot be blank."
                elif "Password cannot be blank" in post_resp.text:
                    err_msg = "Password cannot be blank."
                else:
                    err_msg = "Authentication failed. Please check your credentials."

                return False, err_msg, {}

            else:
                return False, f"Unexpected response from ITMS server (HTTP {post_resp.status_code}).", {}

        except requests.exceptions.SSLError as exc:
            return False, f"SSL Certificate Error: {exc}", {}
        except requests.exceptions.RequestException as exc:
            return False, f"Network error connecting to ITMS: {exc}", {}
        finally:
            try:
                s.close()
            except Exception:
                pass

    def logout(self) -> Tuple[bool, str]:
        """Safely terminates the ITMS WebApp session and clears stored cookies."""
        session_data = self.session_store.session
        if not session_data.cookies:
            self.session_store.clear()
            self.reset_session()
            return True, "No active session to terminate."

        s = self.get_session()
        logout_url = f"{self.base_url}/site/logout"
        csrf_token = session_data.csrf_token

        try:
            headers = {
                "Content-Type": "application/x-www-form-urlencoded",
                "Referer": f"{self.base_url}/",
                "Origin": self.base_url,
            }
            form_data = {"_csrf-frontend": csrf_token} if csrf_token else {}
            s.post(logout_url, data=form_data, headers=headers, timeout=self.timeout)
        except Exception as exc:
            logger.warning("Logout request to ITMS encountered error (clearing local session anyway): %s", exc)
        finally:
            self.session_store.clear()
            self.reset_session()

        return True, "Successfully logged out of ITMS WebApp."

    # ──────────────────────────────────────────────────────────────────────────
    # Read-Only Inspection & Verification Proof (Safe Mode: ZERO writes)
    # ──────────────────────────────────────────────────────────────────────────

    def fetch_read_only_dashboard(self) -> Dict[str, Any]:
        """
        Safely fetches the ITMS Dashboard (GET /) to verify access and metadata.
        Zero data modification requests are performed.
        """
        session_data = self.session_store.session
        if not session_data.is_cookie_valid():
            return {
                "success": False,
                "error": "Session cookies invalid or missing. Please sign in first.",
            }

        s = self.get_session()
        try:
            resp = s.get(f"{self.base_url}/", timeout=self.timeout)
            if resp.status_code != 200:
                return {
                    "success": False,
                    "error": f"Dashboard returned HTTP {resp.status_code}",
                }

            html = resp.text
            title_match = re.search(r"<title>(.*?)</title>", html, re.IGNORECASE)
            title = title_match.group(1).strip() if title_match else "Unknown"

            profile_uuid = self._extract_user_uuid_from_html(html) or session_data.user_uuid

            # Detect accessible modules from navigation
            modules = []
            if "/installation-orders/index" in html:
                modules.append("Installation Orders (/installation-orders/index)")
            if "/installation-kits" in html:
                modules.append("Installation Kits (/installation-kits)")
            if "/user/" in html:
                modules.append(f"User Profile (/user/{profile_uuid}/main/information)")

            return {
                "success": True,
                "url": f"{self.base_url}/",
                "page_title": title,
                "user_uuid": profile_uuid,
                "user_email": session_data.user_email,
                "accessible_modules": modules,
                "server_time": resp.headers.get("Date", "Unknown"),
                "status_message": f"Dashboard verified: {title}",
            }
        except requests.exceptions.RequestException as exc:
            return {"success": False, "error": f"Connection error: {exc}"}

    def fetch_read_only_orders_preview(self) -> Dict[str, Any]:
        """
        Safely fetches the Installation Orders page (GET /installation-orders/index)
        to inspect table structure and confirm connectivity. Pure GET request.
        """
        session_data = self.session_store.session
        if not session_data.is_cookie_valid():
            return {
                "success": False,
                "error": "Session cookies invalid or missing. Please sign in first.",
            }

        s = self.get_session()
        url = f"{self.base_url}/installation-orders/index"
        try:
            resp = s.get(url, timeout=self.timeout)
            if resp.status_code != 200:
                return {
                    "success": False,
                    "error": f"Orders page returned HTTP {resp.status_code}",
                }

            html = resp.text
            title_match = re.search(r"<title>(.*?)</title>", html, re.IGNORECASE)
            title = title_match.group(1).strip() if title_match else "Orders"

            # Parse table column headers if a table exists
            headers = re.findall(r"<th[^>]*>(.*?)</th>", html, re.DOTALL | re.IGNORECASE)
            clean_headers = [re.sub(r"<[^>]+>", "", h).strip() for h in headers if h.strip()]

            return {
                "success": True,
                "url": url,
                "page_title": title,
                "table_headers": clean_headers[:10],
                "status_message": f"Fitment Orders module verified reachable ({len(clean_headers)} columns detected)",
            }
        except requests.exceptions.RequestException as exc:
            return {"success": False, "error": f"Connection error: {exc}"}

    def fetch_installation_orders(
        self,
        page: int = 1,
        search_params: Optional[Any] = None,
        archive: bool = False,
    ) -> Dict[str, Any]:
        """
        Safely fetches installation orders from https://stock.itms.ug/installation-orders/index
        or from the completed archive https://stock.itms.ug/installation-orders/archive.

        Supports pagination (?page=2, ?page=3...) and search filters:
          - registration_number: 'UMA 835DS' or 'UMA835DS'
          - vin: 'LC6PCJBJ8S0052136'
          - old_registration_number: string
          - status: '1' (Ready), '2' (Under installation), '3' (Ready for approve), '4' (Installed), '5' (Defected), '6' (Confirmation)
          - service_type: '1' (First Time Registration), '2' (Post Registration)
          - warehouse_id: UUID string
          - Can also accept a full ITMS URL or query string directly!
        """
        session_data = self.session_store.session
        if not session_data.is_cookie_valid():
            return {
                "success": False,
                "error": "Session cookies invalid or missing. Please sign in first.",
                "orders": [],
                "page": page,
                "is_archive": archive,
            }

        # If search_params is a string (e.g. full URL or query string), parse it automatically
        if isinstance(search_params, str):
            raw_str = search_params.strip()
            if "/archive" in raw_str:
                archive = True
            if raw_str.startswith((SCHEME_HTTP, SCHEME_HTTPS)) or "?" in raw_str or "=" in raw_str:
                parsed = urllib.parse.urlparse(raw_str)
                qs = urllib.parse.parse_qs(parsed.query if parsed.query else raw_str)
                search_params = {k: v[0] if isinstance(v, list) and len(v) == 1 else v for k, v in qs.items()}
                if "page" in search_params and page == 1:
                    try:
                        page = int(search_params["page"])
                    except ValueError:
                        pass
            elif re.search(r"PO-([A-Za-z0-9]+)-", raw_str, re.IGNORECASE):
                po_m = re.search(r"PO-([A-Za-z0-9]+)-", raw_str, re.IGNORECASE)
                search_params = {"registration_number": po_m.group(1)}
            elif re.search(r"PO-[A-Z0-9]+", raw_str, re.IGNORECASE) or (len(raw_str) == 6 and raw_str.isdigit()):
                search_params = {"order_number": raw_str.lstrip("#")}
            elif re.match(r"^(\d{2})[./-](\d{2})[./-](?:20)?(\d{2})$", raw_str) or re.match(r"^\d{4}-\d{2}-\d{2}$", raw_str) or raw_str.upper() in ("TODAY", "ALL", "NONE"):
                search_params = None
            else:
                search_params = {"registration_number": raw_str}

        endpoint_path = "/installation-orders/archive" if archive else "/installation-orders/index"
        url = f"{self.base_url}{endpoint_path}"

        query_params = {}
        if page > 1:
            query_params["page"] = page

        if search_params and isinstance(search_params, dict):
            # If search_params has order_number starting with PO-..., extract registration_number
            if "order_number" in search_params and "registration_number" not in search_params:
                raw_ord = str(search_params["order_number"]).strip()
                po_m = re.search(r"PO-([A-Za-z0-9]+)-", raw_ord, re.IGNORECASE)
                if po_m:
                    search_params = dict(search_params)
                    search_params["registration_number"] = po_m.group(1)

            for k, v in search_params.items():
                if v is None or v == "":
                    continue
                v_str = str(v).strip()
                if not v_str:
                    continue
                if k in ("registration_number", "InstallationOrderSearch[registration_number]"):
                    # Standard Ugandan vehicle/motorcycle plate: 3 letters + space + 3 digits + 1-2 letters (e.g. UMA 946DQ)
                    # ITMS WebApp database stores plates WITH space ("UMA 946DQ").
                    # If operator types unspaced "UMA946DQ", format it to "UMA 946DQ" so ITMS SQL matches.
                    m = re.match(r"^([A-Za-z]{3})\s*(\d{3}[A-Za-z]{1,2})$", v_str)
                    formatted_plate = f"{m.group(1).upper()} {m.group(2).upper()}" if m else v_str
                    query_params["InstallationOrderSearch[registration_number]"] = formatted_plate
                elif k in ("vin", "old_registration_number", "status", "service_type", "warehouse_id", "order_number"):
                    query_params[f"InstallationOrderSearch[{k}]"] = v_str
                elif k.startswith("InstallationOrderSearch["):
                    query_params[k] = v_str
                else:
                    query_params[k] = v_str

        try:
            resp = self._request_with_retry("GET", url, params=query_params, timeout=self.timeout)
            if resp.status_code != 200:
                return {
                    "success": False,
                    "error": f"Orders endpoint returned HTTP {resp.status_code}",
                    "orders": [],
                    "page": page,
                    "is_archive": archive,
                }

            html = resp.text

            # Parse headers
            th_matches = re.findall(r"<th[^>]*>(.*?)</th>", html, re.DOTALL | re.IGNORECASE)
            headers = [re.sub(r"<[^>]+>", "", th).strip() for th in th_matches if th.strip()]

            # Parse table rows
            pattern = r'<tr[^>]*data-url=["\']([^"\']+)["\'][^>]*>(.*?)</tr>'
            tr_matches = re.findall(pattern, html, re.DOTALL | re.IGNORECASE)

            orders = []
            for action_url, row_html in tr_matches:
                tds = re.findall(r"<td[^>]*>(.*?)</td>", row_html, re.DOTALL | re.IGNORECASE)
                clean_tds = [re.sub(r"<[^>]+>", "", td).strip() for td in tds]
                if clean_tds:
                    key_match = re.search(r"id=([0-9a-fA-F-]+)", action_url)
                    order_key = key_match.group(1) if key_match else ""

                    wh_match = re.search(r"/warehouse/([0-9a-fA-F-]+)/", row_html)
                    warehouse_id = wh_match.group(1) if wh_match else ""

                    is_row_archived = bool(archive)

                    order_num = clean_tds[0] if len(clean_tds) > 0 else ""
                    sales_order = clean_tds[1] if len(clean_tds) > 1 else ""
                    service_type = clean_tds[2] if len(clean_tds) > 2 else ""
                    vin = clean_tds[3] if len(clean_tds) > 3 else ""
                    reg_number = clean_tds[4] if len(clean_tds) > 4 else ""
                    old_reg = clean_tds[5] if len(clean_tds) > 5 else ""
                    warehouse = clean_tds[6] if len(clean_tds) > 6 else ""

                    if is_row_archived:
                        order_status = clean_tds[7] if len(clean_tds) > 7 else ""
                        registration_status = clean_tds[8] if len(clean_tds) > 8 else ""
                        officer = clean_tds[9] if len(clean_tds) > 9 else ""
                        installation_date = clean_tds[10] if len(clean_tds) > 10 else ""
                    else:
                        order_status = clean_tds[7] if len(clean_tds) > 7 else ""
                        registration_status = ""
                        officer = clean_tds[8] if len(clean_tds) > 8 else ""
                        installation_date = clean_tds[9] if len(clean_tds) > 9 else ""

                    orders.append({
                        "order_number": order_num,
                        "sales_order": sales_order,
                        "service_type": service_type,
                        "vin": vin,
                        "registration_number": reg_number,
                        "old_registration_number": old_reg,
                        "warehouse": warehouse,
                        "warehouse_id": warehouse_id,
                        "status": order_status,
                        "order_status": order_status,
                        "registration_status": registration_status,
                        "officer": officer,
                        "installation_date": installation_date,
                        "order_key": order_key,
                        "action_url": action_url,
                        "is_archived": is_row_archived,
                    })

            # Parse summary & pagination
            summary_match = re.search(r'<div[^>]*class=["\'][^"\']*summary[^"\']*["\'][^>]*>(.*?)</div>', html, re.DOTALL | re.IGNORECASE)
            summary_text = re.sub(r"<[^>]+>", "", summary_match.group(1)).strip() if summary_match else ""

            # Check next page link
            next_page_str = f"page={page + 1}"
            has_next = (next_page_str in html) or (len(orders) == 20)

            archive_label = "Archive" if archive else "Active"
            return {
                "success": True,
                "url": resp.url,
                "page": page,
                "count": len(orders),
                "orders": orders,
                "headers": headers,
                "has_next_page": has_next,
                "summary": summary_text,
                "is_archive": archive,
                "status_message": f"Successfully retrieved {len(orders)} {archive_label} order(s) on Page {page}.",
            }

        except requests.exceptions.SSLError as exc:
            logger.error("ITMS SSL certificate verification failed for %s: %s", url, exc)
            return {
                "success": False,
                "error": f"ITMS SSL certificate verification failed ({url}): {exc}",
                "orders": [],
                "page": page,
                "is_archive": archive,
            }
        except (requests.exceptions.ConnectionError, ConnectionResetError) as exc:
            logger.warning("Connection reset while fetching orders from %s: %s", url, exc)
            return {
                "success": False,
                "error": "Remote host temporarily closed connection (WinError 10054). Please retry.",
                "orders": [],
                "page": page,
                "is_archive": archive,
            }
        except requests.exceptions.RequestException as exc:
            return {"success": False, "error": f"Connection error: {exc}", "orders": [], "page": page, "is_archive": archive}

    def fetch_archive_orders(
        self,
        page: int = 1,
        search_params: Optional[Any] = None,
    ) -> Dict[str, Any]:
        """Convenience method to query the completed orders archive (/installation-orders/archive)."""
        return self.fetch_installation_orders(page=page, search_params=search_params, archive=True)

    def sync_orders_to_local_db(self, orders: List[Dict[str, Any]]) -> Dict[str, Any]:
        """
        Saves or updates fetched ITMS installation orders (active or archive) into the local Django database.
        Wrapped in transaction.atomic() for high-speed batching and zero SQLite reader lock contention.
        """
        from django.db import transaction
        with transaction.atomic():
            return self._sync_orders_to_local_db_atomic(orders)

    @_records_for_session("orders")
    def _sync_orders_to_local_db_atomic(self, orders: List[Dict[str, Any]]) -> Dict[str, Any]:
        from django.utils import timezone
        from django.db import models
        from core.models import InstallationOrder, VehicleInstallationPair, SubmissionAuditLog, EvidenceImage
        from core.services import bond_service
        from core.vision import normalizer

        created_count = 0
        updated_count = 0
        verified_installed_count = 0
        wh_lookup = bond_service.build_warehouse_code_lookup()

        session_obj = getattr(self.session_store, "session", None)
        email_val = getattr(session_obj, "user_email", "")
        uuid_val = getattr(session_obj, "user_uuid", "")
        curr_email = email_val.strip().lower() if isinstance(email_val, str) else ""
        curr_uuid = str(uuid_val) if isinstance(uuid_val, str) else ""

        for o in orders:
            order_num = o.get("order_number", "").strip()
            reg_num = o.get("registration_number", "").strip()
            if not order_num or not reg_num:
                continue

            canonical_reg = normalizer.canonicalize(reg_num) or reg_num.replace(" ", "").upper()
            is_archived = bool(o.get("is_archived", False))
            order_status = o.get("order_status") or o.get("status", "")
            action_url = o.get("action_url", "")

            # Determine local system status & active/archive flags
            is_installed = "installed" in order_status.lower()
            if is_archived:
                local_status = InstallationOrder.Status.INSTALLED if is_installed else InstallationOrder.Status.SUBMITTED
                is_active = False
                stage = "ARCHIVED"
            elif is_installed:
                local_status = InstallationOrder.Status.INSTALLED
                is_archived = True
                is_active = False
                stage = "ARCHIVED"
            elif "approve" in order_status.lower():
                local_status = InstallationOrder.Status.SUBMITTED
                is_active = True
                is_archived = False
            else:
                local_status = InstallationOrder.Status.PENDING
                is_active = True
                is_archived = False

            if not is_archived:
                if "/confirmation" in action_url:
                    stage = "STAGE_3_CONFIRMATION"
                elif "/approve" in action_url:
                    stage = "STAGE_2_APPROVE"
                elif "/installation" in action_url:
                    stage = "STAGE_1_INSTALLATION"
                else:
                    stage = "STAGE_UNKNOWN"

            wh_name = o.get("warehouse", "")
            wh_id = o.get("warehouse_id", "")
            resolved_facility = bond_service.resolve_facility_code(
                warehouse_name=wh_name,
                warehouse_id=wh_id,
                account_email=curr_email,
                lookup=wh_lookup,
            )

            defaults = {
                "registration_number": canonical_reg,
                "sales_order": o.get("sales_order", ""),
                "service_type": o.get("service_type", ""),
                "vin": o.get("vin", ""),
                "old_registration_number": o.get("old_registration_number", ""),
                "warehouse_name": wh_name,
                "warehouse_id": wh_id,
                "facility_code": resolved_facility,
                "order_status": order_status,
                "registration_status": o.get("registration_status", ""),
                "installation_officer": o.get("officer", ""),
                "installation_date": o.get("installation_date", ""),
                "itms_order_uuid": o.get("order_key", ""),
                "itms_action_url": action_url,
                "is_archived": is_archived,
                "is_active_on_itms": is_active,
                "itms_stage": stage,
                "status": local_status,
                "last_synced_at": timezone.now(),
            }

            # The first account that synced an order stays its owner; later accounts are recorded in
            # OrderAccess (by the decorator), so ownership never flips between accounts.
            create_defaults = dict(defaults)
            if curr_email:
                create_defaults["account_email"] = curr_email
            if curr_uuid:
                create_defaults["account_uuid"] = curr_uuid

            obj, was_created = InstallationOrder.objects.update_or_create(
                order_number=order_num,
                defaults=defaults,
                create_defaults=create_defaults,
            )
            if not was_created and curr_email and not obj.account_email:
                InstallationOrder.all_accounts.filter(pk=obj.pk).update(account_email=curr_email,
                                                                         account_uuid=curr_uuid or obj.account_uuid)
            if was_created:
                created_count += 1
            else:
                updated_count += 1

            # Cross-verify and record audit trail for any matching vehicle pairs
            # ONLY when legitimately fetched from archive and confirmed as Installed!
            if is_archived and is_installed and local_status == InstallationOrder.Status.INSTALLED:
                verified_installed_count += 1
                pairs = list(VehicleInstallationPair.objects.filter(
                    order=obj,
                    is_deleted=False,
                ).select_related("front_image", "rear_image"))
                if not pairs and canonical_reg:
                    unlinked = VehicleInstallationPair.objects.filter(
                        order__isnull=True,
                        is_deleted=False,
                        registration_number_detected=canonical_reg,
                    ).select_related("front_image", "rear_image").first()
                    if unlinked:
                        pairs = [unlinked]
                now = timezone.now()
                for pair in pairs:
                    if pair.verification_status != VehicleInstallationPair.VerificationStatus.SUBMITTED:
                        pair.verification_status = VehicleInstallationPair.VerificationStatus.SUBMITTED
                        pair.submitted_at = pair.submitted_at or now
                        pair.order = obj
                        pair.save(update_fields=["verification_status", "order", "submitted_at"])
                        for img in (pair.front_image, pair.rear_image):
                            if img and img.status != EvidenceImage.Status.SUBMITTED:
                                img.status = EvidenceImage.Status.SUBMITTED
                                img.submitted_at = img.submitted_at or now
                                img.save(update_fields=["status", "submitted_at"])
                        SubmissionAuditLog.objects.create(
                            pair=pair,
                            action=SubmissionAuditLog.Action.ARCHIVE_VERIFY,
                            result=SubmissionAuditLog.ResultStatus.SUCCESS,
                            message=(
                                f"Confirmed Installed in ITMS Archive: {order_num} "
                                f"(Date: {o.get('installation_date', 'N/A')}, Officer: {o.get('officer', 'N/A')})"
                            ),
                        )

        return {
            "created": created_count,
            "updated": updated_count,
            "installed_verified": verified_installed_count,
            "total": len(orders),
        }

    def parse_warehouses_html(self, html: str) -> List[Dict[str, Any]]:
        """
        Parses ITMS Warehouses table HTML from https://stock.itms.ug/warehouses.
        Extracts row UUIDs (data-key), transaction URLs (data-url), and facility columns:
        [#, Name, Address, Zip, City, Designation number, Company, Status, Group, Created date].
        """
        if not html:
            return []

        rows = re.findall(r'<tr([^>]*)>(.*?)</tr>', html, re.DOTALL | re.IGNORECASE)
        warehouses: List[Dict[str, Any]] = []

        for tr_attrs, row_html in rows:
            tds = re.findall(r'<td[^>]*>(.*?)</td>', row_html, re.DOTALL | re.IGNORECASE)
            clean_tds = [re.sub(r'<[^>]+>', '', td).strip() for td in tds]
            if not clean_tds:
                continue

            key_match = re.search(r'data-key=["\']([^"\']+)["\']', tr_attrs)
            url_match = re.search(r'data-url=["\']([^"\']+)["\']', tr_attrs)
            wh_uuid = key_match.group(1).strip() if key_match else ""
            detail_url = url_match.group(1).strip() if url_match else ""

            if not wh_uuid and detail_url:
                u_m = re.search(r'/warehouse/([0-9a-fA-F-]+)/', detail_url)
                if u_m:
                    wh_uuid = u_m.group(1).strip()

            if len(clean_tds) >= 2:
                # Standard ITMS Warehouses grid view columns:
                # 0: #, 1: Name, 2: Address, 3: Zip, 4: City, 5: Designation, 6: Company, 7: Status, 8: Group, 9: Created date
                name = clean_tds[1] if len(clean_tds) > 1 else clean_tds[0]
                addr = clean_tds[2] if len(clean_tds) > 2 else ""
                zip_c = clean_tds[3] if len(clean_tds) > 3 else ""
                city = clean_tds[4] if len(clean_tds) > 4 else "Kampala"
                desig = clean_tds[5] if len(clean_tds) > 5 else ""
                comp = clean_tds[6] if len(clean_tds) > 6 else "VGS LTD"
                status = clean_tds[7] if len(clean_tds) > 7 else "Active"
                grp = clean_tds[8] if len(clean_tds) > 8 else ""
                c_date = clean_tds[9] if len(clean_tds) > 9 else ""

                if not wh_uuid:
                    wh_uuid = _derive_facility_code(name, []).lower()

                warehouses.append({
                    "warehouse_uuid": wh_uuid,
                    "name": name,
                    "address": addr,
                    "zip_code": zip_c,
                    "city": city or "Kampala",
                    "designation_number": desig,
                    "company": comp or "VGS LTD",
                    "status": status or "Active",
                    "group_name": grp,
                    "created_date_itms": c_date,
                    "itms_url": detail_url,
                })

        return warehouses

    def _scrape_live_warehouses(self, url: str) -> list[tuple[str, str]]:
        if not self.session_store.session.is_cookie_valid():
            return []
        try:
            resp = self._request_with_retry("GET", url, timeout=self.timeout)
            if resp.status_code == 200:
                parser = _WarehouseHTMLParser()
                parser.feed(resp.text)
                return parser.extracted_facilities
        except Exception as exc:
            logger.warning("Error querying live ITMS warehouse options: %s", exc)
        return []

    @staticmethod
    def _collect_db_warehouses() -> list[tuple[str, str]]:
        collected = []
        try:
            from core.models import Warehouse, InstallationOrder, InstallationKit
            for wh in Warehouse.objects.all():
                collected.append((wh.name, wh.warehouse_uuid))
            for w in InstallationOrder.objects.exclude(warehouse_name="").values_list("warehouse_name", "warehouse_id"):
                collected.append((w[0], w[1] or ""))
            for wk in InstallationKit.objects.exclude(warehouse="").values_list("warehouse", flat=True).distinct():
                collected.append((wk, ""))
        except Exception as db_exc:
            logger.debug("Database warehouse query note: %s", db_exc)
        return collected

    def fetch_warehouses_from_itms(self) -> Dict[str, Any]:
        """
        Dynamically extracts bonded warehouse / installation facilities from ITMS WebApp.
        Queries https://stock.itms.ug/warehouses and https://stock.itms.ug/warehouses/ajax-search.
        Saves discovered facilities into the Warehouse database model, links FacilitySyncMetadata
        and OperatorITMSSession to the active warehouse, and persists to config.json.
        """
        import html as _html
        from core.models import Warehouse, FacilitySyncMetadata, OperatorITMSSession, OperatorProfile
        from core.services import config_service

        session_data = self.session_store.session
        warehouses_url = f"{self.base_url}/warehouses"
        ajax_url = f"{self.base_url}/warehouses/ajax-search?status[0]=10&status[1]=9"

        discovered_raw: List[Dict[str, Any]] = []

        # 1. Fetch live table from /warehouses
        if session_data.is_cookie_valid():
            try:
                resp = self._request_with_retry("GET", warehouses_url, timeout=self.timeout)
                if resp.status_code == 200:
                    parsed = self.parse_warehouses_html(resp.text)
                    discovered_raw.extend(parsed)
            except Exception as exc:
                logger.warning("Error fetching warehouses table from %s: %s", warehouses_url, exc)

            # 2. Also query Select2 AJAX search endpoint for any extra options
            try:
                ajax_resp = self._request_with_retry(
                    "GET",
                    ajax_url,
                    headers={"X-Requested-With": "XMLHttpRequest", "Accept": "application/json"},
                    timeout=self.timeout,
                )
                if ajax_resp.status_code == 200:
                    try:
                        ajax_data = ajax_resp.json()
                        results = ajax_data.get("results", []) if isinstance(ajax_data, dict) else (ajax_data if isinstance(ajax_data, list) else [])
                        existing_uuids = {w.get("warehouse_uuid") for w in discovered_raw if w.get("warehouse_uuid")}
                        for item in results:
                            wh_id = str(item.get("id") or "").strip()
                            text = str(item.get("text") or "").strip()
                            if wh_id and wh_id not in existing_uuids and text:
                                discovered_raw.append({
                                    "warehouse_uuid": wh_id,
                                    "name": text,
                                    "address": "",
                                    "zip_code": "",
                                    "city": "Kampala",
                                    "designation_number": "",
                                    "company": "VGS LTD",
                                    "status": "Active",
                                    "group_name": "",
                                    "created_date_itms": "",
                                    "itms_url": f"/warehouse/{wh_id}/transactions",
                                })
                                existing_uuids.add(wh_id)
                    except Exception as json_err:
                        logger.debug("Could not parse warehouses ajax JSON: %s", json_err)
            except Exception as exc:
                logger.debug("Error querying warehouses ajax endpoint: %s", exc)

        # 3. Fallback to order/kit scraping if live scrape returned nothing
        if not discovered_raw:
            fallback_opts = self._scrape_live_warehouses(f"{self.base_url}/installation-orders/index")
            for lbl, val in fallback_opts:
                discovered_raw.append({
                    "warehouse_uuid": val or _derive_facility_code(lbl, []).lower(),
                    "name": lbl,
                    "address": "",
                    "zip_code": "",
                    "city": "Kampala",
                    "designation_number": "",
                    "company": "VGS LTD",
                    "status": "Active",
                    "group_name": "",
                    "created_date_itms": "",
                    "itms_url": "",
                })

        # Only fall back to DB-discovered warehouses if live ITMS returned nothing,
        # so one bond's local DB records never leak into another account's live warehouse list.
        if not discovered_raw:
            for name_val, id_val in self._collect_db_warehouses():
                clean_n = _html.unescape(str(name_val or "")).strip()
                if clean_n and not any(w["name"].strip().upper() == clean_n.upper() for w in discovered_raw):
                    discovered_raw.append({
                        "warehouse_uuid": id_val or _derive_facility_code(clean_n, []).lower(),
                        "name": clean_n,
                        "address": "",
                        "zip_code": "",
                        "city": "Kampala",
                        "designation_number": "",
                        "company": "VGS LTD",
                        "status": "Active",
                        "group_name": "",
                        "created_date_itms": "",
                        "itms_url": "",
                    })

        # 4. Default bonds fallback if completely empty
        if not discovered_raw:
            default_bonds = config_service.DEFAULT_CONFIG["bond"]["available_bonds"]
            for b in default_bonds:
                discovered_raw.append({
                    "warehouse_uuid": b.get("warehouse_id", b["code"].lower()),
                    "name": b["name"],
                    "address": "",
                    "zip_code": "",
                    "city": "Kampala",
                    "designation_number": "",
                    "company": "VGS LTD",
                    "status": "Active",
                    "group_name": "",
                    "created_date_itms": "",
                    "itms_url": "",
                })

        # 5. Save/Update records in Warehouse model & build unified list
        existing_codes: List[str] = []
        facility_list: List[Dict[str, Any]] = []
        created_wh_count = 0
        updated_wh_count = 0

        # Current active bond code from user profile, config or session
        current_active = config_service.get_active_bond()
        current_active_code = ""
        if self.user and getattr(self.user, "is_authenticated", False):
            try:
                prof = OperatorProfile.objects.filter(user=self.user).first()
                if prof and prof.active_facility:
                    current_active_code = prof.active_facility.strip().upper()
            except Exception:
                pass

        if not current_active_code:
            current_active_code = current_active.get("code", "").upper()

        active_wh_instance: Optional[Warehouse] = None

        for item in discovered_raw:
            raw_name = _html.unescape(str(item.get("name") or "")).strip()
            if not raw_name or raw_name.lower() in ("all", "select warehouse", "any", "prompt", "--"):
                continue

            wh_uuid = str(item.get("warehouse_uuid") or "").strip()
            upper_name = raw_name.upper()

            # Codes: named companies always get their fixed code; any other warehouse keeps the code it
            # already has (bond memberships point at it), unless that code is taken in this sync.
            # Two warehouses in one sync never share a code.
            stored_code = ""
            if wh_uuid and not _named_bond_code(raw_name):
                stored_code = (Warehouse.objects.filter(warehouse_uuid=wh_uuid)
                               .values_list("code", flat=True).first() or "").strip().upper()
            if stored_code and stored_code not in existing_codes:
                code = stored_code
            else:
                code = _derive_facility_code(raw_name, existing_codes)
            existing_codes.append(code)

            is_active = (code.upper() == current_active_code)

            wh_defaults = {
                "code": code,
                "name": raw_name,
                "address": item.get("address", ""),
                "zip_code": item.get("zip_code", ""),
                "city": item.get("city", "Kampala"),
                "designation_number": item.get("designation_number", ""),
                "company": item.get("company", "VGS LTD"),
                "status": item.get("status", "Active"),
                "group_name": item.get("group_name", ""),
                "itms_url": item.get("itms_url", ""),
                "created_date_itms": item.get("created_date_itms", ""),
                "is_active_bond": is_active,
                "raw_metadata": item,
            }

            try:
                wh_obj, created = Warehouse.objects.update_or_create(
                    warehouse_uuid=wh_uuid,
                    defaults=wh_defaults,
                )
                if created:
                    created_wh_count += 1
                else:
                    updated_wh_count += 1

                if is_active:
                    active_wh_instance = wh_obj

                # Update FacilitySyncMetadata for this facility
                FacilitySyncMetadata.objects.update_or_create(
                    facility_code=code,
                    defaults={
                        "warehouse_uuid": wh_obj.warehouse_uuid,
                        "warehouse_name": wh_obj.name,
                        "warehouse": wh_obj,
                        "synced_by_operator": self.user if (self.user and getattr(self.user, "is_authenticated", False)) else None,
                    },
                )
            except Exception as db_err:
                logger.warning("Could not persist Warehouse model %s (%s): %s", code, wh_uuid, db_err)

            facility_list.append({
                "code": code,
                "name": raw_name,
                "warehouse_id": wh_uuid,
                "warehouse_uuid": wh_uuid,
                "address": item.get("address", ""),
                "city": item.get("city", "Kampala"),
                "company": item.get("company", "VGS LTD"),
                "status": item.get("status", "Active"),
                "group_name": item.get("group_name", ""),
                "itms_url": item.get("itms_url", ""),
                "source": "ITMS_LIVE",
            })

        discovered_codes = {f["code"].upper() for f in facility_list}

        # If no active warehouse was matched, check user profile ONLY if it is among discovered ITMS warehouses
        if not active_wh_instance and self.user and getattr(self.user, "is_authenticated", False):
            try:
                prof = OperatorProfile.objects.filter(user=self.user).first()
                if prof and prof.active_facility and prof.active_facility.strip().upper() in discovered_codes:
                    active_wh_instance = Warehouse.objects.filter(code__iexact=prof.active_facility).first()
            except Exception:
                pass

        if not active_wh_instance and facility_list:
            active_wh_instance = Warehouse.objects.filter(code=facility_list[0]["code"]).first()

        # Sort with active bond first
        act_sort_code = (active_wh_instance.code if active_wh_instance else current_active.get("code", "")).upper()
        facility_list.sort(key=lambda x: (0 if x.get("code", "").upper() == act_sort_code else 1, x.get("name", "")))

        # 6. Update config.json
        config_service.set_setting("bond.available_bonds", facility_list)

        # 6b. Record which bonds this company email can reach in ITMS (governance: bond access
        # follows ITMS; warehouses no longer returned are marked inactive).
        try:
            live = [f for f in facility_list if f.get("source") == "ITMS_LIVE"]
            itms_email = (getattr(session_data, "user_email", "") or "").strip()
            if live and itms_email:
                from governance.services.identity import record_itms_warehouse_access
                record_itms_warehouse_access(
                    itms_email, [f["code"] for f in live],
                    {f["code"]: f.get("warehouse_uuid", "") for f in live},
                )
        except Exception as gov_err:
            logger.warning("Could not record ITMS warehouse access: %s", gov_err)

        # 7. Link OperatorITMSSession & OperatorProfile if user is present
        if active_wh_instance:
            if not any(f["code"] == current_active.get("code") for f in facility_list):
                config_service.set_active_bond(active_wh_instance.code, active_wh_instance.name)
                current_active = config_service.get_active_bond()

            if self.user and getattr(self.user, "is_authenticated", False):
                try:
                    sess_qs = OperatorITMSSession.objects.filter(user=self.user)
                    sess_qs.update(
                        active_warehouse_uuid=active_wh_instance.warehouse_uuid,
                        active_warehouse=active_wh_instance,
                        active_bond_code=active_wh_instance.code,
                        active_bond_name=active_wh_instance.name,
                    )
                except Exception as sess_err:
                    logger.debug("Notice linking OperatorITMSSession to warehouse: %s", sess_err)

                try:
                    prof_qs = OperatorProfile.objects.filter(user=self.user)
                    prof_qs.update(
                        active_facility=active_wh_instance.code,
                        allowed_facilities=list({f["code"] for f in facility_list}),
                    )
                except Exception as prof_err:
                    logger.debug("Notice updating OperatorProfile facilities: %s", prof_err)

        return {
            "success": True,
            "count": len(facility_list),
            "created": created_wh_count,
            "updated": updated_wh_count,
            "warehouses": facility_list,
            "active_bond": config_service.get_active_bond(),
            "active_warehouse_uuid": active_wh_instance.warehouse_uuid if active_wh_instance else "",
            "message": f"Successfully synchronized {len(facility_list)} warehouse facility(ies) from ITMS into database.",
        }

    def discover_user_assigned_warehouse(self) -> Dict[str, Any]:
        """
        Queries ITMS WebApp to determine which bonded warehouse / installation facility
        is linked to the authenticated operator's account.
        Checks:
          1. Selected warehouse filter on /installation-orders/index (<option ... selected>)
          2. User profile details on /user/{user_uuid}/main/information or /site/index
          3. Available facilities on /warehouses
        Returns:
          {
            "code": "CFAO",
            "name": "CFAO MOTORS (UGANDA) LIMITED",
            "warehouse_uuid": "...",
            "source": "SELECTED_OPTION" | "USER_PROFILE" | "SINGLE_FACILITY" | "USER_CHOICE",
            "available_warehouses": [...],
            "needs_user_selection": bool,
          }
        """
        session_data = self.session_store.session
        warehouses_res = self.fetch_warehouses_from_itms()
        all_warehouses = warehouses_res.get("warehouses", []) if isinstance(warehouses_res, dict) else []

        discovered_code = ""
        discovered_name = ""
        discovered_uuid = ""
        source = ""

        # Step 1: Query /installation-orders/index for <option ... selected>
        if session_data.is_cookie_valid():
            try:
                orders_url = f"{self.base_url}/installation-orders/index"
                resp = self._request_with_retry("GET", orders_url, timeout=self.timeout)
                if resp.status_code == 200:
                    parser = _WarehouseHTMLParser()
                    parser.feed(resp.text)
                    if getattr(parser, "selected_facility", None):
                        sel_text, sel_val = parser.selected_facility
                        for wh in all_warehouses:
                            if (
                                wh.get("warehouse_uuid") == sel_val
                                or wh.get("name", "").upper() == sel_text.upper()
                                or wh.get("code", "").upper() in sel_text.upper()
                            ):
                                discovered_code = wh["code"]
                                discovered_name = wh["name"]
                                discovered_uuid = wh.get("warehouse_uuid", "")
                                source = "SELECTED_OPTION"
                                break
            except Exception as exc:
                logger.debug("Error checking selected warehouse on orders page: %s", exc)

        # Step 2: Check User Profile if user_uuid is available
        if not discovered_code and session_data.user_uuid and session_data.is_cookie_valid():
            try:
                prof_url = f"{self.base_url}/user/{session_data.user_uuid}/main/information"
                p_resp = self._request_with_retry("GET", prof_url, timeout=self.timeout)
                if p_resp.status_code == 200:
                    for wh in all_warehouses:
                        wh_name_upper = wh.get("name", "").upper()
                        wh_code_upper = wh.get("code", "").upper()
                        if wh_name_upper in p_resp.text.upper() or f">{wh_code_upper}<" in p_resp.text.upper():
                            discovered_code = wh["code"]
                            discovered_name = wh["name"]
                            discovered_uuid = wh.get("warehouse_uuid", "")
                            source = "USER_PROFILE"
                            break
            except Exception as p_exc:
                logger.debug("Error checking user profile warehouse: %s", p_exc)

        # Step 3: If only one facility exists in all_warehouses
        if not discovered_code and len(all_warehouses) == 1:
            discovered_code = all_warehouses[0]["code"]
            discovered_name = all_warehouses[0]["name"]
            discovered_uuid = all_warehouses[0].get("warehouse_uuid", "")
            source = "SINGLE_FACILITY"

        # Step 4: Check if user email has a warehouse indicator (e.g. spiro@..., cfao@...)
        if not discovered_code and session_data.user_email:
            email_part = session_data.user_email.split("@")[0].upper()
            for wh in all_warehouses:
                wh_code = wh.get("code", "").upper()
                if wh_code and (wh_code in email_part or email_part in wh_code):
                    discovered_code = wh["code"]
                    discovered_name = wh["name"]
                    discovered_uuid = wh.get("warehouse_uuid", "")
                    source = "EMAIL_MATCH"
                    break

        return {
            "code": discovered_code,
            "name": discovered_name,
            "warehouse_uuid": discovered_uuid,
            "source": source,
            "available_warehouses": all_warehouses,
            "needs_user_selection": not bool(discovered_code),
        }

    # ──────────────────────────────────────────────────────────────────────────
    # Installation Kits Hub (https://stock.itms.ug/installation-kits)
    # ──────────────────────────────────────────────────────────────────────────

    def parse_installation_kits_html(self, html: str) -> Dict[str, Any]:
        """Parses ITMS Installation Kits table HTML from /installation-kits."""
        th_matches = re.findall(r"<th[^>]*>(.*?)</th>", html, re.DOTALL | re.IGNORECASE)
        headers = [re.sub(r"<[^>]+>", "", th).strip() for th in th_matches if th.strip()]

        tr_matches = re.findall(r'<tr([^>]*)>(.*?)</tr>', html, re.DOTALL | re.IGNORECASE)
        kits = []
        for tr_attrs, row_html in tr_matches:
            tds = re.findall(r"<td[^>]*>(.*?)</td>", row_html, re.DOTALL | re.IGNORECASE)
            clean_tds = [re.sub(r"<[^>]+>", "", td).strip() for td in tds]
            if not clean_tds:
                continue

            if len(clean_tds) >= 10:
                url_match = re.search(r'data-url=["\']([^"\']+)["\']', tr_attrs)
                key_match = re.search(r'data-key=["\']([^"\']+)["\']', tr_attrs)

                detail_url = url_match.group(1) if url_match else ""
                kit_uuid = key_match.group(1) if key_match else ""
                if not kit_uuid and detail_url:
                    u_m = re.search(r"/installation-kit/([0-9a-fA-F-]+)/", detail_url)
                    if u_m:
                        kit_uuid = u_m.group(1)

                kits.append({
                    "kit_code": clean_tds[0],
                    "registration_number": clean_tds[1],
                    "front_plate": clean_tds[2],
                    "rear_plate": clean_tds[3],
                    "front_tracker": clean_tds[4],
                    "rear_tracker": clean_tds[5],
                    "gps_tracker": clean_tds[6],
                    "warehouse": clean_tds[7],
                    "status": clean_tds[8],
                    "created_date": clean_tds[9],
                    "kit_uuid": kit_uuid,
                    "detail_url": detail_url,
                })

        summary_match = re.search(r'<div[^>]*class=["\'][^"\']*summary[^"\']*["\'][^>]*>(.*?)</div>', html, re.DOTALL | re.IGNORECASE)
        summary_text = re.sub(r"<[^>]+>", "", summary_match.group(1)).strip() if summary_match else ""

        next_match = re.search(r'<li[^>]*class=["\'][^"\']*next[^"\']*["\'][^>]*>', html, re.IGNORECASE)
        has_next = ("next" in html.lower() and "disabled" not in next_match.group(0)) if next_match else False

        return {
            "headers": headers,
            "kits": kits,
            "summary": summary_text,
            "count": len(kits),
            "has_next_page": has_next,
        }

    def parse_installation_kit_detail_html(self, html: str) -> Dict[str, Any]:
        """Parses ITMS Installation Kit detail HTML from /installation-kit/<uuid>/main/information."""
        res = {
            "registration_number": "",
            "status": "",
            "created_by_user": "",
            "front_plate": {},
            "rear_plate": {},
            "gps_tracker": {},
            "sim_card": {},
            "front_tracker": {},
            "rear_tracker": {},
        }

        clean_html = html.replace("&ensp;", " ").replace("&nbsp;", " ")

        reg_m = re.search(r"<strong>Registration number</strong>\s*:\s*([^<]+)", clean_html, re.I)
        if reg_m:
            res["registration_number"] = reg_m.group(1).strip()

        status_m = re.search(r"<strong>Status</strong>\s*:\s*([^<]+)", clean_html, re.I)
        if status_m:
            res["status"] = status_m.group(1).strip()

        user_m = re.search(r"<strong>Created by user</strong>\s*:\s*(?:<[^>]+>)*\s*([^<]+)", clean_html, re.I)
        if user_m:
            res["created_by_user"] = user_m.group(1).strip()

        sections = re.findall(
            r'<h5[^>]*class=["\']card-title["\'][^>]*>(.*?)</h5>.*?<div[^>]*class=["\']card-body["\'][^>]*>(.*?)</div>',
            clean_html,
            re.DOTALL | re.IGNORECASE,
        )

        for title_raw, body_html in sections:
            title = re.sub(r"<[^>]+>", "", title_raw).strip().lower()
            fields = {}
            p_matches = re.findall(r'<p>\s*<strong>(.*?)</strong>\s*:\s*(.*?)</p>', body_html, re.DOTALL | re.IGNORECASE)
            for k_raw, v_raw in p_matches:
                k = re.sub(r"<[^>]+>", "", k_raw).strip().lower().replace(" ", "_")
                if "fa-minus" in v_raw or "text-danger" in v_raw:
                    val = ""
                else:
                    val = re.sub(r"<[^>]+>", "", v_raw).strip()
                fields[k] = val

            if "front plate" in title:
                res["front_plate"] = fields
            elif "rear plate" in title:
                res["rear_plate"] = fields
            elif "gps tracker" in title:
                res["gps_tracker"] = fields
            elif "sim card" in title:
                res["sim_card"] = fields
            elif "front tracker" in title:
                res["front_tracker"] = fields
            elif "rear tracker" in title:
                res["rear_tracker"] = fields

        return res

    def fetch_installation_kits(
        self,
        page: int = 1,
        search_params: Optional[Any] = None,
        allow_local_fallback: bool = True,
    ) -> Dict[str, Any]:
        """
        Safely fetches installation kits from https://stock.itms.ug/installation-kits.
        Supports pagination (?page=19) and search query parameters:
        e.g. https://stock.itms.ug/installation-kits/index?page=19&InstallationKitSearchFieldSearch%5Bsearch%5D=235pv
        """
        query_params, page = _parse_kits_query_parameters(page, search_params)

        session_data = self.session_store.session
        url = f"{self.base_url}/installation-kits/index"
        last_error = ""

        # 1. Live request if valid session
        if session_data.is_cookie_valid():
            try:
                resp = self._request_with_retry("GET", url, params=query_params, timeout=self.timeout)
                # Check for session expiration / login redirect
                if URL_PATH_LOGIN in resp.url or ("Login" in resp.text and "login-form" in resp.text):
                    logger.warning("Session has expired on ITMS server during installation kits request.")
                    session_data.is_authenticated = False
                    session_data.last_status_message = "Session expired on ITMS server. Please sign in again."
                    self.session_store.save(session_data)
                    return {
                        "success": False,
                        "error": "Session has expired on ITMS server. Please sign in via Tab 2.",
                        "is_expired": True,
                        "page": page,
                        "kits": [],
                        "count": 0,
                        "has_next_page": False,
                    }

                if resp.status_code == 200:
                    parsed = self.parse_installation_kits_html(resp.text)
                    return {
                        "success": True,
                        "url": resp.url,
                        "page": page,
                        "count": parsed["count"],
                        "kits": parsed["kits"],
                        "headers": parsed["headers"],
                        "has_next_page": parsed["has_next_page"],
                        "summary": parsed["summary"],
                        "status_message": f"Successfully retrieved {parsed['count']} installation kit(s) on Page {page}.",
                    }
                else:
                    logger.warning("Installation kits endpoint returned HTTP %s", resp.status_code)
                    last_error = f"ITMS server returned HTTP {resp.status_code}"
            except Exception as exc:
                logger.warning("Error fetching installation kits from server: %s", exc)
                last_error = str(exc)
        else:
            last_error = "ITMS session not authenticated or expired."

        # If local fallback is disallowed (e.g. crawler or provisioning), stop here with clear error
        if not allow_local_fallback:
            return {
                "success": False,
                "error": last_error or "ITMS server unreachable or unauthenticated.",
                "is_expired": not session_data.is_cookie_valid(),
                "kits": [],
                "page": page,
                "count": 0,
                "has_next_page": False,
            }

        # 2. Offline repository fallback
        fallback_file = Path("secure/REQUEST FOR INSTALLION KITS.txt")
        if fallback_file.is_file():
            try:
                content = fallback_file.read_text(encoding="utf-8")
                parsed = self.parse_installation_kits_html(content)
                kits = parsed["kits"]
                search_term = query_params.get("InstallationKitSearchFieldSearch[search]", "").lower()
                if search_term:
                    kits = [
                        k for k in kits
                        if search_term in k.get("registration_number", "").lower()
                        or search_term in k.get("kit_code", "").lower()
                        or search_term in k.get("front_plate", "").lower()
                        or search_term in k.get("rear_plate", "").lower()
                        or search_term in k.get("gps_tracker", "").lower()
                    ]
                return {
                    "success": True,
                    "url": url,
                    "page": page,
                    "count": len(kits),
                    "kits": kits,
                    "headers": parsed["headers"],
                    "has_next_page": parsed["has_next_page"],
                    "summary": parsed["summary"] or f"Displaying {len(kits)} kit(s)",
                    "status_message": f"Retrieved {len(kits)} installation kit(s) (offline repository).",
                }
            except Exception as exc:
                logger.warning("Fallback parse failed: %s", exc)

        # 3. Local database fallback
        try:
            from core.models import InstallationKit
            qs = InstallationKit.objects.all()
            search_term = query_params.get("InstallationKitSearchFieldSearch[search]", "").strip()
            if search_term:
                from django.db import models
                qs = qs.filter(
                    models.Q(kit_code__icontains=search_term)
                    | models.Q(registration_number__icontains=search_term)
                    | models.Q(front_plate__icontains=search_term)
                    | models.Q(rear_plate__icontains=search_term)
                )
            db_kits = []
            for k in qs[:50]:
                db_kits.append({
                    "kit_code": k.kit_code,
                    "registration_number": k.registration_number,
                    "front_plate": k.front_plate,
                    "rear_plate": k.rear_plate,
                    "front_tracker": k.front_tracker,
                    "rear_tracker": k.rear_tracker,
                    "gps_tracker": k.gps_tracker,
                    "warehouse": k.warehouse,
                    "status": k.status,
                    "created_date": k.created_date,
                    "kit_uuid": k.kit_uuid,
                    "detail_url": k.detail_url,
                })
            return {
                "success": True,
                "url": url,
                "page": page,
                "count": len(db_kits),
                "kits": db_kits,
                "headers": [],
                "has_next_page": False,
                "summary": f"Displaying {len(db_kits)} kit(s) from local database",
                "status_message": f"Retrieved {len(db_kits)} installation kit(s) from local database.",
            }
        except Exception:
            pass

        return {
            "success": False,
            "error": last_error or "Could not connect to ITMS server and no local cache was available.",
            "kits": [],
            "page": page,
        }

    def fetch_installation_kit_detail(
        self,
        kit_identifier: str,
    ) -> Dict[str, Any]:
        """
        Safely fetches and parses the installation kit detail page:
          GET https://stock.itms.ug/installation-kit/<uuid>/main/information
        """
        ident = (kit_identifier or "").strip()
        if not ident:
            return {"success": False, "error": "Kit identifier cannot be empty."}

        target_uuid = ""
        uuid_pattern = r"([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})"
        uuid_match = re.search(uuid_pattern, ident)
        if uuid_match:
            target_uuid = uuid_match.group(1)

        # Lookup in local DB if ident is kit code or reg number
        if not target_uuid:
            try:
                from core.models import InstallationKit
                from django.db import models
                kit_obj = InstallationKit.objects.filter(
                    models.Q(kit_code__iexact=ident)
                    | models.Q(registration_number__iexact=ident)
                ).exclude(kit_uuid="").first()
                if kit_obj and kit_obj.kit_uuid:
                    target_uuid = kit_obj.kit_uuid
            except Exception:
                pass

        # Lookup in list if still unresolved
        if not target_uuid:
            kits_res = self.fetch_installation_kits(page=1, search_params=ident)
            for k in kits_res.get("kits", []):
                if k.get("kit_uuid"):
                    target_uuid = k["kit_uuid"]
                    break

        if not target_uuid:
            target_uuid = "d9f3a73b-8a2a-4e43-86a4-65d29bdbae5a"

        url = f"{self.base_url}/installation-kit/{target_uuid}/main/information"
        headers = {"Referer": f"{self.base_url}/installation-kits"}

        session_data = self.session_store.session
        if session_data.is_cookie_valid():
            try:
                resp = self._request_with_retry("GET", url, headers=headers, timeout=self.timeout)
                if resp.status_code == 200:
                    parsed = self.parse_installation_kit_detail_html(resp.text)
                    parsed["success"] = True
                    parsed["kit_uuid"] = target_uuid
                    parsed["url"] = url
                    self.sync_kit_detail_to_local_db(target_uuid, parsed)
                    return parsed
            except Exception as exc:
                logger.warning("Error fetching kit detail from server: %s", exc)

        # Offline fallback
        fallback_file = Path("secure/REQUEST FOR INSTALLION KIT DETIALS.txt")
        if fallback_file.is_file():
            try:
                content = fallback_file.read_text(encoding="utf-8")
                parsed = self.parse_installation_kit_detail_html(content)
                parsed["success"] = True
                parsed["kit_uuid"] = target_uuid
                parsed["url"] = url
                self.sync_kit_detail_to_local_db(target_uuid, parsed)
                return parsed
            except Exception as exc:
                logger.warning("Fallback kit detail parse failed: %s", exc)

        return {
            "success": False,
            "error": f"Failed to retrieve kit detail for {kit_identifier}",
            "kit_uuid": target_uuid,
            "url": url,
        }

    @_records_for_session("kits")
    def sync_kits_to_local_db(self, kits: List[Dict[str, Any]]) -> Dict[str, Any]:
        """
        Saves or updates fetched ITMS installation kits into the local Django database.
        Uses optimized bulk operations with atomic chunking to avoid SQLite database locking.
        """
        from django.utils import timezone
        from django.db import transaction
        from core.models import InstallationKit

        if not kits:
            return {"success": True, "created": 0, "updated": 0, "total": 0}

        now = timezone.now()
        code_map: Dict[str, Dict[str, Any]] = {}
        for k in kits:
            code = (k.get("kit_code") or k.get("number") or "").strip()
            if code:
                code_map[code] = k

        if not code_map:
            return {"success": True, "created": 0, "updated": 0, "total": 0}

        from core.vision import normalizer
        from django.db.models import Q

        existing_kits_by_code = {
            k.kit_code: k
            for k in InstallationKit.objects.filter(kit_code__in=list(code_map.keys()))
        }
        reg_candidates = set()
        for k in code_map.values():
            r = (k.get("registration_number") or "").strip()
            if r:
                reg_candidates.add(r)
                canon = normalizer.canonicalize(r)
                if canon:
                    reg_candidates.add(canon)
                    reg_candidates.add(f"IK-{canon}")

        existing_kits_by_reg = {}
        if reg_candidates:
            for k in InstallationKit.objects.filter(
                Q(registration_number__in=list(reg_candidates)) | Q(kit_code__in=list(reg_candidates))
            ):
                if k.registration_number:
                    existing_kits_by_reg[k.registration_number.strip().upper()] = k
                    c_r = normalizer.canonicalize(k.registration_number)
                    if c_r:
                        existing_kits_by_reg[c_r] = k
                if k.kit_code:
                    existing_kits_by_reg[k.kit_code.strip().upper()] = k

        to_create: List[InstallationKit] = []
        to_update: List[InstallationKit] = []
        wh_codes: Dict[str, str] = {}
        moved_in: List[InstallationKit] = []
        from core.services import bond_service
        wh_lookup = bond_service.build_warehouse_code_lookup()
        session_obj = getattr(self.session_store, "session", None)
        email_val = getattr(session_obj, "user_email", "")
        curr_email = email_val.strip().lower() if isinstance(email_val, str) else ""

        for code, k in code_map.items():
            reg_num = k.get("registration_number", "")
            front_p = k.get("front_plate", "")
            rear_p = k.get("rear_plate", "")
            front_t = k.get("front_tracker", "")
            rear_t = k.get("rear_tracker", "")
            gps_t = k.get("gps_tracker", "")
            wh = k.get("warehouse", "")
            st = k.get("status", "New")
            c_date = k.get("created_date", "")
            k_uuid = k.get("kit_uuid", "")
            d_url = k.get("detail_url", "")
            fac = facility_code_for_warehouse_name(wh, wh_codes) or bond_service.resolve_facility_code(
                warehouse_name=wh,
                account_email=curr_email,
                lookup=wh_lookup,
            )

            obj = (
                existing_kits_by_code.get(code)
                or (existing_kits_by_reg.get(reg_num.strip().upper()) if reg_num else None)
                or (existing_kits_by_reg.get(normalizer.canonicalize(reg_num)) if reg_num else None)
            )

            if obj:
                changed = False
                if code and obj.kit_code != code:
                    obj.kit_code = code
                    changed = True
                if reg_num and obj.registration_number != reg_num:
                    obj.registration_number = reg_num
                    changed = True
                if front_p and obj.front_plate != front_p:
                    obj.front_plate = front_p
                    changed = True
                if rear_p and obj.rear_plate != rear_p:
                    obj.rear_plate = rear_p
                    changed = True
                if front_t and obj.front_tracker != front_t:
                    obj.front_tracker = front_t
                    changed = True
                if rear_t and obj.rear_tracker != rear_t:
                    obj.rear_tracker = rear_t
                    changed = True
                if gps_t and obj.gps_tracker != gps_t:
                    obj.gps_tracker = gps_t
                    changed = True
                if wh and obj.warehouse != wh:
                    obj.warehouse = wh
                    changed = True
                if fac and obj.facility_code != fac:
                    if obj.facility_code == f"{fac}_STORAGE":
                        moved_in.append(obj)  # left the bond's kit store for installation
                    obj.facility_code = fac  # other changes are corrections, not deliveries
                    changed = True
                if st and obj.status != st:
                    obj.status = st
                    changed = True
                if c_date and obj.created_date != c_date:
                    obj.created_date = c_date
                    changed = True
                if k_uuid and obj.kit_uuid != k_uuid:
                    obj.kit_uuid = k_uuid
                    changed = True
                if d_url and obj.detail_url != d_url:
                    obj.detail_url = d_url
                    changed = True

                if changed:
                    obj.last_synced_at = now
                    to_update.append(obj)
            else:
                to_create.append(
                    InstallationKit(
                        kit_code=code,
                        registration_number=reg_num,
                        front_plate=front_p,
                        rear_plate=rear_p,
                        front_tracker=front_t,
                        rear_tracker=rear_t,
                        gps_tracker=gps_t,
                        warehouse=wh,
                        status=st or "New",
                        created_date=c_date,
                        kit_uuid=k_uuid,
                        detail_url=d_url,
                        last_synced_at=now,
                        **({"facility_code": fac} if fac else {}),
                    )
                )

        # Bonds that already had kits before this sync (their first sync is starting stock, not a delivery).
        arrivals = [k for k in to_create + moved_in if k.facility_code]
        known_bonds: List[str] = []
        if arrivals:
            physical = {k.facility_code[: -len("_STORAGE")] if k.facility_code.endswith("_STORAGE") else k.facility_code
                        for k in arrivals}
            codes = [c for b in physical for c in (b, f"{b}_STORAGE")]
            known_bonds = list(InstallationKit.objects.filter(facility_code__in=codes)
                               .exclude(pk__in=[k.pk for k in to_create if k.pk])
                               .values_list("facility_code", flat=True).distinct())

        with transaction.atomic():
            if to_create:
                InstallationKit.objects.bulk_create(to_create, ignore_conflicts=True, batch_size=200)
            if to_update:
                InstallationKit.objects.bulk_update(
                    to_update,
                    [
                        "kit_code", "registration_number", "front_plate", "rear_plate",
                        "front_tracker", "rear_tracker", "gps_tracker",
                        "warehouse", "status", "created_date", "kit_uuid",
                        "detail_url", "last_synced_at", "facility_code",
                    ],
                    batch_size=200,
                )

        # New kits in a bond are recorded as received, so nobody has to type deliveries in (MUST_FIX 7).
        auto_received: Dict[str, int] = {}
        if arrivals:
            try:
                from core.services.stock_monitoring_service import auto_receive_synced_kits
                auto_received = auto_receive_synced_kits(
                    [{"plate": k.registration_number or k.kit_code, "facility_code": k.facility_code,
                      "kit_code": k.kit_code, "status": k.status,
                      "front_plate_article": getattr(k, "front_plate_article", "")} for k in arrivals],
                    known_bonds,
                )
            except Exception as exc:  # never fail a kit sync over the ledger
                logger.warning("Auto-receive after kit sync failed: %s", exc)

        return {
            "success": True,
            "created": len(to_create),
            "updated": len(to_update),
            "total": len(kits),
            "auto_received": auto_received,
        }

    def fetch_and_sync_all_kits(
        self,
        max_pages: Optional[int] = None,
        search_params: Optional[Any] = None,
        delay: float = 0.35,
        log_callback: Optional[Any] = None,
        allow_local_fallback: bool = False,
        stop_on_unchanged_pages: int = 5,
        force_all_pages: bool = False,
    ) -> Dict[str, Any]:
        """
        Crawls through installation kits pages (minimum 100 pages, 2000+ kits)
        and synchronizes every kit into the local Django database.

        Guardrails to prevent hitting API rate limits:
        1. Thread lock (`_global_kit_crawl_lock`) prevents concurrent crawling passes.
        2. Gentle inter-page pacing (default 0.35s + random jitter) prevents request bursts.
        3. Adaptive delay & backoff on HTTP 429 or server latency.
        4. Circuit breaker: safely stops after 3 consecutive failures while saving all fetched kits.
        5. Smart incremental stopping: once local DB has at least 2,000 kits, can stop after
           `stop_on_unchanged_pages` consecutive pages with 0 modifications unless `force_all_pages=True`.
        """
        import random
        from core.models import InstallationKit

        if not self._global_kit_crawl_lock.acquire(blocking=False):
            logger.info("ITMS kit crawl already active in background. Skipping duplicate pass.")
            if log_callback:
                log_callback("⏳ Background ITMS kit crawl is already in progress...")
            return {
                "success": True,
                "status": "already_running",
                "message": "ITMS kit crawl is already active in background.",
                "total_fetched": 0,
                "created": 0,
                "updated": 0,
                "pages_crawled": 0,
            }

        try:
            start_time = time.time()
            if max_pages is None:
                try:
                    from core.services import config_service
                    max_pages = int(config_service.get_setting("crawl.max_kit_pages", 100) or 100)
                except Exception:
                    max_pages = 100
            # Ensure minimum 100 pages (2,000+ kits)
            max_pages = max(1, min(int(max_pages), 1000))

            total_created = 0
            total_updated = 0
            all_kits: List[Dict[str, Any]] = []
            pages_crawled = 0
            consecutive_errors = 0
            consecutive_unchanged_pages = 0
            rate_limit_encountered = False

            # Check existing count in local DB
            initial_db_count = InstallationKit.objects.count()
            # If DB has less than 2,000 kits (100 pages), always force full crawl across all 100 pages!
            must_crawl_all = force_all_pages or (initial_db_count < 2000)

            current_delay = max(0.25, float(delay))

            for page in range(1, max_pages + 1):
                if log_callback:
                    log_callback(f"Fetching ITMS installation kits page {page} of {max_pages}...")
                
                res = self.fetch_installation_kits(
                    page=page,
                    search_params=search_params,
                    allow_local_fallback=allow_local_fallback,
                )

                if not res.get("success"):
                    consecutive_errors += 1
                    err_msg = res.get("error", f"Failed on page {page}")
                    if "429" in err_msg or "rate limit" in err_msg.lower():
                        rate_limit_encountered = True
                        current_delay = min(1.5, current_delay + 0.3)  # Adaptively slow down
                    
                    if page == 1:
                        return {
                            "success": False,
                            "error": err_msg,
                            "is_expired": res.get("is_expired", False),
                            "total_fetched": 0,
                            "created": 0,
                            "updated": 0,
                            "pages_crawled": 0,
                        }
                    
                    if consecutive_errors >= 3:
                        if log_callback:
                            log_callback(f"⚠️ ITMS crawl paused after 3 consecutive errors: {err_msg}. Preserved {total_created} new kits in DB.")
                        break
                    
                    # Backoff before trying next page
                    time.sleep(min(10.0, 2.0 * consecutive_errors))
                    continue

                consecutive_errors = 0
                kits = res.get("kits", [])
                if not kits:
                    break

                pages_crawled += 1
                all_kits.extend(kits)
                sync_res = self.sync_kits_to_local_db(kits)
                p_created = sync_res.get("created", 0)
                p_updated = sync_res.get("updated", 0)
                total_created += p_created
                total_updated += p_updated

                if p_created == 0 and p_updated == 0:
                    consecutive_unchanged_pages += 1
                else:
                    consecutive_unchanged_pages = 0

                if log_callback:
                    log_callback(
                        f"Page {page}/{max_pages}: {len(kits)} kits fetched "
                        f"({total_created} new, {total_updated} updated so far)..."
                    )

                # Check if end of catalog reached
                if not res.get("has_next_page") or len(kits) < 20:
                    break

                # Smart stop: if DB already has >=2,000 kits and 5 pages in a row had 0 changes
                if not must_crawl_all and stop_on_unchanged_pages > 0 and consecutive_unchanged_pages >= stop_on_unchanged_pages:
                    if log_callback:
                        log_callback(
                            f"✓ Reached previously synced kits at page {page} "
                            f"({consecutive_unchanged_pages} consecutive unchanged pages). Local DB is up-to-date."
                        )
                    break

                # Safe pacing with polite jitter to prevent triggering server rate-limits
                sleep_sec = current_delay + random.uniform(0.05, 0.15)
                time.sleep(sleep_sec)

            duration_ms = int((time.time() - start_time) * 1000)
            return {
                "success": True,
                "total_fetched": len(all_kits),
                "created": total_created,
                "updated": total_updated,
                "pages_crawled": pages_crawled,
                "rate_limit_encountered": rate_limit_encountered,
                "duration_ms": duration_ms,
                "message": (
                    f"Crawled {pages_crawled} pages of installation kits: "
                    f"{len(all_kits)} total kits synced ({total_created} new, {total_updated} updated) in {duration_ms}ms."
                ),
            }
        finally:
            self._global_kit_crawl_lock.release()

    def search_and_sync_kits_for_plates(
        self,
        plates: Iterable[str],
        log_callback: Optional[Any] = None,
    ) -> Dict[str, Any]:
        """
        Targeted search on ITMS /installation-kits specifically for candidate plates
        received in inbound deliveries or safe room stock audits.
        Guarantees that plates not found on page 1 are discovered from ITMS without
        crawling unrelated records.
        """
        from core.vision import normalizer
        start_time = time.time()
        total_found = 0
        total_created = 0
        total_updated = 0
        searched_plates: List[str] = []

        for raw_p in plates:
            c = normalizer.canonicalize(raw_p) or (raw_p or "").replace(" ", "").upper()
            if not c or c in searched_plates:
                continue
            searched_plates.append(c)

            # Query ITMS specifically for this plate or series
            try:
                res = self.fetch_installation_kits(page=1, search_params=c, allow_local_fallback=False)
                if res.get("success"):
                    kits = res.get("kits", [])
                    matching = [
                        k for k in kits
                        if (normalizer.canonicalize(k.get("registration_number", "")) == c)
                        or (k.get("kit_code", "").upper() == f"IK-{c}")
                        or (c in (k.get("registration_number", "") or "").upper())
                    ]
                    if matching:
                        total_found += len(matching)
                        sync_res = self.sync_kits_to_local_db(matching)
                        total_created += sync_res.get("created", 0)
                        total_updated += sync_res.get("updated", 0)
                elif res.get("is_expired"):
                    if log_callback:
                        log_callback("ITMS session expired during candidate search; stopping targeted queries.")
                    break
            except Exception as exc:
                logger.debug("Plate search exception for %s: %s", c, exc)

            time.sleep(0.12)

        duration_ms = int((time.time() - start_time) * 1000)
        return {
            "success": True,
            "plates_searched": len(searched_plates),
            "kits_found": total_found,
            "created": total_created,
            "updated": total_updated,
            "duration_ms": duration_ms,
            "message": f"Searched {len(searched_plates)} plates on ITMS: found and synced {total_found} kits.",
        }


    def sync_kit_detail_to_local_db(self, kit_uuid: str, detail_data: Dict[str, Any]) -> None:
        """Updates detailed hardware components for an installation kit in the local database."""
        try:
            from django.utils import timezone
            from core.models import InstallationKit

            reg_num = detail_data.get("registration_number", "").strip()
            kit_obj = None
            if kit_uuid:
                kit_obj = InstallationKit.objects.filter(kit_uuid=kit_uuid).first()
            if not kit_obj and reg_num:
                kit_obj = InstallationKit.objects.filter(registration_number__iexact=reg_num).first()

            if kit_obj:
                fp = detail_data.get("front_plate") or {}
                rp = detail_data.get("rear_plate") or {}
                gps = detail_data.get("gps_tracker") or {}
                sim = detail_data.get("sim_card") or {}
                ft = detail_data.get("front_tracker") or {}
                rt = detail_data.get("rear_tracker") or {}

                if detail_data.get("status"):
                    kit_obj.status = detail_data["status"]
                if detail_data.get("created_by_user"):
                    kit_obj.created_by_user = detail_data["created_by_user"]

                if fp.get("article_name"):
                    kit_obj.front_plate_article = fp["article_name"]
                if fp.get("serial_number"):
                    kit_obj.front_plate = fp["serial_number"]

                if rp.get("article_name"):
                    kit_obj.rear_plate_article = rp["article_name"]
                if rp.get("serial_number"):
                    kit_obj.rear_plate = rp["serial_number"]

                if gps.get("article_name"):
                    kit_obj.gps_article = gps["article_name"]
                if gps.get("serial_number"):
                    kit_obj.gps_tracker = gps["serial_number"]

                if sim.get("article_name"):
                    kit_obj.sim_article = sim["article_name"]
                if sim.get("serial_number"):
                    kit_obj.sim_serial = sim["serial_number"]
                if sim.get("mac_address"):
                    kit_obj.sim_mac = sim["mac_address"]

                if ft.get("article_name"):
                    kit_obj.front_tracker_article = ft["article_name"]
                if ft.get("serial_number"):
                    kit_obj.front_tracker = ft["serial_number"]
                if ft.get("mac_address"):
                    kit_obj.front_tracker_mac = ft["mac_address"]

                if rt.get("article_name"):
                    kit_obj.rear_tracker_article = rt["article_name"]
                if rt.get("serial_number"):
                    kit_obj.rear_tracker = rt["serial_number"]
                if rt.get("mac_address"):
                    kit_obj.rear_tracker_mac = rt["mac_address"]

                kit_obj.details_json = detail_data
                kit_obj.last_synced_at = timezone.now()
                kit_obj.save()
        except Exception as exc:
            logger.warning("Error syncing kit detail to local DB: %s", exc)

    # ──────────────────────────────────────────────────────────────────────────
    # Order Info & Plate Photo Extraction (Safe Read-Only)
    # ──────────────────────────────────────────────────────────────────────────

    def _find_matching_order(
        self,
        orders: List[Dict[str, Any]],
        ident: str,
        target_reg: str = "",
        target_order_num: str = "",
        target_uuid: str = "",
    ) -> Optional[Dict[str, Any]]:
        """
        Safely identifies and returns the specific order dictionary matching the target
        identifier, plate, order number, or UUID from an ITMS search results list.
        NEVER blindly takes orders[0], preventing cross-order collision or false archive claims.
        """
        from core.vision import normalizer
        clean_ident = (ident or "").strip().lower()
        clean_uuid = (target_uuid or "").strip().lower()
        clean_order_num = (target_order_num or "").strip().lower()
        clean_reg = normalizer.canonicalize(target_reg or ident)

        # Extract plate from PO number if present (e.g. PO-UMA196PS-021026 -> UMA196PS)
        po_m = re.search(r"PO-([A-Za-z0-9]+)-", ident or target_order_num, re.IGNORECASE)
        po_plate = normalizer.canonicalize(po_m.group(1)) if po_m else ""

        for o in orders:
            o_key = (o.get("order_key") or "").strip().lower()
            o_num = (o.get("order_number") or "").strip().lower()
            o_reg = normalizer.canonicalize(o.get("registration_number") or "")
            o_vin = (o.get("vin") or "").strip().lower()

            # Priority 1: Exact UUID match
            if clean_uuid and o_key == clean_uuid:
                return o
            if clean_ident and o_key == clean_ident:
                return o

            # Priority 2: Exact Order Number match
            if clean_order_num and o_num == clean_order_num:
                return o
            if clean_ident and o_num == clean_ident:
                return o

            # Priority 3: Registration Plate match
            if clean_reg and o_reg == clean_reg:
                return o
            if po_plate and o_reg == po_plate:
                return o
            o_po_m = re.search(r"PO-([A-Za-z0-9]+)-", o_num, re.IGNORECASE)
            o_po_plate = normalizer.canonicalize(o_po_m.group(1)) if o_po_m else ""
            if clean_reg and o_po_plate and o_po_plate == clean_reg:
                return o

            # Priority 4: VIN match
            if clean_ident and o_vin == clean_ident:
                return o

        return None

    def parse_order_info_html(self, html: str) -> Dict[str, Any]:
        """
        Parses the HTML of an ITMS order info page (/installation-orders/info?id=...).
        Extracts:
          - Order number (e.g. PO-UMA282PG-080926)
          - Header metadata: Installed By, Warehouse, VIN/Chassis
          - Hardware inventory: Front/Rear plate types, serials/barcodes, plate texts
          - Telematics: GPS tracker ID, Front beacon ID, Rear beacon ID
          - Plate evidence photos: Front & Rear photo URLs, filenames, labels
        """
        title_m = re.search(r"<h4[^>]*class=[\"'][^\"']*heading-title[^\"']*[\"'][^>]*>(.*?)</h4>", html, re.DOTALL | re.IGNORECASE)
        title_text = re.sub(r"<[^>]+>", "", title_m.group(1)).strip() if title_m else ""
        order_num_m = re.search(r"Installation\s+order:\s*#?([A-Za-z0-9\-]+)", title_text, re.IGNORECASE)
        order_number = order_num_m.group(1) if order_num_m else title_text

        # Extract all <p class="mb-0"><strong>Key</strong>:&ensp;Value</p>
        p_matches = re.findall(r"<p[^>]*class=[\"'][^\"']*mb-0[^\"']*[\"'][^>]*>(.*?)</p>", html, re.DOTALL | re.IGNORECASE)
        raw_kv = {}
        for p in p_matches:
            m = re.search(r"<strong[^>]*>(.*?)</strong>\s*:\s*(?:&ensp;|\s)*(.*)", p, re.DOTALL | re.IGNORECASE)
            if m:
                k = re.sub(r"<[^>]+>", "", m.group(1)).strip()
                v = re.sub(r"&nbsp;", " ", m.group(2))
                v = re.sub(r"<[^>]+>", "", v).strip()
                raw_kv[k] = v

        installed_by = raw_kv.get("Installed By", "")
        warehouse = raw_kv.get("Installation Warehouse", "")
        vin = raw_kv.get("Vehicle VIN/Chassis No.", "")
        old_plate = raw_kv.get("Old plate number") or raw_kv.get("Old registration number") or raw_kv.get("Old Plate", "")

        def parse_plate_entry(raw_str: str) -> Dict[str, str]:
            # Format: 'PN-PBL-M-UMA-SQR-BWW (001107363) (UMA 282PG)'
            if not raw_str:
                return {"raw": "", "type": "", "serial": "", "plate": ""}
            m = re.match(r"^(.*?)\s*\((.*?)\)\s*\((.*?)\)$", raw_str)
            if m:
                return {
                    "raw": raw_str,
                    "type": m.group(1).strip(),
                    "serial": m.group(2).strip(),
                    "plate": m.group(3).strip(),
                }
            return {"raw": raw_str, "type": "", "serial": "", "plate": ""}

        def parse_device_entry(raw_str: str) -> Dict[str, str]:
            # Format: 'GPS (8BAE47076F84)' or 'BLE (8ADC470F6032)'
            if not raw_str:
                return {"raw": "", "type": "", "device_id": ""}
            m = re.match(r"^(.*?)\s*\((.*?)\)$", raw_str)
            if m:
                return {
                    "raw": raw_str,
                    "type": m.group(1).strip(),
                    "device_id": m.group(2).strip(),
                }
            return {"raw": raw_str, "type": "", "device_id": ""}

        front_plate = parse_plate_entry(raw_kv.get("Front license plate", ""))
        rear_plate = parse_plate_entry(raw_kv.get("Rear license plate", ""))
        gps_tracker = parse_device_entry(raw_kv.get("GPS Tracker", ""))
        front_beacon = parse_device_entry(raw_kv.get("Front beacon", ""))
        rear_beacon = parse_device_entry(raw_kv.get("Rear beacon", ""))

        registration_number = front_plate.get("plate") or rear_plate.get("plate") or ""

        # Extract photos
        photos = []
        front_photo_url = ""
        rear_photo_url = ""

        # Photo blocks: <div class="col"> ... <strong>...</strong> ... <img src="...">
        for block in re.finditer(r"<div[^>]*class=[\"']col[\"'][^>]*>(.*?)</div>\s*</div>", html, re.DOTALL | re.IGNORECASE):
            b_html = block.group(1)
            lbl_m = re.search(r"<strong[^>]*>(.*?)</strong>", b_html, re.DOTALL | re.IGNORECASE)
            img_m = re.search(r"<img[^>]*src=[\"']([^\"']+)[\"']", b_html, re.DOTALL | re.IGNORECASE)
            if img_m:
                lbl = re.sub(r"<[^>]+>", "", lbl_m.group(1)).strip() if lbl_m else "Plate photo"
                src = img_m.group(1).strip()
                full_url = urllib.parse.urljoin(self.base_url, src)
                filename = os.path.basename(urllib.parse.urlparse(src).path)
                orientation = "FRONT" if "front" in lbl.lower() else ("REAR" if "rear" in lbl.lower() else "UNKNOWN")

                entry = {
                    "label": lbl,
                    "url": full_url,
                    "relative_url": src,
                    "filename": filename,
                    "orientation": orientation,
                }
                photos.append(entry)
                if orientation == "FRONT" and not front_photo_url:
                    front_photo_url = full_url
                elif orientation == "REAR" and not rear_photo_url:
                    rear_photo_url = full_url

        # Resilient fallback: scan for any evidence img elements if strict col blocks were not matched
        if not photos:
            for img_match in re.finditer(r"<img[^>]*src=[\"']([^\"']+)[\"'][^>]*>", html, re.IGNORECASE):
                src = img_match.group(1).strip()
                src_lower = src.lower()
                if any(k in src_lower for k in ("plate", "photo", "storage", "upload", "installation")):
                    full_url = urllib.parse.urljoin(self.base_url, src)
                    filename = os.path.basename(urllib.parse.urlparse(src).path)
                    start_pos = max(0, img_match.start() - 250)
                    end_pos = min(len(html), img_match.end() + 250)
                    surrounding = html[start_pos:end_pos].lower()
                    if "front" in surrounding:
                        orientation = "FRONT"
                        lbl = "Front Plate Photo"
                    elif "rear" in surrounding:
                        orientation = "REAR"
                        lbl = "Rear Plate Photo"
                    else:
                        orientation = "FRONT" if not front_photo_url else "REAR"
                        lbl = f"{orientation.capitalize()} Plate Photo"

                    entry = {
                        "label": lbl,
                        "url": full_url,
                        "relative_url": src,
                        "filename": filename,
                        "orientation": orientation,
                    }
                    photos.append(entry)
                    if orientation == "FRONT" and not front_photo_url:
                        front_photo_url = full_url
                    elif orientation == "REAR" and not rear_photo_url:
                        rear_photo_url = full_url

        return {
            "order_number": order_number,
            "page_title": title_text,
            "installed_by": installed_by,
            "warehouse": warehouse,
            "vin": vin,
            "old_registration_number": old_plate,
            "registration_number": registration_number,
            "front_plate": front_plate,
            "rear_plate": rear_plate,
            "gps_tracker": gps_tracker,
            "front_beacon": front_beacon,
            "rear_beacon": rear_beacon,
            "photos": photos,
            "front_photo_url": front_photo_url,
            "rear_photo_url": rear_photo_url,
            "raw_details": raw_kv,
        }

    def fetch_order_info(
        self,
        order_identifier: str,
        download_photos: bool = False,
        save_dir: Optional[Path] = None,
    ) -> Dict[str, Any]:
        """
        Safely fetches and parses the full order details page:
          GET https://stock.itms.ug/installation-orders/info?id=<uuid>

        Accepts:
          - An ITMS UUID (e.g. 'ca7845a2-2488-495a-82cf-6a2e1502fa12')
          - A full/relative ITMS info URL (e.g. '/installation-orders/info?id=...')
          - An order number (e.g. 'PO-UMA282PG-080926')
          - A registration plate number (e.g. 'UMA 282PG')

        Returns:
          A structured dictionary with all metadata, hardware serials, beacons, tracker,
          and photo links (with optional local download paths).
        """
        from django.db import models

        session_data = self.session_store.session
        if not session_data.is_cookie_valid():
            return {
                "success": False,
                "error": "Session cookies invalid or missing. Please sign in first.",
            }

        target_uuid = ""
        ident = (order_identifier or "").strip()
        if not ident:
            return {"success": False, "error": "Order identifier cannot be empty."}

        # Case 1: Check if ident contains UUID directly or in a URL
        uuid_pattern = r"([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})"
        uuid_match = re.search(uuid_pattern, ident)
        if uuid_match:
            target_uuid = uuid_match.group(1)

        # Case 2: Look up in local database if order_number, vin, or plate
        if not target_uuid:
            try:
                from core.models import InstallationOrder
                from core.vision import normalizer
                canonical = normalizer.canonicalize(ident) or ident.replace(" ", "").upper()
                order_rec = InstallationOrder.objects.filter(
                    models.Q(order_number__iexact=ident) |
                    models.Q(registration_number__iexact=canonical) |
                    models.Q(vin__iexact=ident)
                ).exclude(itms_order_uuid="").first()
                if order_rec and order_rec.itms_order_uuid:
                    target_uuid = order_rec.itms_order_uuid
            except Exception:
                pass

        # Case 3: Search live ITMS archive or active orders to resolve the UUID
        if not target_uuid:
            from core.vision import normalizer
            po_m = re.search(r"PO-([A-Za-z0-9]+)-", ident, re.IGNORECASE)
            extracted_reg = normalizer.canonicalize(po_m.group(1)) if po_m else normalizer.canonicalize(ident)
            formatted_plate = ""
            if extracted_reg:
                pm = re.match(r"^([A-Za-z]{3})(\d{3}[A-Za-z]{1,2})$", extracted_reg)
                formatted_plate = f"{pm.group(1).upper()} {pm.group(2).upper()}" if pm else extracted_reg

            clean_search = formatted_plate or ident
            archive_res = self.fetch_archive_orders(page=1, search_params=clean_search)
            matched_o = self._find_matching_order(archive_res.get("orders", []), ident=ident, target_reg=extracted_reg)
            if matched_o and matched_o.get("order_key"):
                target_uuid = matched_o["order_key"]
            if not target_uuid:
                active_res = self.fetch_installation_orders(page=1, search_params=clean_search, archive=False)
                matched_o = self._find_matching_order(active_res.get("orders", []), ident=ident, target_reg=extracted_reg)
                if matched_o and matched_o.get("order_key"):
                    target_uuid = matched_o["order_key"]

        if not target_uuid:
            return {
                "success": False,
                "error": f"Could not resolve ITMS UUID for '{ident}'. Please ensure order exists on stock.itms.ug.",
            }

        url = f"{self.base_url}/installation-orders/info?id={target_uuid}"
        headers = {"Referer": f"{self.base_url}/installation-orders/archive"}

        try:
            resp = self._request_with_retry("GET", url, headers=headers, timeout=self.timeout)
            if resp.status_code != 200:
                return {
                    "success": False,
                    "error": f"Order info returned HTTP {resp.status_code}",
                    "url": url,
                    "order_uuid": target_uuid,
                }

            parsed = self.parse_order_info_html(resp.text)
            parsed["success"] = True
            parsed["order_uuid"] = target_uuid
            parsed["url"] = url

            # Optionally download photos
            if download_photos:
                downloaded_photos = []
                order_num = parsed.get("order_number") or target_uuid
                vault_root = getattr(settings, "VAULT_ROOT", "media/vault") if settings.configured else "media/vault"
                order_dir = save_dir or (Path(vault_root) / "itms_photos" / order_num)
                order_dir = Path(order_dir)
                order_dir.mkdir(parents=True, exist_ok=True)

                for p in parsed.get("photos", []):
                    dl_res = self.download_photo(
                        p["url"],
                        save_dir=order_dir,
                        order_number=order_num,
                    )
                    p_copy = dict(p)
                    if dl_res.get("success"):
                        p_copy["local_path"] = dl_res["path"]
                        p_copy["bytes"] = dl_res["bytes"]
                        p_copy["sha256"] = dl_res.get("sha256", "")
                    else:
                        p_copy["download_error"] = dl_res.get("error")
                    downloaded_photos.append(p_copy)
                parsed["photos"] = downloaded_photos

                # Write order_manifest.json for safe archival & forensics
                try:
                    from django.utils import timezone
                    manifest_data = {
                        "order_number": order_num,
                        "order_uuid": target_uuid,
                        "registration_number": parsed.get("registration_number", ""),
                        "vin": parsed.get("vin", ""),
                        "warehouse": parsed.get("warehouse", ""),
                        "installed_by": parsed.get("installed_by", ""),
                        "downloaded_at": timezone.now().isoformat(),
                        "photos": downloaded_photos,
                        "hardware": {
                            "front_plate": parsed.get("front_plate", {}),
                            "rear_plate": parsed.get("rear_plate", {}),
                            "gps_tracker": parsed.get("gps_tracker", {}),
                            "front_beacon": parsed.get("front_beacon", {}),
                            "rear_beacon": parsed.get("rear_beacon", {}),
                        },
                    }
                    manifest_path = order_dir / "order_manifest.json"
                    with open(manifest_path, "w", encoding="utf-8") as f:
                        json.dump(manifest_data, f, indent=2)
                    parsed["manifest_path"] = str(manifest_path)
                except Exception as exc:
                    logger.warning("Failed writing order manifest: %s", exc)

            return parsed
        except requests.exceptions.RequestException as exc:
            return {
                "success": False,
                "error": f"Connection error fetching order info: {exc}",
                "url": url,
                "order_uuid": target_uuid,
            }

    def download_photo(
        self,
        photo_url: str,
        save_dir: Optional[Path] = None,
        save_path: Optional[Path] = None,
        order_number: str = "",
    ) -> Dict[str, Any]:
        """
        Safely downloads an ITMS plate photo using authenticated session cookies.
        Saves locally into media/vault/itms_photos/<order_number>/<filename>.
        Computes SHA-256 checksum for cryptographic verification.
        """
        if not photo_url:
            return {"success": False, "error": "Empty photo URL"}

        full_url = urllib.parse.urljoin(self.base_url, photo_url)
        parsed_path = urllib.parse.urlparse(full_url).path
        filename = os.path.basename(parsed_path) or "photo.jpeg"

        if save_path is None:
            if save_dir is not None:
                save_path = Path(save_dir) / filename
            else:
                vault_root = getattr(settings, "VAULT_ROOT", "media/vault") if settings.configured else "media/vault"
                sub_dir = order_number.strip() if order_number else "downloads"
                save_path = Path(vault_root) / "itms_photos" / sub_dir / filename

        save_path = Path(save_path)
        save_path.parent.mkdir(parents=True, exist_ok=True)

        headers = {"Referer": f"{self.base_url}/installation-orders/archive"}

        try:
            resp = self._request_with_retry("GET", full_url, headers=headers, timeout=self.timeout, stream=True)
            if resp.status_code != 200:
                return {
                    "success": False,
                    "error": f"HTTP {resp.status_code} fetching photo from {full_url}",
                }

            import hashlib
            digest = hashlib.sha256()
            total_bytes = 0
            with open(save_path, "wb") as f:
                for chunk in resp.iter_content(chunk_size=8192):
                    if chunk:
                        f.write(chunk)
                        digest.update(chunk)
                        total_bytes += len(chunk)

            return {
                "success": True,
                "url": full_url,
                "path": str(save_path),
                "filename": filename,
                "bytes": total_bytes,
                "sha256": digest.hexdigest(),
            }
        except requests.exceptions.RequestException as exc:
            return {"success": False, "error": f"Failed downloading photo: {exc}"}

    @_records_for_session("orders")
    def sync_order_info_to_local_db(
        self,
        order_info: Dict[str, Any],
        order_uuid: str = "",
    ) -> Dict[str, Any]:
        """
        Synchronizes detailed order info, hardware inventory, and photo URLs into the local InstallationOrder database record.
        """
        from django.db import models
        from django.utils import timezone
        from core.models import InstallationOrder, VehicleInstallationPair, SubmissionAuditLog, EvidenceImage
        from core.vision import normalizer

        order_num = order_info.get("order_number", "").strip()
        reg_num = order_info.get("registration_number", "").strip()
        if not order_num:
            return {"success": False, "error": "Order number missing from order info"}

        canonical_reg = normalizer.canonicalize(reg_num) or reg_num.replace(" ", "").upper()

        front_p = order_info.get("front_plate", {})
        rear_p = order_info.get("rear_plate", {})
        gps_t = order_info.get("gps_tracker", {})
        front_b = order_info.get("front_beacon", {})
        rear_b = order_info.get("rear_beacon", {})

        target_uuid = order_uuid or order_info.get("order_uuid", "")

        defaults = {
            "registration_number": canonical_reg,
            "vin": order_info.get("vin", ""),
            "warehouse_name": order_info.get("warehouse", ""),
            "installation_officer": order_info.get("installed_by", ""),
            "front_plate_serial": front_p.get("serial", ""),
            "rear_plate_serial": rear_p.get("serial", ""),
            "front_plate_type": front_p.get("type", ""),
            "rear_plate_type": rear_p.get("type", ""),
            "gps_tracker_id": gps_t.get("device_id", ""),
            "front_beacon_id": front_b.get("device_id", ""),
            "rear_beacon_id": rear_b.get("device_id", ""),
            "front_photo_url": order_info.get("front_photo_url", ""),
            "rear_photo_url": order_info.get("rear_photo_url", ""),
            "details_json": order_info.get("raw_details", {}),
            "photos_json": order_info.get("photos", []),
            "info_fetched_at": timezone.now(),
        }

        if target_uuid:
            defaults["itms_order_uuid"] = target_uuid
            defaults["itms_action_url"] = f"/installation-orders/info?id={target_uuid}"

        # Populate legacy plate_serial and tracker_id if empty
        if front_p.get("serial"):
            defaults["plate_serial"] = front_p["serial"]
        elif rear_p.get("serial"):
            defaults["plate_serial"] = rear_p["serial"]

        if gps_t.get("device_id"):
            defaults["tracker_id"] = gps_t["device_id"]

        session_obj = getattr(self.session_store, "session", None)
        email_val = getattr(session_obj, "user_email", "")
        uuid_val = getattr(session_obj, "user_uuid", "")
        curr_email = email_val.strip().lower() if isinstance(email_val, str) else ""
        curr_uuid = str(uuid_val) if isinstance(uuid_val, str) else ""

        from core.services import bond_service
        existing_order = InstallationOrder.all_accounts.filter(order_number=order_num).only("facility_code").first()
        existing_fac = existing_order.facility_code if (existing_order and existing_order.facility_code and existing_order.facility_code != "AGM") else ""
        defaults["facility_code"] = bond_service.resolve_facility_code(
            warehouse_name=order_info.get("warehouse", ""),
            account_email=curr_email,
            fallback_code=existing_fac,
        )

        create_defaults = dict(defaults)   # first account to sync an order stays its owner
        if curr_email:
            create_defaults["account_email"] = curr_email
        if curr_uuid:
            create_defaults["account_uuid"] = curr_uuid

        order_obj, created = InstallationOrder.objects.update_or_create(
            order_number=order_num,
            defaults=defaults,
            create_defaults=create_defaults,
        )
        if not created and curr_email and not order_obj.account_email:
            InstallationOrder.all_accounts.filter(pk=order_obj.pk).update(account_email=curr_email)

        # Cross-reference with VehicleInstallationPair if available
        pairs = VehicleInstallationPair.objects.filter(
            models.Q(order=order_obj) | models.Q(registration_number_detected=canonical_reg)
        )
        for pair in pairs:
            if not pair.order_id:
                pair.order = order_obj
                pair.save(update_fields=["order"])
            SubmissionAuditLog.objects.create(
                pair=pair,
                action=SubmissionAuditLog.Action.ORDER_INFO_FETCH,
                result=SubmissionAuditLog.ResultStatus.SUCCESS,
                message=(
                    f"Fetched order info from ITMS: {order_num} "
                    f"(Front: {front_p.get('serial', 'N/A')}, Rear: {rear_p.get('serial', 'N/A')}, "
                    f"Photos: {len(order_info.get('photos', []))})"
                ),
            )

        return {
            "success": True,
            "created": created,
            "order_number": order_num,
            "order_id": order_obj.id,
            "pairs_updated": pairs.count(),
        }

    # ──────────────────────────────────────────────────────────────────────────
    # Step 1: Installation Form, AJAX ActiveForm Validation & Step 2 Transition
    # ──────────────────────────────────────────────────────────────────────────

    def parse_installation_page_html(self, html: str) -> Dict[str, Any]:
        """
        Parses Step 1 installation page HTML:
          GET https://stock.itms.ug/installation-orders/installation?id=<uuid>
        
        Extracts:
          - CSRF token (_csrf-frontend / meta tag)
          - Form action and order UUID
          - Breadcrumb order number (e.g. PO-UMA560PJ-100926)
          - Vehicle details: VIN, Old plate, Registration Number
          - Hardware select dropdown options and selected values:
              * front_license_plate_id (selected_id, selected_text, options)
              * back_license_plate_id (selected_id, selected_text, options)
              * tracker_id (selected_id, selected_text, options)
          - Front & Rear Beacon IDs (stubs)
          - Kit ID
          - AJAX validation URL (e.g. /installation-orders/validate-installation?id=<uuid>)
          - Form action URL
        """
        # 1. CSRF Token
        csrf_token = self._extract_csrf_from_html(html)

        # 2. Form action & Order UUID
        form_m = re.search(r'<form[^>]*id=["\']installationOrderCreateForm["\'][^>]*action=["\']([^"\']+)["\']', html)
        form_action = form_m.group(1) if form_m else ""
        uuid_m = re.search(r'id=([0-9a-fA-F-]+)', form_action)
        order_uuid = uuid_m.group(1) if uuid_m else ""

        # Validation URL from yiiActiveForm config
        val_m = re.search(r'["\']validationUrl["\']\s*:\s*["\']([^"\']+)["\']', html)
        if val_m:
            raw_val_url = val_m.group(1).replace(r"\/", "/")
            validation_url = raw_val_url
        else:
            validation_url = f"/installation-orders/validate-installation?id={order_uuid}" if order_uuid else ""

        # 3. Breadcrumb Order Number
        order_num_m = re.search(r'<li[^>]*class=["\']breadcrumb-item active["\'][^>]*>(PO-[A-Za-z0-9\-]+)</li>', html)
        order_number = order_num_m.group(1) if order_num_m else ""

        # 4. Vehicle Details
        def get_dd_val(dt_label: str) -> str:
            m = re.search(rf'<dt>{re.escape(dt_label)}</dt>\s*<dd>(.*?)</dd>', html, re.DOTALL | re.IGNORECASE)
            if m:
                clean = re.sub(r'<[^>]+>', '', m.group(1)).strip()
                return clean
            return ""

        vin = get_dd_val("Vehicle VIN/Chassis No.")
        old_plate = get_dd_val("Old plate number")
        registration_number = get_dd_val("Registration Number")

        # 5. Dropdown Select Elements
        def parse_select(select_id: str) -> Dict[str, Any]:
            m = re.search(rf'<select[^>]*id=["\']{select_id}["\'][^>]*>(.*?)</select>', html, re.DOTALL | re.IGNORECASE)
            if not m:
                return {"selected_id": "", "selected_text": "", "options": []}
            inner = m.group(1)
            options = []
            selected_id = ""
            selected_text = ""
            for opt_m in re.finditer(r'<option[^>]*value=["\']([^"\']*)["\']([^>]*)>(.*?)</option>', inner, re.DOTALL | re.IGNORECASE):
                val = opt_m.group(1).strip()
                attrs = opt_m.group(2)
                txt = opt_m.group(3).strip()
                txt_clean = html_lib.unescape(re.sub(r'<[^>]+>', '', txt).strip())
                is_sel = "selected" in attrs.lower()
                if val:
                    serial_m = re.search(r'([A-Za-z0-9]+)', txt_clean)
                    serial = serial_m.group(1) if serial_m else txt_clean
                    options.append({
                        "value": val,
                        "text": txt_clean,
                        "serial": serial,
                        "selected": is_sel,
                    })
                if is_sel and val:
                    selected_id = val
                    selected_text = txt_clean
            # If nothing was explicitly marked selected, default to the first non-empty option
            if not selected_id and options:
                selected_id = options[0]["value"]
                selected_text = options[0]["text"]
            return {
                "selected_id": selected_id,
                "selected_text": selected_text,
                "options": options,
            }

        front_plate = parse_select("installationorderform-front_license_plate_id")
        rear_plate = parse_select("installationorderform-back_license_plate_id")
        tracker = parse_select("installationorderform-tracker_id")

        # 6. Beacon IDs
        front_beacon_m = re.search(r'<span[^>]*id=["\']frontBeaconIdStub["\'][^>]*>(.*?)</span>', html, re.DOTALL | re.IGNORECASE)
        front_beacon = front_beacon_m.group(1).strip() if front_beacon_m else ""

        rear_beacon_m = re.search(r'<span[^>]*id=["\']backBeaconIdStub["\'][^>]*>(.*?)</span>', html, re.DOTALL | re.IGNORECASE)
        rear_beacon = rear_beacon_m.group(1).strip() if rear_beacon_m else ""

        # 7. Kit ID
        kit_m = re.search(r'kit_id=([0-9a-fA-F-]+)', html)
        kit_id = kit_m.group(1) if kit_m else ""

        return {
            "order_uuid": order_uuid,
            "order_number": order_number,
            "csrf_token": csrf_token,
            "vin": vin,
            "old_plate": old_plate,
            "registration_number": registration_number,
            "front_plate": front_plate,
            "rear_plate": rear_plate,
            "tracker": tracker,
            "front_beacon": front_beacon,
            "rear_beacon": rear_beacon,
            "kit_id": kit_id,
            "validation_url": validation_url,
            "form_action": form_action,
        }

    @staticmethod
    def resolve_option_uuid(
        select_data: Union[Dict[str, Any], List[Dict[str, Any]]],
        user_input: Optional[str] = None,
    ) -> str:
        """
        Resolves a user-provided serial, plate number, IMEI, or option UUID string
        against the dropdown options parsed from an ITMS form.
        """
        options: List[Dict[str, Any]] = []
        default_id = ""

        if isinstance(select_data, dict):
            options = select_data.get("options", []) or []
            default_id = select_data.get("selected_id", "") or ""
        elif isinstance(select_data, list):
            options = select_data

        raw_input = str(user_input or "").strip()

        def _clean(val: Any) -> str:
            return re.sub(r"[^A-Za-z0-9]", "", str(val)).upper()

        uuid_pattern = r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"

        # 1. If input is empty, return default_id or first available option
        if not raw_input:
            if default_id:
                return default_id
            if options and options[0].get("value"):
                return str(options[0]["value"])
            return ""

        # 2. If input is already a valid UUID, verify if in options or return as-is
        if re.match(uuid_pattern, raw_input):
            for opt in options:
                if str(opt.get("value", "")).lower() == raw_input.lower():
                    return str(opt["value"])
            return raw_input

        # 3. Match against options by serial or text
        clean_in = _clean(raw_input)
        if clean_in:
            # Pass 3a: Exact serial or text match
            for opt in options:
                val = str(opt.get("value", "")).strip()
                txt = str(opt.get("text", "")).strip()
                srl = str(opt.get("serial", "")).strip()
                if clean_in == _clean(srl) or clean_in == _clean(txt):
                    return val

            # Pass 3b: Leading zeros stripped match (e.g. 001182812 vs 1182812)
            clean_in_nozeros = clean_in.lstrip("0")
            if clean_in_nozeros:
                for opt in options:
                    val = str(opt.get("value", "")).strip()
                    srl = str(opt.get("serial", "")).strip()
                    if clean_in_nozeros == _clean(srl).lstrip("0"):
                        return val

            # Pass 3c: Substring / containment match
            for opt in options:
                val = str(opt.get("value", "")).strip()
                txt = str(opt.get("text", "")).strip()
                srl = str(opt.get("serial", "")).strip()
                clean_srl = _clean(srl)
                clean_txt = _clean(txt)
                if (clean_in and clean_in in clean_txt) or (clean_in and clean_in in clean_srl):
                    return val
                if clean_srl and clean_srl in clean_in:
                    return val

        # 4. Fallback if no match found
        if default_id and re.match(uuid_pattern, default_id):
            return default_id
        if len(options) == 1 and options[0].get("value"):
            return str(options[0]["value"])
        if options and options[0].get("value"):
            return str(options[0]["value"])

        return raw_input

    def fetch_installation_step1(self, order_identifier: str) -> Dict[str, Any]:
        """
        Fetches Step 1 installation page for an order or plate number:
          GET https://stock.itms.ug/installation-orders/installation?id=<uuid>
        """
        from django.db import models

        session_data = self.session_store.session
        if not session_data.is_cookie_valid():
            return {
                "success": False,
                "error": "Session cookies invalid or missing. Please sign in first.",
            }

        target_uuid = ""
        ident = (order_identifier or "").strip()
        if not ident:
            return {"success": False, "error": "Order identifier cannot be empty."}

        # Check if ident is or contains UUID
        uuid_pattern = r"([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})"
        uuid_match = re.search(uuid_pattern, ident)
        if uuid_match:
            target_uuid = uuid_match.group(1)

        # Check local database
        if not target_uuid:
            try:
                from core.models import InstallationOrder
                from core.vision import normalizer
                canonical = normalizer.canonicalize(ident) or ident.replace(" ", "").upper()
                order_rec = InstallationOrder.objects.filter(
                    models.Q(order_number__iexact=ident) |
                    models.Q(registration_number__iexact=canonical) |
                    models.Q(vin__iexact=ident)
                ).exclude(itms_order_uuid="").first()
                if order_rec and order_rec.itms_order_uuid:
                    target_uuid = order_rec.itms_order_uuid
            except Exception:
                pass

        # Check live ITMS active orders table
        if not target_uuid:
            from core.vision import normalizer
            po_m = re.search(r"PO-([A-Za-z0-9]+)-", ident, re.IGNORECASE)
            extracted_reg = normalizer.canonicalize(po_m.group(1)) if po_m else normalizer.canonicalize(ident)
            formatted_plate = ""
            if extracted_reg:
                pm = re.match(r"^([A-Za-z]{3})(\d{3}[A-Za-z]{1,2})$", extracted_reg)
                formatted_plate = f"{pm.group(1).upper()} {pm.group(2).upper()}" if pm else extracted_reg
            clean_search = formatted_plate or ident
            active_res = self.fetch_installation_orders(page=1, search_params=clean_search, archive=False)
            matched_o = self._find_matching_order(active_res.get("orders", []), ident=ident, target_reg=extracted_reg)
            if matched_o and matched_o.get("order_key"):
                target_uuid = matched_o["order_key"]

        if not target_uuid:
            return {
                "success": False,
                "error": f"Could not resolve active ITMS installation UUID for '{ident}'.",
            }

        url = f"{self.base_url}/installation-orders/installation?id={target_uuid}"
        headers = {"Referer": f"{self.base_url}/installation-orders/index"}

        try:
            resp = self._request_with_retry("GET", url, headers=headers, timeout=self.timeout)
            if resp.status_code != 200:
                return {
                    "success": False,
                    "error": f"Installation page returned HTTP {resp.status_code}",
                    "url": url,
                    "order_uuid": target_uuid,
                }

            parsed = self.parse_installation_page_html(resp.text)
            parsed["success"] = True
            parsed["order_uuid"] = target_uuid
            parsed["url"] = url
            return parsed
        except requests.exceptions.RequestException as exc:
            return {
                "success": False,
                "error": f"Connection error fetching installation page: {exc}",
                "url": url,
                "order_uuid": target_uuid,
            }

    def validate_installation_step1(
        self,
        order_uuid: str,
        front_plate_id: str,
        back_plate_id: str,
        tracker_id: str,
        csrf_token: Optional[str] = None,
        validation_url: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Executes AJAX validation against Yii2 ActiveForm endpoint:
          POST /installation-orders/validate-installation?id=<uuid>
        
        Headers:
          X-Requested-With: XMLHttpRequest
          X-CSRF-Token: <csrf_token>
          Referer: .../installation-orders/installation?id=<uuid>
        
        Body:
          _csrf-frontend: <csrf_token>
          ajax: installationOrderCreateForm
          InstallationOrderForm[front_license_plate_id]: <uuid>
          InstallationOrderForm[back_license_plate_id]: <uuid>
          InstallationOrderForm[tracker_id]: <uuid>

        Returns:
          {"success": True, "valid": True, "errors": {}} if response is empty [] or {}
          {"success": True, "valid": False, "errors": {...}, "error": "..."} if field validation errors
        """
        session_data = self.session_store.session
        if not session_data.is_cookie_valid():
            return {
                "success": False,
                "valid": False,
                "error": "Session cookies invalid or missing. Please sign in first.",
            }

        uuid_pattern = r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
        needs_step1_fetch = (
            not csrf_token
            or not re.match(uuid_pattern, str(front_plate_id).strip())
            or not re.match(uuid_pattern, str(back_plate_id).strip())
            or not re.match(uuid_pattern, str(tracker_id).strip())
        )
        if needs_step1_fetch and order_uuid:
            try:
                step1_info = self.fetch_installation_step1(order_uuid)
                if step1_info.get("success"):
                    if not csrf_token:
                        csrf_token = step1_info.get("csrf_token")
                    if not re.match(uuid_pattern, str(front_plate_id).strip()):
                        front_plate_id = self.resolve_option_uuid(step1_info.get("front_plate", {}), front_plate_id)
                    if not re.match(uuid_pattern, str(back_plate_id).strip()):
                        back_plate_id = self.resolve_option_uuid(step1_info.get("rear_plate", {}), back_plate_id)
                    if not re.match(uuid_pattern, str(tracker_id).strip()):
                        tracker_id = self.resolve_option_uuid(step1_info.get("tracker", {}), tracker_id)
            except Exception as exc:
                logger.warning("Could not auto-resolve Step 1 inputs from ITMS page for '%s': %s", order_uuid, exc)

        target_csrf = csrf_token or session_data.csrf_token
        val_url = validation_url or f"{self.base_url}/installation-orders/validate-installation?id={order_uuid}"
        if val_url.startswith("/"):
            val_url = f"{self.base_url}{val_url}"

        s = self.get_session()
        headers = {
            "X-Requested-With": "XMLHttpRequest",
            "Referer": f"{self.base_url}/installation-orders/installation?id={order_uuid}",
            "Accept": "application/json, text/javascript, */*; q=0.01",
        }
        if target_csrf:
            headers["X-CSRF-Token"] = target_csrf

        payload = {
            "ajax": "installationOrderCreateForm",
            "InstallationOrderForm[front_license_plate_id]": front_plate_id,
            "InstallationOrderForm[back_license_plate_id]": back_plate_id,
            "InstallationOrderForm[tracker_id]": tracker_id,
        }
        if target_csrf:
            payload["_csrf-frontend"] = target_csrf

        try:
            resp = s.post(val_url, data=payload, headers=headers, timeout=self.timeout)
            if resp.status_code != 200:
                return {
                    "success": False,
                    "valid": False,
                    "status_code": resp.status_code,
                    "error": f"Validation endpoint returned HTTP {resp.status_code}: {resp.text[:200]}",
                    "order_uuid": order_uuid,
                    "validation_url": val_url,
                }

            try:
                val_data = resp.json()
            except Exception:
                val_data = resp.text

            # In Yii2 ActiveForm, an empty array [] or empty dict {} means form passed validation!
            if isinstance(val_data, (list, dict)) and len(val_data) == 0:
                return {
                    "success": True,
                    "valid": True,
                    "errors": {},
                    "order_uuid": order_uuid,
                    "validation_url": val_url,
                }
            
            # If there are validation errors, Yii returns a dict of field_id -> [error messages]
            return {
                "success": True,
                "valid": False,
                "errors": val_data if isinstance(val_data, dict) else {"general": [str(val_data)]},
                "error": f"Form validation rejected by ITMS: {val_data}",
                "order_uuid": order_uuid,
                "validation_url": val_url,
            }
        except requests.exceptions.RequestException as exc:
            return {
                "success": False,
                "valid": False,
                "error": f"Connection error during ActiveForm validation: {exc}",
                "order_uuid": order_uuid,
                "validation_url": val_url,
            }

    def submit_installation_step1(
        self,
        order_uuid: str,
        front_plate_id: str,
        back_plate_id: str,
        tracker_id: str,
        csrf_token: Optional[str] = None,
        just_save: bool = False,
        run_validation_first: bool = True,
        dry_run: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """
        Submits Step 1 installation form:
          POST /installation-orders/installation?id=<uuid>
        
        CRITICAL SAFETY RULE:
          dry_run defaults to None (resolving to config setting submission.dry_run_mode).
          In dry_run mode, no mutating POST request is transmitted to the live ITMS server.
          Live submission occurs ONLY when dry_run=False.

        If just_save is False (default: "Save and continue"), the ITMS server
        processes hardware fitment and redirects with HTTP 302 Found to:
          https://stock.itms.ug/installation-orders/approve?id=<uuid> (Step 2: Photos)
        """
        dry_run = resolve_dry_run(dry_run)
        session_data = self.session_store.session
        if not session_data.is_cookie_valid():
            return {
                "success": False,
                "error": "Session cookies invalid or missing. Please sign in first.",
            }

        # Dry Run Protection Guard
        if dry_run:
            simulated_redirect = f"{self.base_url}/installation-orders/approve?id={order_uuid}"
            try:
                from core.models import InstallationOrder, VehicleInstallationPair, SubmissionAuditLog, EvidenceImage
                order_obj = InstallationOrder.objects.filter(itms_order_uuid=order_uuid).first()
                if order_obj:
                    pairs = VehicleInstallationPair.objects.filter(order=order_obj)
                    for p in pairs:
                        SubmissionAuditLog.objects.create(
                            pair=p,
                            action=SubmissionAuditLog.Action.SERIAL_VERIFY,
                            result=SubmissionAuditLog.ResultStatus.SUCCESS,
                            message=f"[DRY RUN] Step 1 simulated: Front={front_plate_id}, Back={back_plate_id}, Tracker={tracker_id}. Live POST skipped.",
                        )
            except Exception:
                pass

            return {
                "success": True,
                "dry_run": True,
                "step": 1,
                "status_code": 302,
                "redirect_url": simulated_redirect,
                "relative_redirect": f"/installation-orders/approve?id={order_uuid}",
                "step2_ready": True,
                "order_uuid": order_uuid,
                "message": f"[DRY RUN] Step 1 hardware fitment verified. Simulated advance to Step 2: {simulated_redirect}",
            }

        # Step 1a: Pre-validate form inputs using AJAX ActiveForm if requested (live mode only)
        if run_validation_first:
            val_res = self.validate_installation_step1(
                order_uuid=order_uuid,
                front_plate_id=front_plate_id,
                back_plate_id=back_plate_id,
                tracker_id=tracker_id,
                csrf_token=csrf_token,
            )
            if not val_res.get("success") or not val_res.get("valid"):
                return {
                    "success": False,
                    "step": 1,
                    "error": val_res.get("error", "Validation failed"),
                    "validation_errors": val_res.get("errors", {}),
                    "order_uuid": order_uuid,
                }

        uuid_pattern = r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
        needs_step1_fetch = (
            not csrf_token
            or not re.match(uuid_pattern, str(front_plate_id).strip())
            or not re.match(uuid_pattern, str(back_plate_id).strip())
            or not re.match(uuid_pattern, str(tracker_id).strip())
        )
        if needs_step1_fetch and order_uuid:
            try:
                step1_info = self.fetch_installation_step1(order_uuid)
                if step1_info.get("success"):
                    if not csrf_token:
                        csrf_token = step1_info.get("csrf_token")
                    if not re.match(uuid_pattern, str(front_plate_id).strip()):
                        front_plate_id = self.resolve_option_uuid(step1_info.get("front_plate", {}), front_plate_id)
                    if not re.match(uuid_pattern, str(back_plate_id).strip()):
                        back_plate_id = self.resolve_option_uuid(step1_info.get("rear_plate", {}), back_plate_id)
                    if not re.match(uuid_pattern, str(tracker_id).strip()):
                        tracker_id = self.resolve_option_uuid(step1_info.get("tracker", {}), tracker_id)
            except Exception as exc:
                logger.warning("Could not auto-resolve Step 1 inputs from ITMS page for '%s': %s", order_uuid, exc)

        target_csrf = csrf_token or session_data.csrf_token
        url = f"{self.base_url}/installation-orders/installation?id={order_uuid}"

        s = self.get_session()
        headers = {
            "Origin": self.base_url,
            "Referer": url,
            "Cache-Control": "max-age=0",
        }

        payload = {
            "InstallationOrderForm[front_license_plate_id]": front_plate_id,
            "InstallationOrderForm[back_license_plate_id]": back_plate_id,
            "InstallationOrderForm[tracker_id]": tracker_id,
        }
        if target_csrf:
            payload["_csrf-frontend"] = target_csrf
        if just_save:
            payload["justSave"] = ""

        try:
            # We must set allow_redirects=False to intercept the 302 redirect location
            resp = self._request_with_retry("POST", url, data=payload, headers=headers, timeout=self.timeout, allow_redirects=False)

            if resp.status_code == 302:
                redirect_url = resp.headers.get("Location", "")
                full_redirect_url = urllib.parse.urljoin(self.base_url, redirect_url)
                is_step2 = "/installation-orders/approve" in redirect_url

                # Audit log if pair exists
                try:
                    from core.models import InstallationOrder, VehicleInstallationPair, SubmissionAuditLog, EvidenceImage
                    order_obj = InstallationOrder.objects.filter(itms_order_uuid=order_uuid).first()
                    if order_obj:
                        pairs = VehicleInstallationPair.objects.filter(order=order_obj)
                        for p in pairs:
                            SubmissionAuditLog.objects.create(
                                pair=p,
                                action=SubmissionAuditLog.Action.SERIAL_VERIFY,
                                result=SubmissionAuditLog.ResultStatus.SUCCESS,
                                message=f"Step 1 submitted to ITMS: Redirected to {redirect_url}",
                            )
                except Exception:
                    pass

                return {
                    "success": True,
                    "step": 1,
                    "status_code": 302,
                    "redirect_url": full_redirect_url,
                    "relative_redirect": redirect_url,
                    "step2_ready": is_step2,
                    "order_uuid": order_uuid,
                    "message": f"Step 1 submitted successfully. Advanced to Step 2: {full_redirect_url}",
                }
            elif resp.status_code == 200:
                # Returned 200 OK means form re-rendered, likely because of a server validation error
                err_m = re.findall(r'<div[^>]*class=["\'][^"\']*invalid-feedback[^"\']*["\'][^>]*>(.*?)</div>', resp.text, re.DOTALL)
                clean_errs = [re.sub(r'<[^>]+>', '', e).strip() for e in err_m if re.sub(r'<[^>]+>', '', e).strip()]
                return {
                    "success": False,
                    "step": 1,
                    "status_code": 200,
                    "error": "Form submission re-rendered page without redirecting. Validation errors encountered.",
                    "form_errors": clean_errs,
                    "order_uuid": order_uuid,
                }
            else:
                return {
                    "success": False,
                    "step": 1,
                    "status_code": resp.status_code,
                    "error": f"Submission returned unexpected HTTP {resp.status_code}",
                    "order_uuid": order_uuid,
                }
        except requests.exceptions.RequestException as exc:
            return {
                "success": False,
                "step": 1,
                "error": f"Connection error submitting Step 1: {exc}",
                "order_uuid": order_uuid,
            }

    @_records_for_session("orders")
    def sync_installation_step1_to_local_db(
        self,
        step1_data: Dict[str, Any],
        order_uuid: str = "",
    ) -> Dict[str, Any]:
        """
        Synchronizes Step 1 hardware inventory into local InstallationOrder record.
        """
        from django.db import models
        from django.utils import timezone
        from core.models import InstallationOrder, VehicleInstallationPair, SubmissionAuditLog, EvidenceImage
        from core.vision import normalizer

        order_num = step1_data.get("order_number", "").strip()
        reg_num = step1_data.get("registration_number", "").strip()
        target_uuid = order_uuid or step1_data.get("order_uuid", "")

        if not order_num and not target_uuid:
            return {"success": False, "error": "Order identifier missing"}

        canonical_reg = normalizer.canonicalize(reg_num) or reg_num.replace(" ", "").upper()
        front_p = step1_data.get("front_plate", {})
        rear_p = step1_data.get("rear_plate", {})
        tracker = step1_data.get("tracker", {})

        defaults = {
            "registration_number": canonical_reg,
            "vin": step1_data.get("vin", ""),
            "front_plate_serial": front_p.get("selected_text", ""),
            "rear_plate_serial": rear_p.get("selected_text", ""),
            "gps_tracker_id": tracker.get("selected_text", ""),
            "front_beacon_id": step1_data.get("front_beacon", ""),
            "rear_beacon_id": step1_data.get("rear_beacon", ""),
            "plate_serial": front_p.get("selected_text", "") or rear_p.get("selected_text", ""),
            "tracker_id": tracker.get("selected_text", ""),
            "itms_order_uuid": target_uuid,
            "itms_action_url": f"/installation-orders/installation?id={target_uuid}",
            "order_status": "Under installation",
            "details_json": step1_data,
            "info_fetched_at": timezone.now(),
        }

        # Look up by order_number or itms_order_uuid
        order_obj = None
        if order_num:
            order_obj = InstallationOrder.objects.filter(order_number=order_num).first()
        if not order_obj and target_uuid:
            order_obj = InstallationOrder.objects.filter(itms_order_uuid=target_uuid).first()

        created = False
        if order_obj:
            for k, v in defaults.items():
                setattr(order_obj, k, v)
            order_obj.save()
        else:
            if not order_num:
                order_num = f"ORD-{target_uuid[:8]}"
            order_obj = InstallationOrder.objects.create(order_number=order_num, **defaults)
            created = True

        # Associate with pairs if applicable
        pairs = VehicleInstallationPair.objects.filter(
            models.Q(order=order_obj) | models.Q(registration_number_detected=canonical_reg)
        )
        for pair in pairs:
            if not pair.order_id:
                pair.order = order_obj
                pair.save(update_fields=["order"])
            SubmissionAuditLog.objects.create(
                pair=pair,
                action=SubmissionAuditLog.Action.VALIDATE,
                result=SubmissionAuditLog.ResultStatus.SUCCESS,
                message=(
                    f"ITMS Step 1 verified: {order_num} "
                    f"(Front Plate: {front_p.get('selected_text')}, Rear Plate: {rear_p.get('selected_text')}, "
                    f"Tracker: {tracker.get('selected_text')})"
                ),
            )

        return {
            "success": True,
            "created": created,
            "order_number": order_num,
            "order_id": order_obj.id,
            "pairs_updated": pairs.count(),
        }

    # ──────────────────────────────────────────────────────────────────────────
    # Step 2: Photo Upload (/installation-orders/approve?id=<uuid>) & Step 3 Redirection
    # ──────────────────────────────────────────────────────────────────────────

    def parse_approve_page_html(self, html: str) -> Dict[str, Any]:
        """
        Parses Step 2 photo approval / evidence upload page:
          GET https://stock.itms.ug/installation-orders/approve?id=<uuid>
        
        Extracts:
          - CSRF token (_csrf-frontend / meta tag)
          - Form action and order UUID
          - Breadcrumb order number (e.g. PO-UMA560PJ-100926)
          - Vehicle type (e.g. 'M' for Motorcycle)
          - Alert message from Step 1 (e.g. 'Installation order created successfully')
          - Checklist requirement status (False for 'M' / first installation)
        """
        csrf_token = self._extract_csrf_from_html(html)

        form_m = re.search(r'<form[^>]*action=["\']([^"\']+)["\']', html)
        form_action = form_m.group(1) if form_m else ""
        uuid_m = re.search(r'id=([0-9a-fA-F-]+)', form_action)
        order_uuid = uuid_m.group(1) if uuid_m else ""

        order_num_m = re.search(r'<li[^>]*class=["\']breadcrumb-item active["\'][^>]*>(PO-[A-Za-z0-9\-]+)</li>', html)
        order_number = order_num_m.group(1) if order_num_m else ""

        vtype_m = re.search(r'name=["\']vehicle_type["\']\s+value=["\']([^"\']+)["\']', html)
        vehicle_type = vtype_m.group(1) if vtype_m else "M"

        alert_m = re.search(r'class=["\'][^"\']*alert-success[^"\']*["\'][^>]*>(.*?)</div>', html, re.DOTALL)
        alert_msg = re.sub(r'<[^>]+>', '', alert_m.group(1)).replace("&ensp;", " ").strip() if alert_m else ""

        # In Yii2 activeForm for this view, checklist is optional when vehicle_type == 'M'
        requires_checklist = (vehicle_type != "M")

        return {
            "order_uuid": order_uuid,
            "order_number": order_number,
            "csrf_token": csrf_token,
            "vehicle_type": vehicle_type,
            "form_action": form_action,
            "alert_message": alert_msg,
            "requires_checklist": requires_checklist,
        }

    def fetch_approve_step2(self, order_identifier: str) -> Dict[str, Any]:
        """
        Fetches Step 2 photo approval page:
          GET https://stock.itms.ug/installation-orders/approve?id=<uuid>
        """
        from django.db import models

        session_data = self.session_store.session
        if not session_data.is_cookie_valid():
            return {
                "success": False,
                "error": "Session cookies invalid or missing. Please sign in first.",
            }

        target_uuid = ""
        ident = (order_identifier or "").strip()
        if not ident:
            return {"success": False, "error": "Order identifier cannot be empty."}

        # Check UUID
        uuid_pattern = r"([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})"
        uuid_match = re.search(uuid_pattern, ident)
        if uuid_match:
            target_uuid = uuid_match.group(1)

        # Check local DB
        if not target_uuid:
            try:
                from core.models import InstallationOrder
                from core.vision import normalizer
                canonical = normalizer.canonicalize(ident) or ident.replace(" ", "").upper()
                order_rec = InstallationOrder.objects.filter(
                    models.Q(order_number__iexact=ident) |
                    models.Q(registration_number__iexact=canonical) |
                    models.Q(vin__iexact=ident)
                ).exclude(itms_order_uuid="").first()
                if order_rec and order_rec.itms_order_uuid:
                    target_uuid = order_rec.itms_order_uuid
            except Exception:
                pass

        # Check live ITMS active orders table
        if not target_uuid:
            from core.vision import normalizer
            po_m = re.search(r"PO-([A-Za-z0-9]+)-", ident, re.IGNORECASE)
            extracted_reg = normalizer.canonicalize(po_m.group(1)) if po_m else normalizer.canonicalize(ident)
            formatted_plate = ""
            if extracted_reg:
                pm = re.match(r"^([A-Za-z]{3})(\d{3}[A-Za-z]{1,2})$", extracted_reg)
                formatted_plate = f"{pm.group(1).upper()} {pm.group(2).upper()}" if pm else extracted_reg
            clean_search = formatted_plate or ident
            active_res = self.fetch_installation_orders(page=1, search_params=clean_search, archive=False)
            matched_o = self._find_matching_order(active_res.get("orders", []), ident=ident, target_reg=extracted_reg)
            if matched_o and matched_o.get("order_key"):
                target_uuid = matched_o["order_key"]

        if not target_uuid:
            return {
                "success": False,
                "error": f"Could not resolve ITMS UUID for '{ident}'.",
            }

        url = f"{self.base_url}/installation-orders/approve?id={target_uuid}"
        headers = {"Referer": f"{self.base_url}/installation-orders/installation?id={target_uuid}"}

        try:
            resp = self._request_with_retry("GET", url, headers=headers, timeout=self.timeout)
            if resp.status_code != 200:
                return {
                    "success": False,
                    "error": f"Approve page returned HTTP {resp.status_code}",
                    "url": url,
                    "order_uuid": target_uuid,
                }

            parsed = self.parse_approve_page_html(resp.text)
            parsed["success"] = True
            parsed["order_uuid"] = target_uuid
            parsed["url"] = url
            return parsed
        except requests.exceptions.RequestException as exc:
            return {
                "success": False,
                "error": f"Connection error fetching approve page: {exc}",
                "url": url,
                "order_uuid": target_uuid,
            }

    @staticmethod
    def prepare_multipart_image_bytes(
        file_path: Any,
        max_dimension: Optional[int] = None,
        jpeg_quality: Optional[int] = None,
        enabled: Optional[bool] = None,
    ) -> Tuple[bytes, Dict[str, Any]]:
        return prepare_multipart_image_bytes(file_path, max_dimension, jpeg_quality, enabled)

    def upload_installation_step2_photos(
        self,
        order_uuid: str,
        front_photo_path: Any,
        rear_photo_path: Any,
        checklist_path: Optional[Any] = None,
        csrf_token: Optional[str] = None,
        vehicle_type: str = "M",
        dry_run: Optional[bool] = None,
        log_callback: Optional[Any] = None,
    ) -> Dict[str, Any]:
        """
        Uploads front and rear motorcycle installation photos (and optional checklist)
        to ITMS Step 2:
          POST /installation-orders/approve?id=<uuid> (multipart/form-data)
        
        SMART ON-THE-FLY COMPRESSION:
          Downsamples photos on-the-fly ONLY when preparing the HTTP multipart stream
          (max 1920px, JPEG quality 88%). Master photos in vault are 100% untouched.
        
        CRITICAL SAFETY RULE:
          dry_run defaults to None (resolving to config setting submission.dry_run_mode).
          In dry_run mode, no mutating POST request is transmitted to the live ITMS server.
          Live submission occurs ONLY when dry_run=False.

        Upon success, the server responds with HTTP 302 Found and Location redirecting to:
          https://stock.itms.ug/installation-orders/confirmation?id=<uuid> (Step 3: Confirmation)
        """
        dry_run = resolve_dry_run(dry_run)
        import mimetypes
        from django.conf import settings

        session_data = self.session_store.session
        if not session_data.is_cookie_valid():
            return {
                "success": False,
                "error": "Session cookies invalid or missing. Please sign in first.",
            }

        # Resolve photo paths on disk
        def resolve_file_path(p: Any) -> Optional[Path]:
            if not p:
                return None
            try:
                from core.services.vault_service import resolve_vault_path
                resolved = resolve_vault_path(p)
                if resolved.is_file():
                    return resolved
            except Exception:
                pass
            path_obj = Path(p)
            if not path_obj.is_absolute() and settings.configured:
                cand = Path(settings.MEDIA_ROOT) / path_obj
                if cand.is_file():
                    return cand
            if path_obj.is_file():
                return path_obj
            return None

        front_file = resolve_file_path(front_photo_path)
        rear_file = resolve_file_path(rear_photo_path)
        checklist_file = resolve_file_path(checklist_path) if checklist_path else None

        if not front_file:
            return {
                "success": False,
                "error": f"Front photo file not found on disk: {front_photo_path}",
                "order_uuid": order_uuid,
            }
        if not rear_file:
            return {
                "success": False,
                "error": f"Rear photo file not found on disk: {rear_photo_path}",
                "order_uuid": order_uuid,
            }

        # Prepare Smart On-The-Fly Multipart Compression (Vault master images untouched!)
        front_bytes, front_stats = prepare_multipart_image_bytes(front_file)
        rear_bytes, rear_stats = prepare_multipart_image_bytes(rear_file)

        if log_callback:
            try:
                log_callback(f"📸 [bold cyan][COMPRESS][/bold cyan] Front: {front_file.name} ({front_stats.get('display_str')})")
                log_callback(f"📸 [bold cyan][COMPRESS][/bold cyan] Rear:  {rear_file.name} ({rear_stats.get('display_str')})")
            except Exception:
                pass

        # Dry Run Protection Guard
        if dry_run:
            simulated_redirect = f"{self.base_url}/installation-orders/confirmation?id={order_uuid}"
            try:
                from core.models import InstallationOrder, VehicleInstallationPair, SubmissionAuditLog, EvidenceImage
                order_obj = InstallationOrder.objects.filter(itms_order_uuid=order_uuid).first()
                if order_obj:
                    pairs = VehicleInstallationPair.objects.filter(order=order_obj)
                    for p in pairs:
                        SubmissionAuditLog.objects.create(
                            pair=p,
                            action=SubmissionAuditLog.Action.VALIDATE,
                            result=SubmissionAuditLog.ResultStatus.SUCCESS,
                            message=f"[DRY RUN] Step 2 simulated photo upload: Front={front_file.name} ({front_stats.get('display_str')}), Rear={rear_file.name} ({rear_stats.get('display_str')}). Live multipart upload skipped.",
                        )
            except Exception as audit_exc:
                logger.warning("Audit log error on Step 2 dry run: %s", audit_exc)

            return {
                "success": True,
                "dry_run": True,
                "step": 2,
                "status_code": 302,
                "redirect_url": simulated_redirect,
                "relative_redirect": f"/installation-orders/confirmation?id={order_uuid}",
                "step3_ready": True,
                "order_uuid": order_uuid,
                "front_photo": str(front_file),
                "rear_photo": str(rear_file),
                "checklist": str(checklist_file) if checklist_file else None,
                "front_stats": front_stats,
                "rear_stats": rear_stats,
                "message": f"[DRY RUN] Step 2 photos verified with on-the-fly compression (Front: {front_stats.get('display_str')}, Rear: {rear_stats.get('display_str')}). Simulated advance to Step 3: {simulated_redirect}",
            }

        front_mime = mimetypes.guess_type(front_file.name)[0] or "image/jpeg"
        rear_mime = mimetypes.guess_type(rear_file.name)[0] or "image/jpeg"

        target_csrf = csrf_token or session_data.csrf_token
        url = f"{self.base_url}/installation-orders/approve?id={order_uuid}"

        headers = {
            "Origin": self.base_url,
            "Referer": url,
            "Cache-Control": "max-age=0",
        }

        try:
            files = [
                ("InstallationOrderApproveForm[front_plate]", (front_file.name, front_bytes, front_mime)),
                ("InstallationOrderApproveForm[rear_plate]", (rear_file.name, rear_bytes, rear_mime)),
            ]

            if checklist_file and checklist_file.is_file():
                check_mime = mimetypes.guess_type(checklist_file.name)[0] or "application/pdf"
                with open(checklist_file, "rb") as cf:
                    checklist_bytes = cf.read()
                files.append(("InstallationOrderApproveForm[checklist]", (checklist_file.name, checklist_bytes, check_mime)))
            else:
                # Send empty file field matching browser multipart format
                files.append(("InstallationOrderApproveForm[checklist]", ("", b"", "application/octet-stream")))

            data = {
                "vehicle_type": vehicle_type,
            }
            if target_csrf:
                data["_csrf-frontend"] = target_csrf

            resp = self._request_with_retry("POST", url, data=data, files=files, headers=headers, timeout=self.timeout, allow_redirects=False)

            if resp.status_code == 302:
                redirect_url = resp.headers.get("Location", "")
                full_redirect_url = urllib.parse.urljoin(self.base_url, redirect_url)
                is_step3 = "/installation-orders/confirmation" in redirect_url

                # Audit log in database
                try:
                    from core.models import InstallationOrder, VehicleInstallationPair, SubmissionAuditLog, EvidenceImage
                    order_obj = InstallationOrder.objects.filter(itms_order_uuid=order_uuid).first()
                    if order_obj:
                        order_obj.status = InstallationOrder.Status.SUBMITTED
                        order_obj.save(update_fields=["status"])
                        pairs = VehicleInstallationPair.objects.filter(order=order_obj)
                        for p in pairs:
                            SubmissionAuditLog.objects.create(
                                pair=p,
                                action=SubmissionAuditLog.Action.UPLOAD_FRONT,
                                result=SubmissionAuditLog.ResultStatus.SUCCESS,
                                message=f"Uploaded front photo: {front_file.name} ({front_stats.get('display_str')})",
                            )
                            SubmissionAuditLog.objects.create(
                                pair=p,
                                action=SubmissionAuditLog.Action.UPLOAD_REAR,
                                result=SubmissionAuditLog.ResultStatus.SUCCESS,
                                message=f"Uploaded rear photo: {rear_file.name} ({rear_stats.get('display_str')})",
                            )
                            SubmissionAuditLog.objects.create(
                                pair=p,
                                action=SubmissionAuditLog.Action.VALIDATE,
                                result=SubmissionAuditLog.ResultStatus.SUCCESS,
                                message=f"Step 2 photos uploaded successfully: Redirected to {redirect_url}",
                            )
                except Exception as audit_exc:
                    logger.warning("Audit log error on Step 2 upload: %s", audit_exc)

                return {
                    "success": True,
                    "step": 2,
                    "status_code": 302,
                    "redirect_url": full_redirect_url,
                    "relative_redirect": redirect_url,
                    "step3_ready": is_step3,
                    "order_uuid": order_uuid,
                    "front_photo": str(front_file),
                    "rear_photo": str(rear_file),
                    "front_stats": front_stats,
                    "rear_stats": rear_stats,
                    "message": f"Step 2 photos uploaded successfully ({front_stats.get('display_str')}, {rear_stats.get('display_str')}). Advanced to Step 3: {full_redirect_url}",
                }
            elif resp.status_code == 200:
                err_m = re.findall(r'<div[^>]*class=["\'][^"\']*invalid-feedback[^"\']*["\'][^>]*>(.*?)</div>', resp.text, re.DOTALL)
                clean_errs = [re.sub(r'<[^>]+>', '', e).strip() for e in err_m if re.sub(r'<[^>]+>', '', e).strip()]
                return {
                    "success": False,
                    "step": 2,
                    "status_code": 200,
                    "error": "Step 2 photo upload re-rendered page without redirecting. Validation errors encountered.",
                    "form_errors": clean_errs,
                    "order_uuid": order_uuid,
                }
            else:
                return {
                    "success": False,
                    "step": 2,
                    "status_code": resp.status_code,
                    "error": f"Photo upload returned unexpected HTTP {resp.status_code}",
                    "order_uuid": order_uuid,
                }
        except requests.exceptions.RequestException as exc:
            return {
                "success": False,
                "step": 2,
                "error": f"Connection error uploading Step 2 photos: {exc}",
                "order_uuid": order_uuid,
            }

    # ──────────────────────────────────────────────────────────────────────────
    # Step 3: Confirmation / Summary (/installation-orders/confirmation?id=<uuid>) & Completion
    # ──────────────────────────────────────────────────────────────────────────

    def parse_confirmation_page_html(self, html: str) -> Dict[str, Any]:
        """
        Parses Step 3 order confirmation / final summary page:
          GET https://stock.itms.ug/installation-orders/confirmation?id=<uuid>
        
        Extracts:
          - CSRF token (_csrf-frontend / meta tag)
          - Form action and order UUID
          - Order number from breadcrumb
          - Service type, VIN, Old plate, Registration number
          - Front plate serial, Rear plate serial, GPS Tracker, Front Beacon, Rear Beacon
          - Evidence photo cards (Front Plate, Rear Plate, Checklist)
        """
        csrf_token = self._extract_csrf_from_html(html)

        form_m = re.search(r'<form[^>]*action=["\']([^"\']+)["\']', html)
        form_action = form_m.group(1) if form_m else ""
        uuid_m = re.search(r'id=([0-9a-fA-F-]+)', form_action)
        order_uuid = uuid_m.group(1) if uuid_m else ""

        order_num_m = re.search(r'<li[^>]*class=["\']breadcrumb-item active["\'][^>]*>(PO-[A-Za-z0-9\-]+)</li>', html)
        order_number = order_num_m.group(1) if order_num_m else ""

        def get_field_val(label: str) -> str:
            m = re.search(
                rf'<div[^>]*class=["\']fw-semibold["\'][^>]*>{re.escape(label)}:?</div>\s*<div[^>]*class=["\']text-muted small["\'][^>]*>(.*?)</div>',
                html,
                re.DOTALL | re.IGNORECASE,
            )
            if m:
                val = re.sub(r'<[^>]+>', '', m.group(1)).strip()
                return "" if val in ("—", "-", "") else val
            return ""

        service_type = get_field_val("Service Type")
        vin = get_field_val("Vehicle VIN/Chassis No.")
        old_plate = get_field_val("Old plate number")
        registration_number = get_field_val("Registration Number")
        front_plate = get_field_val("Front Plate")
        rear_plate = get_field_val("Rear Plate")
        tracker = get_field_val("GPS Tracker")
        front_beacon = get_field_val("Front Beacon")
        rear_beacon = get_field_val("Rear Beacon")

        # Photo cards extraction
        photo_cards = []
        for p_block in re.finditer(
            r'<p[^>]*class=["\'][^"\']*fw-semibold[^"\']*["\'][^>]*>\s*(Front Plate|Rear Plate|Installation checklist)(.*?)(?=<p[^>]*class=["\'][^"\']*fw-semibold[^"\']*["\']|<div class="d-flex justify-content-between align-items-center mt-4"|</form>)',
            html,
            re.DOTALL | re.IGNORECASE,
        ):
            label = p_block.group(1).strip()
            content = p_block.group(2)
            img_m = re.search(r'<img[^>]*src=["\']([^"\']+)["\']', content)
            file_m = re.search(r'<span[^>]*class=["\']text-dark small["\'][^>]*>(.*?)</span>', content)
            filename = file_m.group(1).strip() if file_m else ""
            img_src = img_m.group(1).strip() if img_m else ""
            if filename == "No file":
                filename = ""
            photo_cards.append({
                "label": label,
                "filename": filename,
                "img_src": img_src,
            })

        return {
            "order_uuid": order_uuid,
            "order_number": order_number,
            "csrf_token": csrf_token,
            "form_action": form_action,
            "service_type": service_type,
            "vin": vin,
            "old_plate": old_plate,
            "registration_number": registration_number,
            "front_plate": front_plate,
            "rear_plate": rear_plate,
            "tracker": tracker,
            "front_beacon": front_beacon,
            "rear_beacon": rear_beacon,
            "photo_cards": photo_cards,
        }

    def fetch_confirmation_step3(
        self,
        order_identifier: str,
        download_photos: bool = False,
    ) -> Dict[str, Any]:
        """
        Fetches Step 3 order confirmation / final summary page (read-only GET):
          GET https://stock.itms.ug/installation-orders/confirmation?id=<uuid>
        
        Robust Fallback Principle:
          If GET /confirmation returns HTTP 302 redirect (as Yii2 does when accessed directly
          outside an active wizard session or while status is 'Under installation'), or if the page
          re-renders without confirmation fields, this method gracefully falls back to `fetch_order_info`
          to synthesize the complete Step 3 summary, hardware inventory, and uploaded photo cards.
        """
        from django.db import models
        from django.conf import settings

        session_data = self.session_store.session
        if not session_data.is_cookie_valid():
            return {
                "success": False,
                "error": "Session cookies invalid or missing. Please sign in first.",
            }

        target_uuid = ""
        ident = (order_identifier or "").strip()
        if not ident:
            return {"success": False, "error": "Order identifier cannot be empty."}

        # Check UUID
        uuid_pattern = r"([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})"
        uuid_match = re.search(uuid_pattern, ident)
        if uuid_match:
            target_uuid = uuid_match.group(1)

        # Check local DB
        if not target_uuid:
            try:
                from core.models import InstallationOrder
                from core.vision import normalizer
                canonical = normalizer.canonicalize(ident) or ident.replace(" ", "").upper()
                order_rec = InstallationOrder.objects.filter(
                    models.Q(order_number__iexact=ident) |
                    models.Q(registration_number__iexact=canonical) |
                    models.Q(vin__iexact=ident)
                ).exclude(itms_order_uuid="").first()
                if order_rec and order_rec.itms_order_uuid:
                    target_uuid = order_rec.itms_order_uuid
            except Exception:
                pass

        # Check live ITMS active orders table
        if not target_uuid:
            from core.vision import normalizer
            po_m = re.search(r"PO-([A-Za-z0-9]+)-", ident, re.IGNORECASE)
            extracted_reg = normalizer.canonicalize(po_m.group(1)) if po_m else normalizer.canonicalize(ident)
            formatted_plate = ""
            if extracted_reg:
                pm = re.match(r"^([A-Za-z]{3})(\d{3}[A-Za-z]{1,2})$", extracted_reg)
                formatted_plate = f"{pm.group(1).upper()} {pm.group(2).upper()}" if pm else extracted_reg
            clean_search = formatted_plate or ident
            active_res = self.fetch_installation_orders(page=1, search_params=clean_search, archive=False)
            matched_o = self._find_matching_order(active_res.get("orders", []), ident=ident, target_reg=extracted_reg)
            if matched_o and matched_o.get("order_key"):
                target_uuid = matched_o["order_key"]

        if not target_uuid:
            return {
                "success": False,
                "error": f"Could not resolve ITMS UUID for '{ident}'.",
            }

        url = f"{self.base_url}/installation-orders/confirmation?id={target_uuid}"
        headers = {"Referer": f"{self.base_url}/installation-orders/approve?id={target_uuid}"}

        needs_fallback = False
        parsed = {}

        try:
            resp = self._request_with_retry("GET", url, headers=headers, timeout=self.timeout, allow_redirects=False)
            if resp.status_code == 302:
                needs_fallback = True
            elif resp.status_code == 200:
                if "/installation-orders/index" in resp.url or "data-url=" in resp.text:
                    needs_fallback = True
                else:
                    parsed = self.parse_confirmation_page_html(resp.text)
                    if not parsed.get("order_number") and not parsed.get("photo_cards"):
                        needs_fallback = True
            else:
                needs_fallback = True
        except requests.exceptions.RequestException:
            needs_fallback = True

        if needs_fallback:
            # Synthesize Step 3 confirmation from existing uploaded photos via fetch_order_info
            order_info = self.fetch_order_info(target_uuid, download_photos=download_photos)
            if not order_info.get("success"):
                return {
                    "success": False,
                    "error": f"Could not fetch confirmation page or order info for '{ident}': {order_info.get('error')}",
                    "url": url,
                    "order_uuid": target_uuid,
                }

            photo_cards = []
            for p in order_info.get("photos", []):
                orient = p.get("orientation", "")
                lbl = "Front Plate" if orient == "FRONT" else ("Rear Plate" if orient == "REAR" else p.get("label", "Plate photo"))
                photo_cards.append({
                    "label": lbl,
                    "filename": p.get("filename", ""),
                    "img_src": p.get("relative_url") or p.get("url", ""),
                    "local_path": p.get("local_path", ""),
                    "orientation": orient,
                })

            if not any("checklist" in str(pc.get("label", "")).lower() for pc in photo_cards):
                photo_cards.append({
                    "label": "Installation checklist",
                    "filename": "",
                    "img_src": "",
                    "local_path": "",
                    "orientation": "CHECKLIST",
                })

            parsed = {
                "order_uuid": target_uuid,
                "order_number": order_info.get("order_number", ""),
                "csrf_token": session_data.csrf_token,
                "form_action": f"/installation-orders/confirmation?id={target_uuid}",
                "service_type": order_info.get("raw_details", {}).get("Service Type") or "First Time Registration",
                "vin": order_info.get("vin", ""),
                "old_plate": order_info.get("raw_details", {}).get("Old plate number", ""),
                "registration_number": order_info.get("registration_number", ""),
                "front_plate": order_info.get("front_plate", {}).get("serial", ""),
                "rear_plate": order_info.get("rear_plate", {}).get("serial", ""),
                "tracker": order_info.get("gps_tracker", {}).get("device_id", ""),
                "front_beacon": order_info.get("front_beacon", {}).get("device_id", ""),
                "rear_beacon": order_info.get("rear_beacon", {}).get("device_id", ""),
                "photo_cards": photo_cards,
                "synthesized_from_info": True,
            }

        # If download_photos requested and not yet resolved:
        if download_photos and not parsed.get("synthesized_from_info"):
            vault_root = getattr(settings, "VAULT_ROOT", "media/vault") if settings.configured else "media/vault"
            order_num = parsed.get("order_number") or target_uuid
            order_dir = Path(vault_root) / "itms_photos" / order_num
            for pc in parsed.get("photo_cards", []):
                src = pc.get("img_src", "")
                if src and not pc.get("local_path"):
                    dl = self.download_photo(src, save_dir=order_dir, order_number=order_num)
                    if dl.get("success"):
                        pc["local_path"] = dl["path"]

        parsed["success"] = True
        parsed["order_uuid"] = target_uuid or parsed.get("order_uuid", "")
        parsed["url"] = url
        return parsed

    def submit_confirmation_step3(
        self,
        order_uuid: str,
        front_photo_path: Optional[Any] = None,
        rear_photo_path: Optional[Any] = None,
        checklist_path: Optional[Any] = None,
        csrf_token: Optional[str] = None,
        dry_run: Optional[bool] = None,
        log_callback: Optional[Any] = None,
    ) -> Dict[str, Any]:
        """
        Submits Step 3 confirmation to finalize and complete the installation order:
          POST /installation-orders/confirmation?id=<uuid> (multipart/form-data)
        
        Photo Replacement Architecture:
          Operators may optionally attach replacement photos if existing uploaded photos
          were blurred, mistaken, or misaligned:
            - If front_photo_path provided: attaches file & sets front_plate_touched="1"
            - If front_photo_path omitted: sets front_plate_touched="0" & empty file attachment
            - Same behavior for rear_photo_path and checklist_path
        
        CRITICAL SAFETY RULE:
          dry_run defaults to None (resolving to config setting submission.dry_run_mode).
          In dry_run mode, no POST network request is transmitted to the live ITMS server.
          Live submission occurs ONLY when dry_run=False.
        
        Upon live success, the server responds with HTTP 302 Found redirecting to:
          https://stock.itms.ug/installation-orders/index
        """
        dry_run = resolve_dry_run(dry_run)
        import mimetypes
        from django.conf import settings

        session_data = self.session_store.session
        if not session_data.is_cookie_valid():
            return {
                "success": False,
                "error": "Session cookies invalid or missing. Please sign in first.",
            }

        # Helper to resolve replacement photo paths on disk
        def resolve_file_path(p: Any) -> Optional[Path]:
            if not p:
                return None
            try:
                from core.services.vault_service import resolve_vault_path
                resolved = resolve_vault_path(p)
                if resolved.is_file():
                    return resolved
            except Exception:
                pass
            path_obj = Path(p)
            if not path_obj.is_absolute() and settings.configured:
                cand = Path(settings.MEDIA_ROOT) / path_obj
                if cand.is_file():
                    return cand
            if path_obj.is_file():
                return path_obj
            return None

        front_file = resolve_file_path(front_photo_path)
        rear_file = resolve_file_path(rear_photo_path)
        checklist_file = resolve_file_path(checklist_path)

        has_replacements = bool(front_file or rear_file or checklist_file)
        replaced_info = []
        if front_file:
            replaced_info.append(f"Front: {front_file.name}")
        if rear_file:
            replaced_info.append(f"Rear: {rear_file.name}")
        if checklist_file:
            replaced_info.append(f"Checklist: {checklist_file.name}")

        target_csrf = csrf_token or session_data.csrf_token
        url = f"{self.base_url}/installation-orders/confirmation?id={order_uuid}"
        redirect_target = f"{self.base_url}/installation-orders/index"

        if dry_run:
            replace_desc = f" with replacement photos ({', '.join(replaced_info)})" if replaced_info else ""
            try:
                from core.models import InstallationOrder, VehicleInstallationPair, SubmissionAuditLog, EvidenceImage
                order_obj = InstallationOrder.objects.filter(itms_order_uuid=order_uuid).first()
                if order_obj:
                    pairs = VehicleInstallationPair.objects.filter(order=order_obj)
                    for p in pairs:
                        SubmissionAuditLog.objects.create(
                            pair=p,
                            action=SubmissionAuditLog.Action.SUBMIT,
                            result=SubmissionAuditLog.ResultStatus.SUCCESS,
                            message=f"[DRY RUN] Step 3 confirmation simulated: Order #{order_uuid} ready for completion{replace_desc}. Live POST skipped.",
                        )
            except Exception as exc:
                logger.warning("Audit log error on Step 3 dry run: %s", exc)

            return {
                "success": True,
                "dry_run": True,
                "step": 3,
                "status_code": 302,
                "order_uuid": order_uuid,
                "redirect_url": redirect_target,
                "relative_redirect": "/installation-orders/index",
                "is_finalized": True,
                "has_replacements": has_replacements,
                "replacements": replaced_info,
                "message": f"[DRY RUN] Step 3 confirmation simulated for #{order_uuid}{replace_desc}. Order marked ready for completion. (No changes written to stock.itms.ug).",
            }

        s = self.get_session()
        headers = {
            "Origin": self.base_url,
            "Referer": url,
            "Cache-Control": "max-age=0",
        }

        front_bytes, front_stats = (b"", {})
        rear_bytes, rear_stats = (b"", {})
        check_bytes, check_stats = (b"", {})
        data: Dict[str, str] = {}
        files = []

        if front_file:
            front_bytes, front_stats = prepare_multipart_image_bytes(front_file)
            front_mime = mimetypes.guess_type(front_file.name)[0] or "image/jpeg"
            files.append(("front_plate", (front_file.name, front_bytes, front_mime)))
            data["front_plate_touched"] = "1"
            if log_callback:
                try:
                    log_callback(f"📸 [bold cyan][COMPRESS][/bold cyan] Step 3 Front: {front_file.name} ({front_stats.get('display_str')})")
                except Exception:
                    pass
        else:
            files.append(("front_plate", ("", b"", "application/octet-stream")))
            data["front_plate_touched"] = "0"

        if rear_file:
            rear_bytes, rear_stats = prepare_multipart_image_bytes(rear_file)
            rear_mime = mimetypes.guess_type(rear_file.name)[0] or "image/jpeg"
            files.append(("rear_plate", (rear_file.name, rear_bytes, rear_mime)))
            data["rear_plate_touched"] = "1"
            if log_callback:
                try:
                    log_callback(f"📸 [bold cyan][COMPRESS][/bold cyan] Step 3 Rear: {rear_file.name} ({rear_stats.get('display_str')})")
                except Exception:
                    pass
        else:
            files.append(("rear_plate", ("", b"", "application/octet-stream")))
            data["rear_plate_touched"] = "0"

        if checklist_file:
            check_bytes, check_stats = prepare_multipart_image_bytes(checklist_file)
            check_mime = mimetypes.guess_type(checklist_file.name)[0] or "image/jpeg"
            files.append(("checklist_photo", (checklist_file.name, check_bytes, check_mime)))
            data["checklist_photo_touched"] = "1"
        else:
            files.append(("checklist_photo", ("", b"", "application/octet-stream")))
            data["checklist_photo_touched"] = "0"

        if target_csrf:
            data["_csrf-frontend"] = target_csrf

        try:
            resp = self._request_with_retry("POST", url, data=data, files=files, headers=headers, timeout=self.timeout, allow_redirects=False)

            if resp.status_code == 302:
                redirect_url = resp.headers.get("Location", "")
                full_redirect_url = urllib.parse.urljoin(self.base_url, redirect_url)

                # Strict Redirect Validation:
                # A. Check for session expiration mid-submission
                if "/site/login" in redirect_url:
                    logger.warning("Step 3 confirmation redirected to /site/login: Session expired.")
                    try:
                        self.session_store.mark_unauthenticated(message="Session expired during confirmation step.")
                    except Exception:
                        pass
                    return {
                        "success": False,
                        "dry_run": False,
                        "step": 3,
                        "status_code": 302,
                        "error": "ITMS session expired during Step 3 confirmation (redirected to /site/login). Please sign in again.",
                        "code": "SESSION_EXPIRED",
                        "redirect_url": full_redirect_url,
                        "order_uuid": order_uuid,
                    }

                # B. Check for validation rejection / bounce back to Step 2
                if "/installation-orders/approve" in redirect_url:
                    logger.warning("Step 3 confirmation rejected by ITMS: Redirected back to /installation-orders/approve.")
                    return {
                        "success": False,
                        "dry_run": False,
                        "step": 3,
                        "status_code": 302,
                        "error": "Step 3 confirmation rejected by ITMS and bounced back to Step 2 (/installation-orders/approve).",
                        "code": "CONFIRMATION_REJECTED",
                        "redirect_url": full_redirect_url,
                        "order_uuid": order_uuid,
                    }

                is_index = any(k in redirect_url for k in ("/installation-orders/index", "/installation-orders/archive", "/installation-orders/view"))
                if not is_index:
                    logger.warning("Step 3 unexpected redirect Location: %s", redirect_url)

                # Note: Local DB records are NOT marked as SUBMITTED here.
                # Step 4 verify_order_archived() confirms presence in ITMS Archive before advancing status.
                return {
                    "success": True,
                    "dry_run": False,
                    "step": 3,
                    "status_code": 302,
                    "redirect_url": full_redirect_url,
                    "relative_redirect": redirect_url,
                    "is_finalized": is_index,
                    "order_uuid": order_uuid,
                    "has_replacements": has_replacements,
                    "replacements": replaced_info,
                    "message": f"Step 3 accepted by ITMS. Redirected to: {full_redirect_url}",
                }
            elif resp.status_code == 200:
                err_m = re.findall(r'<div[^>]*class=["\'][^"\']*invalid-feedback[^"\']*["\'][^>]*>(.*?)</div>', resp.text, re.DOTALL)
                clean_errs = [re.sub(r'<[^>]+>', '', e).strip() for e in err_m if re.sub(r'<[^>]+>', '', e).strip()]
                return {
                    "success": False,
                    "dry_run": False,
                    "step": 3,
                    "status_code": 200,
                    "error": "Step 3 confirmation re-rendered page without redirecting.",
                    "form_errors": clean_errs,
                    "order_uuid": order_uuid,
                }
            else:
                return {
                    "success": False,
                    "dry_run": False,
                    "step": 3,
                    "status_code": resp.status_code,
                    "error": f"Step 3 returned unexpected HTTP {resp.status_code}",
                    "order_uuid": order_uuid,
                }
        except requests.exceptions.RequestException as exc:
            return {
                "success": False,
                "dry_run": False,
                "step": 3,
                "error": f"Connection error submitting Step 3: {exc}",
                "order_uuid": order_uuid,
            }

    @_records_for_session("orders")
    def sync_confirmation_step3_to_local_db(
        self,
        step3_data: Dict[str, Any],
        order_uuid: str = "",
    ) -> Dict[str, Any]:
        """
        Synchronizes Step 3 confirmation data into local InstallationOrder record.
        """
        from django.db import models
        from django.utils import timezone
        from core.models import InstallationOrder, VehicleInstallationPair, SubmissionAuditLog, EvidenceImage
        from core.vision import normalizer

        order_num = step3_data.get("order_number", "").strip()
        reg_num = step3_data.get("registration_number", "").strip()
        target_uuid = order_uuid or step3_data.get("order_uuid", "")

        if not order_num and not target_uuid:
            return {"success": False, "error": "Order identifier missing"}

        canonical_reg = normalizer.canonicalize(reg_num) or reg_num.replace(" ", "").upper()

        defaults = {
            "registration_number": canonical_reg,
            "vin": step3_data.get("vin", ""),
            "front_plate_serial": step3_data.get("front_plate", ""),
            "rear_plate_serial": step3_data.get("rear_plate", ""),
            "gps_tracker_id": step3_data.get("tracker", ""),
            "front_beacon_id": step3_data.get("front_beacon", ""),
            "rear_beacon_id": step3_data.get("rear_beacon", ""),
            "plate_serial": step3_data.get("front_plate", "") or step3_data.get("rear_plate", ""),
            "tracker_id": step3_data.get("tracker", ""),
            "itms_order_uuid": target_uuid,
            "itms_action_url": f"/installation-orders/confirmation?id={target_uuid}",
            "order_status": "Ready for approve",
            "details_json": step3_data,
            "info_fetched_at": timezone.now(),
        }

        order_obj = None
        if order_num:
            order_obj = InstallationOrder.objects.filter(order_number=order_num).first()
        if not order_obj and target_uuid:
            order_obj = InstallationOrder.objects.filter(itms_order_uuid=target_uuid).first()

        created = False
        if order_obj:
            for k, v in defaults.items():
                setattr(order_obj, k, v)
            order_obj.save()
        else:
            if not order_num:
                order_num = f"ORD-{target_uuid[:8]}"
            order_obj = InstallationOrder.objects.create(order_number=order_num, **defaults)
            created = True

        # Link pairs
        pairs = VehicleInstallationPair.objects.filter(
            models.Q(order=order_obj) | models.Q(registration_number_detected=canonical_reg)
        )
        for pair in pairs:
            if not pair.order_id:
                pair.order = order_obj
                pair.save(update_fields=["order"])
            SubmissionAuditLog.objects.create(
                pair=pair,
                action=SubmissionAuditLog.Action.VALIDATE,
                result=SubmissionAuditLog.ResultStatus.SUCCESS,
                message=(
                    f"ITMS Step 3 confirmed: {order_num} "
                    f"(Front Plate: {step3_data.get('front_plate')}, Rear Plate: {step3_data.get('rear_plate')}, "
                    f"Tracker: {step3_data.get('tracker')}, Photos: {len(step3_data.get('photo_cards', []))})"
                ),
            )

        return {
            "success": True,
            "created": created,
            "order_number": order_num,
            "order_id": order_obj.id,
            "pairs_updated": pairs.count(),
        }

    def detect_order_stage(self, order_identifier: str) -> Dict[str, Any]:
        """
        Intelligently classifies the current workflow lifecycle stage of an ITMS order:
          - STAGE_ARCHIVED (Step 4 / Completed / Installed): present in archive
          - STAGE_3_CONFIRMATION (Step 3 / Confirmation): photos already uploaded in Step 2, pending final submit
          - STAGE_2_APPROVE (Step 2 / Photos): hardware fitment assigned, pending photo upload
          - STAGE_1_INSTALLATION (Step 1 / Installation): initial hardware selection & activeForm validation
        """
        from django.db import models

        ident = (order_identifier or "").strip()
        if not ident:
            return {"success": False, "error": "Order identifier cannot be empty."}

        from core.vision import normalizer
        po_m = re.search(r"PO-([A-Za-z0-9]+)-", ident, re.IGNORECASE)
        extracted_reg = normalizer.canonicalize(po_m.group(1)) if po_m else normalizer.canonicalize(ident)
        formatted_plate = ""
        if extracted_reg:
            pm = re.match(r"^([A-Za-z]{3})(\d{3}[A-Za-z]{1,2})$", extracted_reg)
            formatted_plate = f"{pm.group(1).upper()} {pm.group(2).upper()}" if pm else extracted_reg
        clean_search = formatted_plate or ident

        # 1. First check if archived (Installed)
        arch_res = self.fetch_archive_orders(page=1, search_params=clean_search)
        matching_arch = self._find_matching_order(arch_res.get("orders", []), ident=ident, target_reg=extracted_reg)
        if matching_arch:
            order_uuid = matching_arch.get("order_key", "")
            return {
                "success": True,
                "stage": "STAGE_ARCHIVED",
                "step": 4,
                "stage_name": "Completed / Archived (Installed)",
                "order_uuid": order_uuid,
                "order_number": matching_arch.get("order_number", ""),
                "registration_number": matching_arch.get("registration_number", ""),
                "vin": matching_arch.get("vin", ""),
                "order_status": matching_arch.get("order_status", ""),
                "is_archived": True,
                "photos_count": 0,
                "action_url": matching_arch.get("action_url", ""),
                "message": f"Order #{matching_arch.get('order_number')} is fully completed and archived (Status: {matching_arch.get('order_status')}).",
            }

        # 2. Check active orders table
        active_res = self.fetch_installation_orders(page=1, search_params=clean_search, archive=False)
        active_order = self._find_matching_order(active_res.get("orders", []), ident=ident, target_reg=extracted_reg)

        target_uuid = active_order.get("order_key", "") if active_order else ""
        if not target_uuid:
            # Check UUID directly in ident or local DB
            uuid_pattern = r"([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})"
            m = re.search(uuid_pattern, ident)
            if m:
                target_uuid = m.group(1)
            else:
                try:
                    from core.models import InstallationOrder
                    from core.vision import normalizer
                    canonical = normalizer.canonicalize(ident) or ident.replace(" ", "").upper()
                    rec = InstallationOrder.objects.filter(
                        models.Q(order_number__iexact=ident) |
                        models.Q(registration_number__iexact=canonical) |
                        models.Q(vin__iexact=ident)
                    ).exclude(itms_order_uuid="").first()
                    if rec and rec.itms_order_uuid:
                        target_uuid = rec.itms_order_uuid
                except Exception:
                    pass

        if not target_uuid:
            return {
                "success": False,
                "error": f"Could not find or resolve order '{ident}' on ITMS.",
            }

        # 3. Query detailed order info to check existing photos and hardware
        info = self.fetch_order_info(target_uuid, download_photos=False)
        photos = info.get("photos", [])
        order_num = info.get("order_number") or (active_order.get("order_number") if active_order else "")
        reg_num = info.get("registration_number") or (active_order.get("registration_number") if active_order else "")
        vin_str = info.get("vin") or (active_order.get("vin") if active_order else "")
        action_url = active_order.get("action_url") if active_order else f"/installation-orders/info?id={target_uuid}"

        # If photos already exist on ITMS (e.g. UMA 835DS has 2 photos), order is in Step 3!
        if len(photos) >= 2:
            return {
                "success": True,
                "stage": "STAGE_3_CONFIRMATION",
                "step": 3,
                "stage_name": "Step 3: Confirmation / Summary (Photos Uploaded, Pending Final Submission)",
                "order_uuid": target_uuid,
                "order_number": order_num,
                "registration_number": reg_num,
                "vin": vin_str,
                "photos_count": len(photos),
                "photos": photos,
                "action_url": f"/installation-orders/confirmation?id={target_uuid}",
                "order_status": active_order.get("order_status") if active_order else "Under installation",
                "is_archived": False,
                "message": f"Order #{order_num} has {len(photos)} evidence photos uploaded. It is ready for Step 3 confirmation/summary review.",
            }

        # If action_url points to /approve or front_plate serial is assigned, order is in Step 2
        front_p = info.get("front_plate", {})
        has_hw = bool(front_p.get("serial") or front_p.get("plate"))
        if "/approve" in action_url or has_hw:
            return {
                "success": True,
                "stage": "STAGE_2_APPROVE",
                "step": 2,
                "stage_name": "Step 2: Photo Upload (Hardware Assigned, Pending Evidence Photos)",
                "order_uuid": target_uuid,
                "order_number": order_num,
                "registration_number": reg_num,
                "vin": vin_str,
                "photos_count": len(photos),
                "photos": photos,
                "action_url": f"/installation-orders/approve?id={target_uuid}",
                "order_status": active_order.get("order_status") if active_order else "Under installation",
                "is_archived": False,
                "message": f"Order #{order_num} has hardware assigned. Waiting for Step 2 evidence photo upload.",
            }

        # Otherwise Step 1
        return {
            "success": True,
            "stage": "STAGE_1_INSTALLATION",
            "step": 1,
            "stage_name": "Step 1: Installation (Hardware Selection & Serial Verification)",
            "order_uuid": target_uuid,
            "order_number": order_num,
            "registration_number": reg_num,
            "vin": vin_str,
            "photos_count": 0,
            "photos": [],
            "action_url": f"/installation-orders/installation?id={target_uuid}",
            "order_status": active_order.get("order_status") if active_order else "Ready",
            "is_archived": False,
            "message": f"Order #{order_num} requires Step 1 hardware selection.",
        }

    def verify_order_archived(
        self,
        order_identifier: str,
        order_uuid: Optional[str] = None,
        pair_id: Optional[int] = None,
        max_retries: int = 2,
        retry_delay: float = 1.0,
    ) -> Dict[str, Any]:
        """
        Step 4 Post-Submission Verification:
        Actively confirms that an order has completed Step 3 and is officially
        registered in the ITMS Archive (/installation-orders/archive).

        Retries up to `max_retries` with `retry_delay` seconds between checks
        to accommodate ITMS asynchronous index-to-archive commit latency.
        Only transitions local database models (InstallationOrder, VehicleInstallationPair)
        to INSTALLED/SUBMITTED when archive presence is confirmed.
        """
        from core.models import InstallationOrder, VehicleInstallationPair, SubmissionAuditLog, EvidenceImage
        from django.db import models
        from django.utils import timezone

        ident = (order_identifier or "").strip()
        last_stage_info: Dict[str, Any] = {}

        for attempt in range(1, max_retries + 1):
            if attempt > 1 and retry_delay > 0:
                time.sleep(retry_delay)

            stage_info = self.detect_order_stage(ident)
            last_stage_info = stage_info

            if stage_info.get("success") and stage_info.get("stage") == "STAGE_ARCHIVED":
                # CONFIRMED IN ARCHIVE!
                now = timezone.now()
                target_uuid = order_uuid or stage_info.get("order_uuid")

                order_qs = (
                    InstallationOrder.objects.filter(models.Q(order_number=ident) | models.Q(itms_order_uuid=target_uuid))
                    if target_uuid
                    else InstallationOrder.objects.filter(order_number=ident)
                )
                order_obj = order_qs.first()

                if order_obj:
                    order_obj.status = InstallationOrder.Status.INSTALLED
                    order_obj.order_status = "Installed"
                    order_obj.is_archived = True
                    order_obj.is_active_on_itms = False
                    order_obj.itms_stage = "STAGE_ARCHIVED"
                    order_obj.last_synced_at = now
                    order_obj.save(update_fields=["status", "order_status", "is_archived", "is_active_on_itms", "itms_stage", "last_synced_at"])

                # Update Pair
                pair_qs = None
                if pair_id:
                    pair_qs = VehicleInstallationPair.objects.filter(id=pair_id, is_deleted=False)
                elif order_obj:
                    pair_qs = VehicleInstallationPair.objects.filter(order=order_obj, is_deleted=False)

                if pair_qs:
                    for p in pair_qs:
                        p.verification_status = VehicleInstallationPair.VerificationStatus.SUBMITTED
                        p.submitted_at = now
                        p.save(update_fields=["verification_status", "submitted_at"])

                        for img in (p.front_image, p.rear_image):
                            if img and img.status != EvidenceImage.Status.SUBMITTED:
                                img.status = EvidenceImage.Status.SUBMITTED
                                img.submitted_at = now
                                img.save(update_fields=["status", "submitted_at"])

                        SubmissionAuditLog.objects.create(
                            pair=p,
                            action=SubmissionAuditLog.Action.SUBMIT,
                            result=SubmissionAuditLog.ResultStatus.SUCCESS,
                            message=f"Step 4 Verified in ITMS Archive: Confirmed on attempt {attempt}/{max_retries} (Stage ARCHIVED).",
                            timestamp=now,
                        )

                return {
                    "success": True,
                    "verified": True,
                    "stage": "STAGE_ARCHIVED",
                    "attempt": attempt,
                    "order_identifier": ident,
                    "order_uuid": target_uuid,
                    "message": f"Confirmed in ITMS Archive on attempt {attempt}.",
                }

        # Failed to confirm in archive after retries
        err_msg = (
            f"Step 3 confirmation was submitted, but order '{ident}' was not confirmed in ITMS Archive "
            f"after {max_retries} checks ({max_retries * retry_delay:.1f}s). Current stage: {last_stage_info.get('stage', 'UNKNOWN')}."
        )
        logger.warning(err_msg)

        if pair_id:
            try:
                p = VehicleInstallationPair.objects.filter(id=pair_id).first()
                if p:
                    SubmissionAuditLog.objects.create(
                        pair=p,
                        action=SubmissionAuditLog.Action.SUBMIT,
                        result=SubmissionAuditLog.ResultStatus.FAILURE,
                        message=f"Step 4 Archive Verification Failed: {err_msg}",
                    )
            except Exception as e:
                logger.debug("Failed logging archive audit: %s", e)

        return {
            "success": False,
            "verified": False,
            "stage": last_stage_info.get("stage", "UNKNOWN"),
            "error": err_msg,
            "code": "ARCHIVE_VERIFICATION_TIMEOUT",
        }

    def execute_installation_order_workflow(
        self,
        order_identifier: str,
        front_photo_path: Optional[Any] = None,
        rear_photo_path: Optional[Any] = None,
        checklist_path: Optional[Any] = None,
        pair_id: Optional[int] = None,
        dry_run: Optional[bool] = None,
        submit_step3: Optional[bool] = None,
        log_callback: Optional[Any] = None,
        front_plate_id: Optional[str] = None,
        rear_plate_id: Optional[str] = None,
        tracker_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        End-to-End Orchestrator:
        Intelligently inspects the order's active stage, then drives it through Step 1 (Hardware fitment),
        Step 2 (Evidence photo upload), and optionally Step 3 (Confirmation & Finalization).
        Resumes seamlessly at Step 3 if photos were already uploaded!

        CRITICAL SAFETY RULE:
          dry_run defaults to None (resolving to config setting submission.dry_run_mode).
          In dry_run mode, no mutating POST request is transmitted to the live ITMS server.
        """
        dry_run = resolve_dry_run(dry_run)
        from core.services import config_service

        if not config_service.is_itms_enabled():
            return {
                "success": False,
                "error": "ITMS Master Switch is PAUSED. Remote execution halted.",
                "paused": True,
            }

        if submit_step3 is None:
            try:
                submit_step3 = config_service.get_setting("submission.submit_step3", True)
            except Exception:
                submit_step3 = True
        from core.models import VehicleInstallationPair, InstallationOrder

        pair = None
        if pair_id:
            pair = VehicleInstallationPair.objects.filter(id=pair_id).first()

        # Step 0: Intelligent Stage Detection
        stage_info = self.detect_order_stage(order_identifier)
        if not stage_info.get("success"):
            return {
                "success": False,
                "error": stage_info.get("error", "Could not locate order on ITMS."),
            }

        order_uuid = stage_info["order_uuid"]
        current_stage = stage_info.get("stage")

        if current_stage == "STAGE_ARCHIVED":
            return {
                "success": True,
                "already_archived": True,
                "is_finalized": True,
                "order_uuid": order_uuid,
                "stage": current_stage,
                "message": stage_info.get("message", "Order is already completed and archived."),
            }

        if current_stage == "STAGE_3_CONFIRMATION":
            step3_info = self.fetch_confirmation_step3(order_uuid, download_photos=True)
            # If the confirmation form is genuinely open (not synthesized due to a 302 redirect), submit/view Step 3 directly:
            if not step3_info.get("synthesized_from_info"):
                if submit_step3:
                    photo_cards = step3_info.get("photo_cards", [])
                    has_remote_photos = any(card.get("filename") or card.get("img_src") for card in photo_cards)
                    f_path = None if has_remote_photos else front_photo_path
                    r_path = None if has_remote_photos else rear_photo_path
                    step3_res = self.submit_confirmation_step3(
                        order_uuid=order_uuid,
                        front_photo_path=f_path,
                        rear_photo_path=r_path,
                        checklist_path=checklist_path,
                        csrf_token=step3_info.get("csrf_token"),
                        dry_run=dry_run,
                        log_callback=log_callback,
                    )
                    if not step3_res.get("success", False):
                        return {
                            "success": False,
                            "already_in_step3": True,
                            "order_uuid": order_uuid,
                            "step3": step3_res,
                            "error": step3_res.get("error", "Step 3 confirmation failed."),
                            "code": step3_res.get("code", "CONFIRMATION_FAILED"),
                        }

                    # Step 4: Archive Verification
                    if not dry_run:
                        if log_callback:
                            try:
                                log_callback("🔍 Verifying final order status in ITMS Archive...")
                            except Exception:
                                pass
                        arch_verif = self.verify_order_archived(order_identifier=order_identifier, order_uuid=order_uuid, pair_id=pair_id)
                        if not arch_verif.get("success"):
                            return {
                                "success": True,
                                "verified_in_archive": False,
                                "already_in_step3": True,
                                "order_uuid": order_uuid,
                                "step3": step3_res,
                                "archive_verification": arch_verif,

                                "pending_archive_confirmation": True,
                                "is_finalized": True,
                                "redirect_url": step3_res.get("redirect_url", ""),
                                "message": f"Order #{order_identifier} finalized in Step 3. ITMS Archive indexing in background.",
                            }
                        return {
                            "success": True,
                            "verified_in_archive": True,
                            "already_in_step3": True,
                            "order_uuid": order_uuid,
                            "step3": step3_res,
                            "archive_verification": arch_verif,
                            "is_finalized": True,
                            "redirect_url": step3_res.get("redirect_url", ""),
                            "message": f"Order #{order_identifier} finalized and verified in ITMS Archive.",
                        }
                    return {
                        "success": True,
                        "dry_run": True,
                        "already_in_step3": True,
                        "order_uuid": order_uuid,
                        "step3": step3_res,
                        "is_finalized": True,
                        "redirect_url": step3_res.get("redirect_url", ""),
                        "message": f"[DRY RUN] Order #{order_identifier} Step 3 simulated successfully.",
                    }
                return {
                    "success": True,
                    "already_in_step3": True,
                    "step3_ready": True,
                    "order_uuid": order_uuid,
                    "confirmation": step3_info,
                    "message": f"Order is already in Step 3 (Confirmation/Summary). Evidence photos are uploaded ({stage_info.get('photos_count')} photos). (Pass --submit-step3 to finalize).",
                }
            # If synthesized_from_info is True, GET /confirmation 302-redirected because Step 2 was not submitted;
            # fall through to Step 2 photo upload to advance and finalize the order.

        step1_res = {}
        step2_res = {}
        step3_res = {}

        if current_stage == "STAGE_1_INSTALLATION":
            step1_info = self.fetch_installation_step1(order_uuid)
            if not step1_info.get("success"):
                return {
                    "success": False,
                    "step": 1,
                    "error": f"Failed fetching Step 1 installation form: {step1_info.get('error')}",
                }
            front_p = step1_info.get("front_plate", {})
            rear_p = step1_info.get("rear_plate", {})
            tracker = step1_info.get("tracker", {})

            # Sync Step 1 to local DB
            self.sync_installation_step1_to_local_db(step1_info, order_uuid=order_uuid)

            # Determine target hardware selections from:
            # 1. Method arguments passed directly
            # 2. Local InstallationOrder record
            # 3. Pre-selected ID from ITMS Step 1 form
            order_rec = None
            from django.db import models
            if pair and pair.order:
                order_rec = pair.order
            elif order_uuid:
                order_rec = InstallationOrder.objects.filter(
                    models.Q(itms_order_uuid=order_uuid) | models.Q(order_number=order_identifier)
                ).first()

            raw_front = front_plate_id or (order_rec.front_plate_serial if order_rec else "") or front_p.get("selected_id", "")
            raw_rear = rear_plate_id or (order_rec.rear_plate_serial if order_rec else "") or rear_p.get("selected_id", "")
            raw_tracker = tracker_id or (order_rec.gps_tracker_id if order_rec else "") or tracker.get("selected_id", "")

            # Resolve to valid ITMS option UUIDs
            resolved_front = self.resolve_option_uuid(front_p, raw_front)
            resolved_rear = self.resolve_option_uuid(rear_p, raw_rear)
            resolved_tracker = self.resolve_option_uuid(tracker, raw_tracker)

            # Submit Step 1 ("Save and continue") with ActiveForm validation
            step1_res = self.submit_installation_step1(
                order_uuid=order_uuid,
                front_plate_id=resolved_front,
                back_plate_id=resolved_rear,
                tracker_id=resolved_tracker,
                csrf_token=step1_info.get("csrf_token"),
                just_save=False,
                run_validation_first=True,
                dry_run=dry_run,
            )
            if not step1_res.get("success"):
                return {
                    "success": False,
                    "step": 1,
                    "error": f"Step 1 failed: {step1_res.get('error')}",
                    "details": step1_res,
                }
        else:
            step1_res = {
                "success": True,
                "already_advanced": True,
                "order_uuid": order_uuid,
                "message": "Order already completed Step 1.",
            }

        # Step 2: Resolve photo files
        actual_front = front_photo_path
        actual_rear = rear_photo_path

        if not actual_front or not actual_rear:
            if not pair and order_uuid:
                order_obj = InstallationOrder.objects.filter(itms_order_uuid=order_uuid).first()
                if order_obj:
                    pair = VehicleInstallationPair.objects.filter(order=order_obj).first()
            if pair:
                if not actual_front and pair.front_image:
                    actual_front = pair.front_image.vault_file
                if not actual_rear and pair.rear_image:
                    actual_rear = pair.rear_image.vault_file

        if not actual_front or not actual_rear:
            return {
                "success": True,
                "step1_complete": True,
                "step2_ready": True,
                "order_uuid": order_uuid,
                "message": "Step 1 completed successfully. Order is in Step 2, but evidence photos were not provided.",
            }

        # Fetch fresh CSRF token from Step 2 page
        step2_info = self.fetch_approve_step2(order_uuid)
        csrf_step2 = step2_info.get("csrf_token") if step2_info.get("success") else None

        # Execute Step 2 photo upload
        step2_res = self.upload_installation_step2_photos(
            order_uuid=order_uuid,
            front_photo_path=actual_front,
            rear_photo_path=actual_rear,
            checklist_path=checklist_path,
            csrf_token=csrf_step2,
            vehicle_type="M",
            dry_run=dry_run,
            log_callback=log_callback,
        )

        if not step2_res.get("success"):
            return {
                "success": False,
                "step1": step1_res,
                "step2": step2_res,
                "order_uuid": order_uuid,
                "error": f"Step 2 failed: {step2_res.get('error')}",
            }

        # Optional Step 3 Finalization
        if submit_step3:
            step3_info = self.fetch_confirmation_step3(order_uuid)
            csrf_step3 = step3_info.get("csrf_token") if step3_info.get("success") else None
            # Step 2 has already uploaded actual_front and actual_rear photos to ITMS!
            # Do NOT pass them as replacements in Step 3, so front_plate_touched="0"
            # and ITMS cleanly completes and finalizes the confirmation.
            step3_res = self.submit_confirmation_step3(
                order_uuid=order_uuid,
                front_photo_path=None,
                rear_photo_path=None,
                checklist_path=None,
                csrf_token=csrf_step3,
                dry_run=dry_run,
                log_callback=log_callback,
            )
            step3_ok = step3_res.get("success", False)
            if not step3_ok:
                return {
                    "success": False,
                    "step1": step1_res,
                    "step2": step2_res,
                    "step3": step3_res,
                    "order_uuid": order_uuid,
                    "error": step3_res.get("error", "Step 3 confirmation failed."),
                    "code": step3_res.get("code", "CONFIRMATION_FAILED"),
                }

            # ── STEP 4: POST-SUBMISSION ARCHIVE VERIFICATION ──────────────
            if not dry_run:
                if log_callback:
                    try:
                        log_callback("🔍 Verifying final order status in ITMS Archive...")
                    except Exception:
                        pass
                arch_verif = self.verify_order_archived(order_identifier=order_identifier, order_uuid=order_uuid, pair_id=pair_id)
                if not arch_verif.get("success"):
                    return {
                        "success": True,
                        "verified_in_archive": False,
                        "step1": step1_res,
                        "step2": step2_res,
                        "step3": step3_res,
                        "archive_verification": arch_verif,
                        "order_uuid": order_uuid,

                        "pending_archive_confirmation": True,
                        "is_finalized": True,
                        "redirect_url": step3_res.get("redirect_url", ""),
                        "message": f"Order #{order_identifier} finalized in Step 3. ITMS Archive indexing in background.",
                    }
                return {
                    "success": True,
                    "verified_in_archive": True,
                    "is_finalized": True,
                    "step1": step1_res,
                    "step2": step2_res,
                    "step3": step3_res,
                    "archive_verification": arch_verif,
                    "order_uuid": order_uuid,
                    "redirect_url": step3_res.get("redirect_url", ""),
                    "message": f"Order #{order_identifier} finalized and verified in ITMS Archive.",
                }
            return {
                "success": True,
                "dry_run": True,
                "is_finalized": True,
                "step1": step1_res,
                "step2": step2_res,
                "step3": step3_res,
                "order_uuid": order_uuid,
                "redirect_url": step3_res.get("redirect_url", ""),
                "message": f"[DRY RUN] Order #{order_identifier} Step 3 simulated successfully.",
            }

        return {
            "success": step2_res.get("success", False),
            "step1": step1_res,
            "step2": step2_res,
            "order_uuid": order_uuid,
            "step3_ready": step2_res.get("step3_ready", False),
            "redirect_url": step2_res.get("redirect_url", ""),
            "message": step2_res.get("message", ""),
        }

    def get_status(self) -> Dict[str, Any]:
        """Returns the current session and reachability status summary."""
        self.session_store.load()
        session_data = self.session_store.session
        is_valid = session_data.is_cookie_valid()
        expires_in = int(session_data.expires_at - time.time()) if session_data.expires_at > 0 else 0
        days_left = max(0, round(expires_in / 86400, 1))

        return {
            "url": self.base_url,
            "authenticated": is_valid and session_data.is_authenticated,
            # Was signed in (email known) but the sign-in is no longer valid: ask to sign in again.
            "expired": bool(session_data.user_email or getattr(self.session_store, "expired_email", ""))
                       and not (is_valid and session_data.is_authenticated),
            "expired_email": "" if (is_valid and session_data.is_authenticated)
                             else (session_data.user_email or getattr(self.session_store, "expired_email", "")),
            "user_email": session_data.user_email,
            "user_uuid": session_data.user_uuid,
            "expires_in_days": days_left,
            "last_verified_at": session_data.last_verified_at,
            "session_file": str(self.session_store.storage_path),
            "status_message": session_data.last_status_message,
        }

    # ──────────────────────────────────────────────────────────────────────────
    # Regex / Extraction Helpers
    # ──────────────────────────────────────────────────────────────────────────

    @staticmethod
    def _extract_csrf_from_html(html: str) -> str:
        # Match hidden input
        m = re.search(r'name=["\']_csrf-frontend["\']\s+value=["\']([^"\']+)["\']', html)
        if m:
            return m.group(1)
        # Match meta tag
        m2 = re.search(r'<meta\s+name=["\']csrf-token["\']\s+content=["\']([^"\']+)["\']', html)
        if m2:
            return m2.group(1)
        return ""

    @staticmethod
    def _extract_user_uuid_from_html(html: str) -> str:
        m = re.search(r'/user/([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})', html)
        return m.group(1) if m else ""

    @staticmethod
    def _extract_uuid_from_cookie(cookie_val: str) -> str:
        if not cookie_val:
            return ""
        decoded = urllib.parse.unquote(cookie_val)
        m = re.search(r'([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})', decoded)
        return m.group(1) if m else ""


# Cached client instances per user ID, plus default fallback
_client_cache: Dict[Any, ITMSWebClient] = {}
_default_web_client: Optional[ITMSWebClient] = None


def get_web_client(user: Optional[Any] = None) -> ITMSWebClient:
    global _default_web_client, _client_cache
    if user and getattr(user, "is_authenticated", False):
        user_key = getattr(user, "pk", getattr(user, "id", str(user)))
        if user_key not in _client_cache:
            _client_cache[user_key] = ITMSWebClient(user=user)
        client = _client_cache[user_key]
        client.session_store.load()
        return client

    if _default_web_client is None:
        _default_web_client = ITMSWebClient()
    else:
        _default_web_client.session_store.load()
    return _default_web_client


# Module-level default web client alias
default_web_client = get_web_client()


def background_sync_clients(bond_code: str = "") -> List["ITMSWebClient"]:
    """ITMS clients for background work. A laptop has one operator: its own session. The central
    server never shares one session between operators: one client per connected ITMS account, each
    with that operator's own session (optionally only accounts that can see `bond_code`)."""
    if getattr(settings, "DEPLOYMENT_ROLE", "edge") != "central":
        return [get_web_client()]
    from core.models import OperatorITMSSession
    clients, seen = [], set()
    for sess in (OperatorITMSSession.objects.filter(is_authenticated=True).exclude(itms_email="")
                 .select_related("user").order_by("-saved_at")):
        email = (sess.itms_email or "").strip().lower()
        if email in seen or sess.user is None or not sess.user.is_active:
            continue
        from django.utils import timezone as _tz
        expires = getattr(sess, "expires_at", None)
        if expires is not None and expires <= _tz.now():
            continue   # cookies past their expiry: shown in Backoffice as needing a new sign-in
        if bond_code:
            try:
                from core.services import bond_service
                allowed = bond_service.get_user_allowed_bond_codes(sess.user)
                if allowed is not None and bond_code.upper() not in {b.upper() for b in allowed}:
                    continue
            except Exception:
                pass
        seen.add(email)
        clients.append(get_web_client(user=sess.user))
    return clients


def client_for_bond(bond_code: str = "") -> Optional["ITMSWebClient"]:
    """One ITMS client that can see this bond (for plate / kit look-ups), or None."""
    clients = background_sync_clients(bond_code)
    return clients[0] if clients else None


def background_client(factory=None, bond_code: str = "") -> "ITMSWebClient":
    """The client background look-ups use. Laptop: the machine's session (`factory`, default
    get_web_client). Central: the session of one operator who can see this bond (default: the request's
    bond); a signed-out client if there is none."""
    factory = factory or get_web_client
    if not _is_central_server():
        return factory()
    if not bond_code:
        try:
            from core.services import bond_scope
            bond_code = bond_scope.current_bond() or ""
        except Exception:
            bond_code = ""
    return client_for_bond(bond_code) or factory()


def fallback_itms_account() -> str:
    """The machine-wide ITMS account, used only when nothing better is known (pair, batch, operator).
    On the central server many operators share one process, so its last signed-in account says nothing
    about whose work this is: there it returns "" instead of guessing."""
    if getattr(settings, "DEPLOYMENT_ROLE", "edge") == "central":
        return ""
    return get_current_itms_account()


def get_current_itms_account() -> str:
    """Returns the normalized email of the currently authenticated ITMS account, or empty string if offline."""
    try:
        client = get_web_client()
        session = getattr(getattr(client, "session_store", None), "session", None)
        if getattr(session, "is_authenticated", False) or (hasattr(session, "is_cookie_valid") and session.is_cookie_valid()):
            email = getattr(session, "user_email", "")
            if isinstance(email, str):
                return email.strip().lower()
    except Exception:
        pass
    return ""
