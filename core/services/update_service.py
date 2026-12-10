"""
CLOSE Copilot - GitHub Releases Update Engine.
Provides non-destructive update detection and safe distribution management.

Key Guarantees:
1. Compares semantic versions against GitHub Releases API (https://api.github.com/repos/KIREX01/itms_verification/releases/latest).
2. Uses local caching (12 hours) to avoid hitting GitHub rate limits or stalling offline machines.
3. Supports both Git repositories and standalone ZIP release installations.
4. Strictly protects and preserves operator data during updates:
   - SQLite database (`db.sqlite3`)
   - Evidence vault & crops (`media/vault/`, `media/crops/`)
   - Secure credentials and sessions (`secure/`, `.env`, `config.json`)
   - Virtual environments (`.venv/`)
"""
import json
import logging
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
import zipfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from core.version import GITHUB_RELEASES_URL, GITHUB_REPO, __version__, is_newer_version, parse_version

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
CACHE_FILE = PROJECT_ROOT / "secure" / ".update_cache.json"
CACHE_TTL_HOURS = 12

# Files and directories that MUST NEVER be overwritten during an update
PROTECTED_PATHS = {
    "db.sqlite3",
    ".env",
    "config.json",
    ".venv",
    "venv",
    "media",
    "secure",
    "exports",
    "tools",
}


def _get_cache() -> Optional[Dict[str, Any]]:
    """Loads cached update check if still within TTL."""
    if not CACHE_FILE.is_file():
        return None
    try:
        data = json.loads(CACHE_FILE.read_text(encoding="utf-8"))
        cached_at = datetime.fromisoformat(data.get("cached_at", "2000-01-01T00:00:00"))
        if datetime.now() - cached_at < timedelta(hours=CACHE_TTL_HOURS):
            return data.get("result")
    except Exception as exc:
        logger.debug("Could not read update cache: %s", exc)
    return None


def _save_cache(result: Dict[str, Any]) -> None:
    """Saves update check result to cache file."""
    try:
        CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "cached_at": datetime.now().isoformat(),
            "result": result,
        }
        CACHE_FILE.write_text(json.dumps(data, indent=2), encoding="utf-8")
    except Exception as exc:
        logger.debug("Could not write update cache: %s", exc)


def _is_platform_asset_match(aname: str) -> bool:
    """Matches release archive name against host OS conventions."""
    if sys.platform == "win32":
        return "-windows.zip" in aname or ("windows" in aname and aname.endswith(".zip"))
    return "-linux" in aname or "ubuntu" in aname


def _resolve_platform_asset(assets: list[dict[str, Any]]) -> Optional[str]:
    """Finds best matching platform release asset URL or fallback archive."""
    generic_asset = None
    for asset in assets:
        aname = asset.get("name", "").lower()
        if _is_platform_asset_match(aname):
            return asset.get("browser_download_url")
        if aname.endswith((".zip", ".tar.gz")):
            generic_asset = asset.get("browser_download_url")
    return generic_asset


def _self_update_refused() -> Optional[Dict[str, Any]]:
    """Feature flag feature.self_update (Backoffice > Controls > Features)."""
    try:
        from governance.services.flags import feature_on
        if feature_on("feature.self_update"):
            return None
    except Exception:
        return None
    return {"success": False, "error": "Updates are turned off by the administrator (feature: Self-update)."}


def release_branch() -> str:
    """Updates follow the platform release branch, which only ever carries finished releases."""
    import sys
    return "release/windows" if sys.platform == "win32" else "release/linux"


class UpdateService:
    """Manages update checks and safe system upgrading via GitHub Releases."""

    @staticmethod
    def check_for_updates(force: bool = False) -> Dict[str, Any]:
        """
        Checks GitHub Releases API for newer version tags.
        Returns detailed update metadata and changelog.
        """
        if not force:
            cached = _get_cache()
            if cached:
                cached["from_cache"] = True
                return cached

        result: Dict[str, Any] = {
            "success": False,
            "update_available": False,
            "current_version": __version__,
            "latest_version": __version__,
            "release_name": f"v{__version__}",
            "release_notes": "",
            "html_url": f"https://github.com/{GITHUB_REPO}/releases",
            "published_at": "",
            "download_url": "",
            "is_git": (PROJECT_ROOT / ".git").is_dir(),
            "error": None,
        }

        try:
            req = urllib.request.Request(
                GITHUB_RELEASES_URL,
                headers={
                    "User-Agent": f"ITMS-Verification-Copilot/{__version__}",
                    "Accept": "application/vnd.github.v3+json",
                },
            )
            with urllib.request.urlopen(req, timeout=5) as response:
                if response.status == 200:
                    payload = json.loads(response.read().decode("utf-8"))
                    tag_name = payload.get("tag_name", "").strip().lstrip("vV")
                    remote_name = payload.get("name") or f"Release v{tag_name}"
                    body = payload.get("body", "").strip()
                    html_url = payload.get("html_url", "")
                    published = payload.get("published_at", "")
                    zip_url = payload.get("zipball_url", "")

                    # Check for attached platform-specific release asset (Windows vs Linux)
                    assets = payload.get("assets", [])
                    matched_asset = _resolve_platform_asset(assets)
                    if matched_asset:
                        zip_url = matched_asset

                    newer = is_newer_version(tag_name, __version__)

                    result.update({
                        "success": True,
                        "update_available": newer,
                        "current_version": __version__,
                        "latest_version": tag_name,
                        "release_name": remote_name,
                        "release_notes": body,
                        "html_url": html_url,
                        "published_at": published,
                        "download_url": zip_url,
                    })
                    _save_cache(result)
                    return result
        except urllib.error.HTTPError as err:
            # 404 means no releases published yet
            if err.code == 404:
                result.update({
                    "success": True,
                    "update_available": False,
                    "release_notes": "No remote releases found on GitHub. System is on latest development branch.",
                })
                _save_cache(result)
                return result
            result["error"] = f"GitHub API error: {err.code} {err.reason}"
        except urllib.error.URLError as err:
            result["error"] = f"Network offline or connection timed out ({err.reason})"
        except Exception as exc:
            result["error"] = f"Unexpected error checking updates: {exc}"

        return result

    @staticmethod
    def validate_download_url(url: Optional[str]) -> bool:
        """
        Validates that a download URL points to an authentic GitHub release or repository archive (CWE-918).
        Only https:// URLs from github.com and official GitHub CDN hosts are permitted.
        """
        if not url or not isinstance(url, str):
            return False
        import urllib.parse
        parsed = urllib.parse.urlparse(url.strip())
        if parsed.scheme.lower() != "https":
            return False
        host = (parsed.hostname or "").lower()
        trusted_hosts = {
            "github.com",
            "api.github.com",
            "codeload.github.com",
            "objects.githubusercontent.com",
            "raw.githubusercontent.com",
        }
        if host in trusted_hosts or host.endswith(".github.com") or host.endswith(".githubusercontent.com"):
            return True
        return False

    @staticmethod
    def _record_rollback_point() -> None:
        """Records current Git commit or release state before applying updates."""
        try:
            pt_file = PROJECT_ROOT / "secure" / ".rollback_point"
            pt_file.parent.mkdir(parents=True, exist_ok=True)
            info = {
                "timestamp": datetime.now().isoformat(),
                "version": __version__,
            }
            if (PROJECT_ROOT / ".git").is_dir() and shutil.which("git"):
                rev_proc = subprocess.run(
                    ["git", "rev-parse", "HEAD"],
                    cwd=PROJECT_ROOT,
                    capture_output=True,
                    text=True,
                    timeout=5,
                )
                if rev_proc.returncode == 0:
                    info["commit"] = rev_proc.stdout.strip()
            pt_file.write_text(json.dumps(info, indent=2), encoding="utf-8")
        except Exception as exc:
            logger.debug("Could not record rollback point: %s", exc)

    @staticmethod
    def get_rollback_candidates() -> list[dict[str, Any]]:
        """
        Retrieves list of previous stable release tags or rollback points.
        Returns list of dicts: [{"tag": "v1.0.9", "version": "1.0.9", "description": "Release v1.0.9"}]
        """
        candidates: list[dict[str, Any]] = []
        is_git = (PROJECT_ROOT / ".git").is_dir()

        if is_git and shutil.which("git"):
            try:
                tags_proc = subprocess.run(
                    ["git", "tag", "-l", "v*", "--sort=-v:refname"],
                    cwd=PROJECT_ROOT,
                    capture_output=True,
                    text=True,
                    timeout=5,
                )
                if tags_proc.returncode == 0:
                    for line in tags_proc.stdout.splitlines():
                        tag = line.strip()
                        if tag and tag != f"v{__version__}":
                            ver_num = tag.lstrip("v")
                            candidates.append({
                                "tag": tag,
                                "version": ver_num,
                                "description": f"Release {tag}",
                                "type": "git_tag",
                            })
            except Exception as exc:
                logger.debug("Error retrieving git tags: %s", exc)

        pt_file = PROJECT_ROOT / "secure" / ".rollback_point"
        if pt_file.is_file():
            try:
                data = json.loads(pt_file.read_text(encoding="utf-8"))
                rb_ver = data.get("version")
                rb_commit = data.get("commit")
                if rb_ver and rb_ver != __version__:
                    tag_name = f"v{rb_ver}"
                    if not any(c.get("tag") == tag_name for c in candidates):
                        candidates.insert(0, {
                            "tag": tag_name,
                            "version": rb_ver,
                            "commit": rb_commit,
                            "description": f"Pre-Update Snapshot ({tag_name})",
                            "type": "snapshot",
                        })
            except Exception as exc:
                logger.debug("Error reading rollback point file: %s", exc)

        if not candidates:
            for fallback_ver in ["1.0.9", "1.0.8", "1.0.7"]:
                if fallback_ver != __version__:
                    candidates.append({
                        "tag": f"v{fallback_ver}",
                        "version": fallback_ver,
                        "description": f"Release v{fallback_ver}",
                        "type": "remote_release",
                    })

        return candidates

    @staticmethod
    def rollback_version(target_identifier: Optional[str] = None) -> Dict[str, Any]:
        refused = _self_update_refused()
        if refused:
            return refused
        """
        Rolls back application code to a previous release tag or snapshot point.
        Strictly preserves operator data: database (db.sqlite3), evidence vault (media/vault/),
        crops (media/crops/), and credentials (.env, secure/).
        """
        candidates = UpdateService.get_rollback_candidates()
        if not target_identifier:
            if candidates:
                target_identifier = candidates[0].get("tag") or candidates[0].get("commit")
            else:
                target_identifier = "v1.0.9"

        clean_tag = target_identifier.strip()
        is_git = (PROJECT_ROOT / ".git").is_dir()

        if is_git and shutil.which("git"):
            try:
                subprocess.run(["git", "fetch", "--tags", "origin"], cwd=PROJECT_ROOT, capture_output=True, timeout=30)
                subprocess.run(["git", "stash"], cwd=PROJECT_ROOT, capture_output=True, timeout=10)

                checkout_proc = subprocess.run(
                    ["git", "checkout", clean_tag],
                    cwd=PROJECT_ROOT,
                    capture_output=True,
                    text=True,
                    timeout=20,
                )
                if checkout_proc.returncode != 0:
                    reset_proc = subprocess.run(
                        ["git", "reset", "--hard", clean_tag],
                        cwd=PROJECT_ROOT,
                        capture_output=True,
                        text=True,
                        timeout=20,
                    )
                    if reset_proc.returncode != 0:
                        return {
                            "success": False,
                            "error": f"Failed to checkout {clean_tag}: {checkout_proc.stderr or reset_proc.stderr}",
                        }

                post_ok, post_msg = UpdateService._run_post_update_tasks()
                if not post_ok:
                    return {"success": False, "error": post_msg}

                if CACHE_FILE.is_file():
                    CACHE_FILE.unlink()

                return {
                    "success": True,
                    "target_version": clean_tag,
                    "message": f"Successfully rolled back code to {clean_tag}. Please restart application services.",
                    "restart_required": True,
                }
            except Exception as exc:
                return {"success": False, "error": f"Git rollback error: {exc}"}
        else:
            archive_url = f"https://github.com/{GITHUB_REPO}/archive/refs/tags/{clean_tag}.zip"
            return UpdateService._apply_zip_update(archive_url)

    @staticmethod
    def apply_update(download_url: Optional[str] = None) -> Dict[str, Any]:
        refused = _self_update_refused()
        if refused:
            return refused
        """
        Executes a safe in-place upgrade.
        1. Records pre-update rollback snapshot.
        2. If explicit download_url is provided, downloads and applies release archive.
        3. If .git is present, pulls changes via git.
        4. If standalone/zip, downloads release asset or main branch archive.
        5. Runs pip install and Django migrations.
        6. Verifies system integrity.
        """
        UpdateService._record_rollback_point()
        result = UpdateService._apply_update_inner(download_url)
        try:
            from governance.services import telemetry_outbox
            telemetry_outbox.record_event(
                "UPDATE_APPLIED" if result.get("success") else "UPDATE_FAILED", ok=bool(result.get("success")),
                from_version=__version__, to_version=str(result.get("version") or result.get("new_version") or ""),
                detail="" if result.get("success") else str(result.get("error") or result.get("message") or "")[:500],
            )
        except Exception:
            pass
        return result

    @staticmethod
    def _apply_update_inner(download_url: Optional[str] = None) -> Dict[str, Any]:
        if download_url:
            if not UpdateService.validate_download_url(download_url):
                return {"success": False, "error": f"Untrusted download URL: {download_url}"}
            return UpdateService._apply_zip_update(download_url)

        is_git = (PROJECT_ROOT / ".git").is_dir()

        if is_git:
            return UpdateService._apply_git_update()
        else:
            return UpdateService._apply_zip_update(download_url)

    @staticmethod
    def _apply_git_update() -> Dict[str, Any]:
        """Performs non-destructive git pull rebase."""
        if not shutil.which("git"):
            return {
                "success": False,
                "error": "Git executable is not installed or not found in system PATH.",
            }
        try:
            # Check for uncommitted changes in tracked files
            status_proc = subprocess.run(
                ["git", "status", "--porcelain"],
                cwd=PROJECT_ROOT,
                capture_output=True,
                text=True,
                timeout=10,
            )
            dirty_files = [line.strip() for line in status_proc.stdout.splitlines() if line.startswith((" M", "M "))]
            if dirty_files:
                logger.warning("Local code modifications detected before update: %s", dirty_files)

            # If untracked media/itms_web.log or other transient log files exist, temporarily move them
            # to avoid merge conflicts with older tracked versions
            log_candidates = [
                PROJECT_ROOT / "media" / "itms_web.log",
            ]
            for log_f in log_candidates:
                if log_f.is_file():
                    try:
                        bak = log_f.with_suffix(".log.bak")
                        if bak.is_file():
                            bak.unlink()
                        shutil.move(str(log_f), str(bak))
                    except Exception as log_exc:
                        logger.debug("Could not move %s before git update: %s", log_f, log_exc)

            # templates/503.html and templates/maintenance.html are tracked but re-generated at
            # runtime (maintenance on/off, `itms stop`), which would otherwise leave the tree
            # dirty and make `git pull --rebase` refuse. Discard only those two generated
            # files here; they are re-rendered in _run_post_update_tasks().
            for generated in ("templates/503.html", "templates/maintenance.html"):
                subprocess.run(
                    ["git", "checkout", "--", generated],
                    cwd=PROJECT_ROOT,
                    capture_output=True,
                    timeout=10,
                )

            # Fetch and rebase
            fetch_proc = subprocess.run(
                ["git", "fetch", "origin", release_branch()],
                cwd=PROJECT_ROOT,
                capture_output=True,
                text=True,
                timeout=30,
            )
            if fetch_proc.returncode != 0:
                # Fallback to current branch
                subprocess.run(["git", "fetch"], cwd=PROJECT_ROOT, timeout=30)

            pull_proc = subprocess.run(
                ["git", "pull", "--rebase"],
                cwd=PROJECT_ROOT,
                capture_output=True,
                text=True,
                timeout=45,
            )
            if pull_proc.returncode != 0:
                return {
                    "success": False,
                    "error": f"Git update conflict: {pull_proc.stderr.strip() or pull_proc.stdout.strip()}",
                }

            # Locate active python executable
            local_venv = PROJECT_ROOT / ".venv"
            if sys.platform == "win32":
                venv_py = local_venv / "Scripts" / "python.exe"
            else:
                venv_py = local_venv / "bin" / "python"
            py_bin = str(venv_py) if venv_py.is_file() else sys.executable

            # 1. Run pip install directly in fresh subprocess from newly pulled requirements.txt
            req_file = PROJECT_ROOT / "requirements.txt"
            if req_file.is_file():
                print("  [>] Installing / updating Python dependencies (requirements.txt)...")
                creationflags = 0x08000000 if platform.system().lower() == "windows" else 0
                try:
                    subprocess.run(
                        [py_bin, "-m", "pip", "install", "-r", str(req_file)],
                        cwd=str(PROJECT_ROOT),
                        timeout=180,
                        creationflags=creationflags,
                    )
                except Exception as pip_exc:
                    logger.warning("pip invocation notice: %s", pip_exc)

            # 2. Run post-update migrations & dependency checks
            post_ok, post_msg = UpdateService._run_post_update_tasks()
            if not post_ok:
                return {"success": False, "error": post_msg}

            # Clear update cache
            if CACHE_FILE.is_file():
                CACHE_FILE.unlink()

            return {
                "success": True,
                "message": "System successfully updated from GitHub. Please restart the application.",
                "restart_required": True,
            }
        except Exception as exc:
            return {"success": False, "error": f"Git update error: {exc}"}

    @staticmethod
    def _pinned_sha256() -> str:
        try:
            from governance.services.policy_sync import load_enrollment
            return str((load_enrollment(decrypt=False).get("release") or {}).get("zip_sha256") or "")
        except Exception:
            return ""

    @staticmethod
    def _apply_zip_update(download_url: Optional[str] = None) -> Dict[str, Any]:
        """Downloads release zip from GitHub and unpacks preserving operator data."""
        if not download_url:
            check = UpdateService.check_for_updates(force=True)
            download_url = check.get("download_url")

        if not download_url:
            download_url = f"https://github.com/{GITHUB_REPO}/archive/refs/heads/{release_branch()}.zip"

        if not UpdateService.validate_download_url(download_url):
            return {"success": False, "error": f"Untrusted or insecure download URL: {download_url}"}

        temp_dir = Path(tempfile.mkdtemp(prefix="itms_update_"))
        zip_path = temp_dir / "release.zip"

        try:
            # 1. Download zip archive
            req = urllib.request.Request(
                download_url,
                headers={"User-Agent": f"ITMS-Verification-Copilot/{__version__}"},
            )
            with urllib.request.urlopen(req, timeout=60) as response, open(zip_path, "wb") as f:
                shutil.copyfileobj(response, f)

            # 1b. Release policy from the central server may pin the archive's SHA-256.
            pinned = UpdateService._pinned_sha256()
            if pinned:
                from governance.services.fleet import verify_update_archive
                ok, why = verify_update_archive(zip_path, pinned)
                if not ok:
                    return {"success": False, "error": why}

            # 2. Extract to temp directory with strict ZipSlip validation
            extract_dir = (temp_dir / "extracted").resolve()
            extract_dir.mkdir()
            with zipfile.ZipFile(zip_path, "r") as zf:
                for member in zf.infolist():
                    member_path = Path(member.filename)
                    if member_path.is_absolute() or ".." in member_path.parts:
                        raise ValueError(f"Malicious zip entry detected: {member.filename}")
                    target_dest = (extract_dir / member_path).resolve()
                    if not target_dest.is_relative_to(extract_dir):
                        raise ValueError(f"ZipSlip path traversal detected: {member.filename}")
                    # Skip symlinks (external_attr check)
                    if (member.external_attr >> 16) & 0o120000 == 0o120000:
                        logger.warning("Skipping symlink in zip: %s", member.filename)
                        continue
                    if member.is_dir():
                        target_dest.mkdir(parents=True, exist_ok=True)
                    else:
                        target_dest.parent.mkdir(parents=True, exist_ok=True)
                        with zf.open(member) as src_file, open(target_dest, "wb") as dst_file:
                            shutil.copyfileobj(src_file, dst_file)

            # Locate root folder inside extracted zip (GitHub zips usually have a single root folder)
            extracted_items = list(extract_dir.iterdir())
            source_root = extracted_items[0] if len(extracted_items) == 1 and extracted_items[0].is_dir() else extract_dir

            # 3. Copy files into PROJECT_ROOT, strictly skipping protected paths
            project_root_resolved = PROJECT_ROOT.resolve()
            for item in source_root.rglob("*"):
                if item.is_dir() or item.is_symlink():
                    continue
                rel_path = item.relative_to(source_root)
                first_segment = rel_path.parts[0] if rel_path.parts else ""

                # Never overwrite protected directories or files
                if first_segment in PROTECTED_PATHS or rel_path.name in PROTECTED_PATHS:
                    continue

                dest_file = (PROJECT_ROOT / rel_path).resolve()
                if not dest_file.is_relative_to(project_root_resolved):
                    logger.warning("Skipping file attempting to escape project root: %s", rel_path)
                    continue

                dest_file.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(item, dest_file)

            # Locate active python executable
            local_venv = PROJECT_ROOT / ".venv"
            if sys.platform == "win32":
                venv_py = local_venv / "Scripts" / "python.exe"
            else:
                venv_py = local_venv / "bin" / "python"
            py_bin = str(venv_py) if venv_py.is_file() else sys.executable

            # 4. Run pip install directly in fresh subprocess from newly extracted requirements.txt
            req_file = PROJECT_ROOT / "requirements.txt"
            if req_file.is_file():
                print("  [>] Installing / updating Python dependencies (requirements.txt)...")
                creationflags = 0x08000000 if platform.system().lower() == "windows" else 0
                try:
                    subprocess.run(
                        [py_bin, "-m", "pip", "install", "-r", str(req_file)],
                        cwd=str(PROJECT_ROOT),
                        timeout=180,
                        creationflags=creationflags,
                    )
                except Exception as pip_exc:
                    logger.warning("pip invocation notice: %s", pip_exc)

            # 5. Run migrations & dependencies
            post_ok, post_msg = UpdateService._run_post_update_tasks()
            if not post_ok:
                return {"success": False, "error": post_msg}

            if CACHE_FILE.is_file():
                CACHE_FILE.unlink()

            return {
                "success": True,
                "message": "Release archive installed successfully. Please restart the application.",
                "restart_required": True,
            }
        except Exception as exc:
            return {"success": False, "error": f"Failed applying release archive: {exc}"}
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)

    @staticmethod
    def ensure_dependencies(install_missing: bool = True, upgrade: bool = False) -> Tuple[bool, str]:
        """
        Verifies and installs required Python packages from requirements.txt.
        Guarantees that new and missing dependencies added in system updates
        are automatically installed into the active Python environment.
        """
        try:
            from scripts import bootstrap
            ok = bootstrap.ensure_dependencies(install_missing=install_missing, upgrade=upgrade)
            if ok:
                return True, "Python dependencies verified and up to date."
            return False, "Some Python dependencies could not be installed."
        except Exception as exc:
            logger.error("Error verifying dependencies: %s", exc)
            return False, f"Dependency verification error: {exc}"

    @staticmethod
    def _run_post_update_tasks() -> Tuple[bool, str]:
        """Runs pip install, database migrations, and resource verification after code update."""
        try:
            # 1. Install or update Python dependencies from requirements.txt
            from scripts import bootstrap
            bootstrap.ensure_directories()
            bootstrap.ensure_env_file()
            bootstrap.ensure_dependencies(install_missing=True)

            # 2. Apply database migrations
            os.environ.setdefault("DJANGO_SETTINGS_MODULE", "itms_project.settings")
            import django
            django.setup()
            from django.core.management import call_command
            call_command("migrate", interactive=False)

            # 2b. Publish updated JS/CSS: the site serves STATIC_ROOT, so without this a
            #     pulled frontend fix never reaches browsers.
            try:
                call_command("collectstatic", interactive=False, verbosity=0)
            except Exception as static_exc:
                logger.warning("collectstatic after update failed: %s", static_exc)

            # 2c. Re-render the generated maintenance/503 pages (reset before the pull).
            try:
                from core.services import config_service
                config_service.generate_maintenance_html()
            except Exception as maint_exc:
                logger.debug("Maintenance page regeneration notice: %s", maint_exc)

            # 3. Verify AI model weights and OCR engine
            bootstrap.ensure_model_weights(download_missing=True)
            bootstrap.detect_and_configure_ocr(download_missing=True)

            # 4. If Windows, update / install & restart Windows Service
            if sys.platform == "win32":
                try:
                    service_script = PROJECT_ROOT / "windows_service.py"
                    install_bat = PROJECT_ROOT / "install_service.bat"
                    res = subprocess.run(["sc", "query", "ITMSVerificationService"], capture_output=True, text=True)
                    if "SERVICE_NAME" in res.stdout and service_script.is_file():
                        print("  [>] Updating ITMSVerificationService Windows Service...")
                        subprocess.run([sys.executable, str(service_script), "update", "--startup=auto"], check=False)
                        subprocess.run(["net", "stop", "ITMSVerificationService"], check=False, capture_output=True)
                        subprocess.run(["net", "start", "ITMSVerificationService"], check=False, capture_output=True)
                        print("  [+] ITMSVerificationService updated and restarted.")
                    elif install_bat.is_file():
                        import ctypes
                        ctypes.windll.shell32.ShellExecuteW(None, "runas", "cmd.exe", f'/c "{install_bat}" /nopause', None, 1)
                except Exception as svc_err:
                    logger.debug("Windows service update notice: %s", svc_err)

            return True, "Dependencies, migrations, and model weights verified."
        except Exception as exc:
            logger.error("Post-update task error: %s", exc)
            return False, f"Post-update configuration error: {exc}"


update_service = UpdateService()
