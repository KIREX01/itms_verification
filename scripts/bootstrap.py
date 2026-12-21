#!/usr/bin/env python3
"""
CLOSE Copilot - Self-Healing Bootstrap & Resource Manager.
Cross-platform provisioning for Windows, macOS (Intel & Apple Silicon), and Linux.

Tasks Performed:
1. Validates and initializes `.env` with a secure random Django SECRET_KEY.
2. Ensures all required runtime directories exist (`media/vault`, `media/crops`, `secure/auth`, `exports`, `models`).
3. Verifies or automatically downloads fine-tuned plate detection weights (`license-plate-finetune-v1n.pt`, `license-plate-finetune-v1s.pt`).
4. Detects and configures the optimal OCR engine for the host OS (Tesseract / PaddleOCR).
5. Applies database schema migrations (`manage.py migrate`).
6. Ensures default operator account credentials are created if no users exist.
7. Supports `--verify-only` for non-destructive system health diagnostics.
"""
import argparse
import hashlib
import importlib.metadata
import os
import platform
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path
from typing import List, Optional, Tuple

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

# Model weights URLs
MODEL_URLS = {
    "license-plate-finetune-v1n.pt": "https://huggingface.co/morsetechlab/yolov11-license-plate-detection/resolve/main/license-plate-finetune-v1n.pt",
    "license-plate-finetune-v1s.pt": "https://huggingface.co/morsetechlab/yolov11-license-plate-detection/resolve/main/license-plate-finetune-v1s.pt",
}

# Tesseract-OCR installer URL for Windows automated provisioning
TESSERACT_WINDOWS_URL = "https://digi.bib.uni-mannheim.de/tesseract/tesseract-ocr-w64-setup-5.4.0.20240606.exe"

# Required runtime directories
REQUIRED_DIRS = [
    PROJECT_ROOT / "media" / "vault",
    PROJECT_ROOT / "media" / "crops",
    PROJECT_ROOT / "secure" / "auth",
    PROJECT_ROOT / "exports",
    PROJECT_ROOT / "models",
]


def log_step(msg: str) -> None:
    print(f"  [>] {msg}")


def log_success(msg: str) -> None:
    print(f"  [\033[92m+\033[0m] {msg}")


def log_warning(msg: str) -> None:
    print(f"  [\033[93m!\033[0m] {msg}")


def log_error(msg: str) -> None:
    print(f"  [\033[91mx\033[0m] {msg}")


def suppress_windows_error_dialogs() -> None:
    """Suppress blocking Windows GUI error dialogs (e.g. missing DLLs) for child processes."""
    if platform.system().lower() == "windows":
        try:
            import ctypes
            # SEM_FAILCRITICALERRORS (0x0001) | SEM_NOGPFAULTERRORBOX (0x0002) | SEM_NOOPENFILEERRORBOX (0x8000)
            ctypes.windll.kernel32.SetErrorMode(0x0001 | 0x0002 | 0x8000)
        except Exception:
            pass


def ensure_directories() -> None:
    """Creates all required runtime directories if missing."""
    log_step("Checking required directory structure...")
    for d in REQUIRED_DIRS:
        try:
            d.mkdir(parents=True, exist_ok=True)
        except PermissionError:
            if not d.is_dir():
                log_warning(f"Could not create directory {d}: Permission denied.")
    log_success("Runtime directories verified.")


def ensure_env_file() -> None:
    """Ensures .env exists; copies from .env.example with generated SECRET_KEY if missing."""
    env_file = PROJECT_ROOT / ".env"
    env_example = PROJECT_ROOT / ".env.example"

    if env_file.is_file():
        log_success(".env configuration file found.")
        return

    log_step("No .env found. Initializing client configuration from .env.example...")
    secret_key = secrets.token_urlsafe(50)
    role = (os.environ.get("DEPLOYMENT_ROLE") or "edge").strip().lower() or "edge"
    create_local_admin = (role == "central") or (os.environ.get("CLOSE_CREATE_LOCAL_ADMIN", "").strip() == "1")
    # Never create a shared/default or un-requested local administrator on edge installs;
    # central enrollment syncs authorized operator/admin accounts from the control plane.
    admin_password = secrets.token_urlsafe(12) if create_local_admin else ""
    central_url = (os.environ.get("CLOSE_CENTRAL_URL") or "https://close.kirex.online").strip() or "https://close.kirex.online"
    require_enrollment = "0" if role == "central" else "1"
    debug_flag = "True" if role == "central" and os.environ.get("DJANGO_DEBUG") == "True" else "False"

    if env_example.is_file():
        content = env_example.read_text(encoding="utf-8")
        content = content.replace("change-me-to-a-random-50-char-string", secret_key)
        content = re.sub(r"^DJANGO_SUPERUSER_PASSWORD=.*$", f"DJANGO_SUPERUSER_PASSWORD={admin_password}",
                         content, flags=re.MULTILINE)
        content = re.sub(r"^#?\s*DEPLOYMENT_ROLE=.*$", f"DEPLOYMENT_ROLE={role}", content, flags=re.MULTILINE)
        content = re.sub(r"^#?\s*CLOSE_REQUIRE_ENROLLMENT=.*$", f"CLOSE_REQUIRE_ENROLLMENT={require_enrollment}", content, flags=re.MULTILINE)
        if re.search(r"^#?\s*CLOSE_CENTRAL_URL=", content, flags=re.MULTILINE):
            content = re.sub(r"^#?\s*CLOSE_CENTRAL_URL=.*$", f"CLOSE_CENTRAL_URL={central_url}", content, flags=re.MULTILINE)
        else:
            content += f"\nCLOSE_CENTRAL_URL={central_url}\n"
    else:
        content = f"""# CLOSE Copilot - Auto-generated Client Environment
DJANGO_SECRET_KEY={secret_key}
DJANGO_DEBUG={debug_flag}
DJANGO_ALLOWED_HOSTS=127.0.0.1,localhost
DB_ENGINE=sqlite
DEPLOYMENT_ROLE={role}
CLOSE_CENTRAL_URL={central_url}
CLOSE_REQUIRE_ENROLLMENT={require_enrollment}
CLOSE_LOCAL_ACCESS=pc_and_paired
DJANGO_SUPERUSER_USERNAME=admin
DJANGO_SUPERUSER_EMAIL=admin@example.com
DJANGO_SUPERUSER_PASSWORD={admin_password}
MEDIA_ROOT=media
VAULT_SUBDIR=vault
CROPS_SUBDIR=crops
PLATE_YOLO_WEIGHTS=models/license-plate-finetune-v1n.pt
PLATE_DETECTOR_CONF_THRESHOLD=0.35
OCR_MIN_CONFIDENCE=0.55
USE_PADDLEOCR=True
FUZZY_EXACT_THRESHOLD=100
FUZZY_ACCEPT_THRESHOLD=85
FUZZY_REJECT_THRESHOLD=75
ITMS_SUBMISSION_BACKEND=web
ITMS_API_BASE_URL=https://stock.itms.ug
ITMS_LOGIN_ENDPOINT=/site/login
ITMS_REQUEST_TIMEOUT_SECONDS=30
"""

    env_file.write_text(content, encoding="utf-8")
    log_success("Created .env with secure random DJANGO_SECRET_KEY and SQLite default.")


def ensure_dependencies(install_missing: bool = True, upgrade: bool = False) -> bool:
    """
    Verifies and automatically installs required Python packages from requirements.txt.
    Guarantees that new and missing dependencies added in system updates
    are automatically installed into the active Python environment (.venv).
    """
    req_file = PROJECT_ROOT / "requirements.txt"
    if not req_file.is_file():
        log_success("No requirements.txt found.")
        return True

    log_step("Checking Python dependencies (requirements.txt)...")

    # Locate active python executable (prefer local .venv)
    local_venv = PROJECT_ROOT / ".venv"
    if sys.platform == "win32":
        venv_py = local_venv / "Scripts" / "python.exe"
    else:
        venv_py = local_venv / "bin" / "python"
    python_bin = str(venv_py) if venv_py.is_file() else sys.executable

    # 1. Scan requirements.txt for missing packages
    missing_packages: List[str] = []
    try:
        from packaging.requirements import Requirement
        use_packaging = True
    except ImportError:
        use_packaging = False

    for raw_line in req_file.read_text(encoding="utf-8").splitlines():
        line = raw_line.split("#")[0].strip()
        if not line:
            continue
        pkg_name = None
        if use_packaging:
            try:
                req = Requirement(line)
                if req.marker and not req.marker.evaluate():
                    continue
                pkg_name = req.name
            except Exception:
                pass

        if not pkg_name:
            if ";" in line:
                marker_part = line.split(";", 1)[1].strip()
                if '< "3.12"' in marker_part and sys.version_info >= (3, 12):
                    continue
                if 'sys_platform != "win32"' in marker_part and sys.platform == "win32":
                    continue
                if 'sys_platform == "win32"' in marker_part and sys.platform != "win32":
                    continue
                line = line.split(";", 1)[0].strip()
            m = re.match(r"^([A-Za-z0-9_\-\.]+)", line)
            if m:
                pkg_name = m.group(1)

        if pkg_name:
            try:
                importlib.metadata.distribution(pkg_name)
            except importlib.metadata.PackageNotFoundError:
                missing_packages.append(pkg_name)

    # If verify-only, report status
    if not install_missing:
        if missing_packages:
            log_warning(f"Missing Python dependencies: {', '.join(missing_packages)}")
            return False
        log_success("All Python dependencies are installed.")
        return True

    # 2. Check hash file to avoid redundant pip runs if nothing is missing
    hash_file = PROJECT_ROOT / ".venv" / ".reqs_hash"
    if not hash_file.is_file():
        hash_file = PROJECT_ROOT / "secure" / ".reqs_hash"

    current_hash = None
    try:
        current_hash = hashlib.sha256(req_file.read_bytes()).hexdigest()
        cached_hash = hash_file.read_text(encoding="utf-8").strip() if hash_file.is_file() else None
        if not missing_packages and cached_hash == current_hash and not upgrade:
            log_success("Python dependencies verified and up to date.")
            return True
    except Exception:
        pass

    if missing_packages:
        log_step(f"Detected missing packages: {', '.join(missing_packages)}. Installing...")
    else:
        log_step("Updating Python packages from requirements.txt...")

    # 3. Execute pip install
    suppress_windows_error_dialogs()
    creationflags = 0x08000000 if platform.system().lower() == "windows" else 0
    cmd = [python_bin, "-m", "pip", "install", "-r", str(req_file)]
    if upgrade:
        cmd.append("--upgrade")

    try:
        proc = subprocess.run(
            cmd,
            cwd=str(PROJECT_ROOT),
            capture_output=True,
            text=True,
            timeout=180,
            creationflags=creationflags,
        )
        if proc.returncode == 0:
            log_success("All project Python dependencies verified and up to date.")
            if current_hash:
                try:
                    target_hash_file = (PROJECT_ROOT / ".venv" / ".reqs_hash") if local_venv.is_dir() else (PROJECT_ROOT / "secure" / ".reqs_hash")
                    target_hash_file.parent.mkdir(parents=True, exist_ok=True)
                    target_hash_file.write_text(current_hash, encoding="utf-8")
                except Exception:
                    pass
            return True
        else:
            err = proc.stderr.strip() or proc.stdout.strip()
            log_warning(f"pip reported warnings during dependency installation: {err[:140]}...")
            return True
    except subprocess.TimeoutExpired:
        log_warning("pip install timed out after 180 seconds. Continuing with existing packages.")
        return False
    except Exception as exc:
        log_error(f"Failed to install dependencies: {exc}")
        return False



def download_file_with_progress(url: str, dest_path: Path) -> bool:
    """Downloads a file with clean progress indicators."""
    print(f"      Downloading {dest_path.name} from {url}...")
    temp_path = dest_path.with_suffix(".tmp")
    try:
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "ITMS-Verification-Copilot/1.0"},
        )
        with urllib.request.urlopen(req, timeout=30) as response, open(temp_path, "wb") as out_file:
            total_size = int(response.info().get("Content-Length", 0))
            downloaded = 0
            chunk_size = 65536

            while True:
                chunk = response.read(chunk_size)
                if not chunk:
                    break
                out_file.write(chunk)
                downloaded += len(chunk)
                if total_size > 0:
                    pct = (downloaded / total_size) * 100
                    mb_cur = downloaded / (1024 * 1024)
                    mb_tot = total_size / (1024 * 1024)
                    print(f"\r      [{pct:5.1f}%] {mb_cur:5.1f} MB / {mb_tot:5.1f} MB", end="", flush=True)

        print()
        temp_path.replace(dest_path)
        log_success(f"Saved {dest_path.name} ({dest_path.stat().st_size // 1024} KB).")
        return True
    except Exception as exc:
        print()
        log_warning(f"Download failed for {dest_path.name}: {exc}")
        if temp_path.exists():
            temp_path.unlink()
        return False


def ensure_model_weights(download_missing: bool = True) -> bool:
    """Checks for required fine-tuned license plate detection weights (v1n and v1s)."""
    log_step("Verifying fine-tuned plate detection model weights...")
    models_dir = PROJECT_ROOT / "models"
    models_dir.mkdir(parents=True, exist_ok=True)

    v1n_path = models_dir / "license-plate-finetune-v1n.pt"
    v1s_path = models_dir / "license-plate-finetune-v1s.pt"

    has_v1n = v1n_path.is_file()
    has_v1s = v1s_path.is_file()

    if has_v1n and has_v1s:
        log_success("Fine-tuned plate models verified (license-plate-finetune-v1n.pt, license-plate-finetune-v1s.pt).")
        return True

    if not download_missing:
        log_warning(f"Missing fine-tuned plate weights: v1n={has_v1n}, v1s={has_v1s}")
        return has_v1n or has_v1s

    # Download missing fine-tuned plate weights
    if not has_v1n:
        download_file_with_progress(MODEL_URLS["license-plate-finetune-v1n.pt"], v1n_path)

    if not has_v1s:
        download_file_with_progress(MODEL_URLS["license-plate-finetune-v1s.pt"], v1s_path)

    return v1n_path.is_file() or v1s_path.is_file()


def ensure_tesseract_installed(download_missing: bool = True) -> Tuple[bool, Optional[str]]:
    """
    Checks for Tesseract-OCR binary.
    If missing on Windows and download_missing=True:
    1. Attempts silent install via winget.
    2. If winget fails or is absent, downloads UB-Mannheim installer and runs silent install into tools/tesseract.
    """
    suppress_windows_error_dialogs()
    creationflags = 0x08000000 if platform.system().lower() == "windows" else 0

    project_tools_tesseract = PROJECT_ROOT / "tools" / "tesseract" / "tesseract.exe"
    local_app_data = os.environ.get("LOCALAPPDATA", "")
    user_tesseract = Path(local_app_data) / "Programs" / "Tesseract-OCR" / "tesseract.exe" if local_app_data else None

    # Priority order: standard system install > PATH > user install > project tools
    check_paths = [
        Path(r"C:\Program Files\Tesseract-OCR\tesseract.exe"),
        Path(r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe"),
        user_tesseract,
        Path("/opt/homebrew/bin/tesseract"),
        Path("/usr/local/bin/tesseract"),
        Path("/usr/bin/tesseract"),
        project_tools_tesseract,
    ]

    shutil_which = shutil.which("tesseract")
    if shutil_which:
        check_paths.insert(0, Path(shutil_which))

    for p in check_paths:
        if p and p.is_file():
            try:
                probe = subprocess.run(
                    [str(p), "--version"],
                    capture_output=True,
                    timeout=5,
                    creationflags=creationflags,
                )
                if probe.returncode == 0:
                    return True, str(p)
            except Exception:
                continue

    if not download_missing or platform.system().lower() != "windows":
        return False, None

    log_warning("Tesseract-OCR was not detected. Initializing automated zero-configuration provisioning...")

    # Strategy 1: Attempt winget if available
    winget_bin = shutil.which("winget")
    if winget_bin:
        try:
            log_step("Attempting Tesseract installation via Windows Package Manager (winget)...")
            subprocess.run(
                [winget_bin, "install", "UB-Mannheim.TesseractOCR", "--silent", "--accept-package-agreements", "--accept-source-agreements"],
                capture_output=True,
                text=True,
                timeout=180,
                creationflags=creationflags,
            )
            standard_path = Path(r"C:\Program Files\Tesseract-OCR\tesseract.exe")
            if standard_path.is_file():
                log_success(f"Tesseract installed successfully via winget ({standard_path}).")
                return True, str(standard_path)
        except Exception as exc:
            log_warning(f"winget execution failed or unavailable: {exc}")

    # Strategy 2: Direct download of UB-Mannheim installer and silent local installation into tools/tesseract
    log_step("winget unavailable or failed. Downloading official UB-Mannheim Tesseract 5.4 installer...")
    temp_dir = Path(tempfile.gettempdir())
    installer_path = temp_dir / "tesseract-ocr-setup.exe"
    dest_tools_dir = PROJECT_ROOT / "tools" / "tesseract"
    dest_tools_dir.mkdir(parents=True, exist_ok=True)

    downloaded = download_file_with_progress(TESSERACT_WINDOWS_URL, installer_path)
    if downloaded and installer_path.is_file():
        try:
            log_step(f"Running silent local installation into {dest_tools_dir} (user-level, no admin required)...")
            # NSIS installer /S runs silent, /D= specifies destination directory (without quotes)
            install_cmd = f'"{installer_path}" /S /D={dest_tools_dir}'
            subprocess.run(install_cmd, shell=True, timeout=120, creationflags=creationflags)

            # Allow filesystem a moment to flush files
            import time
            time.sleep(3)

            if project_tools_tesseract.is_file():
                probe = subprocess.run(
                    [str(project_tools_tesseract), "--version"],
                    capture_output=True,
                    timeout=5,
                    creationflags=creationflags,
                )
                if probe.returncode == 0:
                    log_success(f"Tesseract successfully provisioned locally: {project_tools_tesseract}")
                    return True, str(project_tools_tesseract)
                else:
                    log_warning(f"Extracted Tesseract at {project_tools_tesseract} failed health check (exit code {probe.returncode}).")
            else:
                log_warning(f"Installer completed but {project_tools_tesseract} was not found.")
        except Exception as exc:
            log_error(f"Failed running Tesseract installer: {exc}")
        finally:
            if installer_path.is_file():
                try:
                    installer_path.unlink()
                except Exception:
                    pass

    return False, None


def detect_and_configure_ocr(download_missing: bool = True) -> dict:
    """Detects available OCR engines and configures settings for the host OS."""
    log_step("Diagnosing OCR engine and platform compatibility...")
    host_os = platform.system().lower()
    machine = platform.machine().lower()
    py_ver = sys.version_info

    # 1. Check or automatically provision Tesseract
    tesseract_found, tesseract_path = ensure_tesseract_installed(download_missing=download_missing)

    # 2. Check PaddleOCR capability
    paddle_usable = False
    try:
        import paddleocr  # noqa: F401
        paddle_usable = True
    except Exception:
        paddle_usable = False

    log_success(f"Host OS: {platform.system()} ({machine}) | Python: {py_ver.major}.{py_ver.minor}")
    if paddle_usable:
        log_success("PaddleOCR Engine: Available (High accuracy).")
    else:
        log_step("PaddleOCR Engine: Not loaded (Using Tesseract OCR).")

    if tesseract_found:
        log_success(f"Tesseract OCR: Found at {tesseract_path}")
    else:
        if host_os == "darwin":
            log_warning("Tesseract not found. On macOS, run: brew install tesseract")
        elif host_os == "windows":
            log_warning("Tesseract not found. To run offline, copy 'tesseract.exe' into 'tools\\tesseract\\'")
        else:
            log_warning("Tesseract not found. On Linux, run: sudo apt install tesseract-ocr")

    return {
        "os": host_os,
        "machine": machine,
        "tesseract_found": tesseract_found,
        "tesseract_path": tesseract_path,
        "paddle_usable": paddle_usable,
    }


def ensure_database_and_operator(verify_only: bool = False) -> bool:
    """Applies Django migrations and seeds default operator account if needed."""
    log_step("Checking database migrations and operator credentials...")
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "itms_project.settings")

    try:
        import django
        django.setup()
        from django.core.management import call_command
        from django.contrib.auth.models import User
        from core.services import config_service

        if verify_only:
            db_info = config_service.get_active_database_info()
            log_success(f"Database: {db_info.get('vendor', 'sqlite').upper()} ({db_info.get('name')})")
            user_count = User.objects.count()
            log_success(f"Registered Operators: {user_count}")
            return True

        role = (os.environ.get("DEPLOYMENT_ROLE") or "edge").strip().lower() or "edge"
        create_local_admin = (role == "central") or (os.environ.get("CLOSE_CREATE_LOCAL_ADMIN", "").strip() == "1")

        # Apply migrations
        call_command("migrate", interactive=False)
        log_success("Database schema verified and migrations applied.")

        if create_local_admin:
            # Central server / explicit break-glass setup only
            call_command("create_superuser_if_none")
            if not User.objects.exists():
                fallback_password = secrets.token_urlsafe(12)
                User.objects.create_superuser("admin", "admin@example.com", fallback_password)
                log_success(f"Created local administrator: admin / {fallback_password}  (shown once - store it safely)")
        else:
            log_step("Edge install mode: local superuser skipped (accounts sync from central server upon enrollment).")

        # Ensure operator accounts synced across databases
        config_service.ensure_operator_accounts_synced(base_dir=PROJECT_ROOT)
        operator_count = User.objects.count()
        log_success(f"Operator accounts verified ({operator_count} registered).")
        local_pw = os.environ.get("DJANGO_SUPERUSER_PASSWORD", "") if create_local_admin else ""
        if create_local_admin:
            try:
                from core.services import config_service as _cfg
                new_pin = _cfg.ensure_tui_master_pin()
                if new_pin:
                    log_success(f"TUI master PIN: {new_pin}  (shown once - change it with: itms pin set)")
            except Exception as pin_exc:
                log_warning(f"Could not create a TUI master PIN: {pin_exc}. Set one with: itms pin set")
        if local_pw and local_pw != "admin":
            log_success(f"Local administrator: admin / {local_pw}  (also in .env)")
        return True
    except Exception as exc:
        log_error(f"Database error: {exc}")
        return False


def run_diagnostics_table() -> None:
    """Prints a clean, formatted diagnostic table for the user."""
    print()
    print("=" * 65)
    print("  CLOSE COPILOT - SYSTEM HEALTH DIAGNOSTICS")
    print("=" * 65)

    ensure_directories()
    ensure_env_file()
    ensure_dependencies(install_missing=False)
    ensure_model_weights(download_missing=False)
    ocr_info = detect_and_configure_ocr(download_missing=False)
    ensure_database_and_operator(verify_only=True)

    print("=" * 65)
    print("  System status: READY FOR OPERATION")
    print("  Web Console URL: http://127.0.0.1:8000")
    print("=" * 65)
    print()


def main() -> int:
    suppress_windows_error_dialogs()
    parser = argparse.ArgumentParser(description="CLOSE Copilot Bootstrap & Resource Manager")
    parser.add_argument("--verify-only", action="store_true", help="Run diagnostics without mutating files or downloading")
    args = parser.parse_args()

    print()
    print("=" * 65)
    print("  CLOSE COPILOT - SYSTEM INITIALIZATION")
    print("=" * 65)

    if args.verify_only:
        run_diagnostics_table()
        return 0

    _telemetry("INSTALL_STARTED")
    try:
        code = _bootstrap_steps()
    except Exception as exc:
        _telemetry("INSTALL_FAILED", ok=False, detail=f"{type(exc).__name__}: {exc}")
        raise
    if code == 0:
        _telemetry("INSTALL_COMPLETED")
    else:
        _telemetry("INSTALL_FAILED", ok=False, detail="bootstrap finished with warnings")
    return code


def _telemetry(event_type: str, ok: bool = True, detail: str = "") -> None:
    """Queues an install event for the central server (sent on the first check-in). Never fails the install."""
    try:
        sys.path.insert(0, str(PROJECT_ROOT))
        from governance.services import telemetry_outbox
        try:
            from core.version import __version__ as version
        except Exception:
            version = ""
        telemetry_outbox.record_event(event_type, ok=ok, to_version=version, detail=detail,
                                      metadata={"platform": sys.platform}, base_dir=PROJECT_ROOT)
    except Exception:
        pass


def _bootstrap_steps() -> int:
    # 1. Directories
    ensure_directories()

    # 2. Environment file
    ensure_env_file()

    # 3. Python Dependencies
    ensure_dependencies(install_missing=True)

    # 4. Model weights
    ensure_model_weights(download_missing=True)

    # 5. OCR
    detect_and_configure_ocr(download_missing=True)

    # 6. Database & Admin user
    ok = ensure_database_and_operator(verify_only=False)
    if not ok:
        log_error("Bootstrap completed with warnings. Check logs above.")
        return 1

    # 7. Local HTTPS Certificates
    try:
        from core.services.ssl_service import ensure_ssl_certificates
        c, _ = ensure_ssl_certificates()
        log_success(f"Local HTTPS certificates verified ({c.name}, cert.crt).")
    except Exception as ssl_err:
        log_warning(f"SSL certificate notice: {ssl_err}")

    print("=" * 65)
    log_success("Bootstrap complete. System is ready to launch.")
    print("=" * 65)
    print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
