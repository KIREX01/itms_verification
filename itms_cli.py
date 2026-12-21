#!/usr/bin/env python3
"""
CLOSE Copilot - Universal Command Line Interface.

Usage:
  itms                Launch Web Operator Console in default browser
  itms --tui, -t      Launch Textual Terminal User Interface (TUI)
  itms --web, -w      Launch Web Operator Console (explicit)
  itms --port <port>  Launch Web Operator Console on custom port (e.g. 8080)
  itms status         Run system diagnostics & database health check
  itms bootstrap      Verify AI plate models, dependencies & run migrations
  itms update         Check for and pull latest software updates
  itms manage <args>  Run Django management commands
  itms --version, -v  Display installed software version
  itms --help, -h     Show this command guide
"""
import os
import shutil
import signal
import subprocess
import sys
from pathlib import Path

# Always execute with working directory set to the project root
PROJECT_ROOT = Path(__file__).resolve().parent
MANAGE_PY = "manage.py"
MSG_ALREADY_STARTED: str = "has already been started"
MSG_SERVICE_STOPPED: str = "[+] ITMSVerificationService stopped."
WINDOWS_SERVICE_PY: str = "windows_service.py"
os.chdir(PROJECT_ROOT)
sys.path.insert(0, str(PROJECT_ROOT))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "itms_project.settings")

# Configure UTF-8 encoding on Windows console if available
if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, OSError, ValueError):
        pass


def get_python_exe(windowless: bool = False) -> str:
    local_venv = PROJECT_ROOT / ".venv"
    if sys.platform == "win32":
        if windowless:
            venv_pyw = local_venv / "Scripts" / "pythonw.exe"
            if venv_pyw.is_file():
                return str(venv_pyw)
        venv_py = local_venv / "Scripts" / "python.exe"
    else:
        venv_py = local_venv / "bin" / "python"
    if venv_py.is_file():
        return str(venv_py)
    return sys.executable


def is_port_in_use(port: int = 8000, host: str = "127.0.0.1") -> bool:
    import socket
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.6)
        return s.connect_ex((host, port)) == 0


def show_help():
    try:
        from core.version import __version__
        ver = f"v{__version__}"
    except Exception:
        ver = "v1.3.4"
    print(f"""
======================================================================
  CLOSE COPILOT {ver} — SYSTEM COMMAND INTERFACE
======================================================================

USAGE:
  itms [command] [options]

LAUNCH & USER INTERFACES:
  itms                     Launch Web Operator Console in browser (default)
  itms --web, -w [options] Launch Web Operator Console in foreground
  itms --tui, -t           Launch Textual Terminal UI (keyboard-driven TUI)
  itms --port <port>       Launch Web Console on custom port (e.g. 8080)
  itms --ssl, -s           Launch Web Console with HTTPS primary (port 443)

SERVICE & LIFECYCLE MANAGEMENT:
  itms start, --bg         Start Web Console / services in background (daemon)
  itms stop                Stop running background service safely
  itms restart             Restart background service gracefully
  itms status              Display system health, active database & diagnostics
  itms maintenance [mode]  Web maintenance page: on (HTTP 503) | off | status
  itms switch [mode]       ITMS upstream connection switch: on | off | status
  itms service [action]    Manage Windows Service / systemd (status|install|start|stop)

DATA CLEANING & REPOSITORY RESET:
  itms clear [target]      Clean temporary data (data | crops | vault | exports)
  itms reset               Reset active batches and unassigned queue records
  itms reset --factory     Factory reset: wipe orders, kits, ledgers (preserves superuser)
  itms prune [days]        Prune vault evidence photos older than N days (default: 30)
  itms audit               Verify SHA-256 cryptographic integrity of vaulted evidence

OPERATIONS & ITMS UPSTREAM SYNC:
  itms fetch orders        Pull & sync vehicle installation orders from ITMS portal
  itms fetch stock         Synchronize safe-room warehouse kits with ITMS stock ledger
  itms fetch bonds         Synchronize bonded facilities (AGM, NAGURU, CFAO, etc.)
  itms reconcile [date]    Run shift reconciliation and export discrepancy CSV reports

SYSTEM MAINTENANCE & RELEASES:
  itms bootstrap           Verify AI models, directory structure, and run migrations
  itms update              Check for and apply latest software update from GitHub
  itms rollback [tag]      Roll back code non-destructively to previous release (e.g. v1.0.9)
  itms uninstall           Completely uninstall app, background service, and global commands
  itms manage <command>    Run any Django management command (e.g. itms manage showmigrations)
  itms version, -v         Display installed software version
  itms help, -h            Show this command reference

EXAMPLES:
  itms                     # Opens Web Console at http://127.0.0.1:8000 (or https://127.0.0.1:443)
  itms --tui               # Launches keyboard-driven terminal dashboard
  itms status              # Verifies SQLite/PostgreSQL, plate models & OCR health
  itms clear data          # Purges temporary evidence and unallocated pairs
  itms fetch orders        # Queries ITMS portal for new installation work orders
  itms rollback v1.0.9     # Reverts code safely while preserving operator database
  itms uninstall           # Removes Windows service or systemd unit and shortcuts
======================================================================
""")


def _require_edge_enrolled() -> None:
    """Refuses to start edge operations until enrolled and unlocked by the central server."""
    import django
    django.setup()
    from governance.services import install_guard, policy_sync
    if install_guard.is_locked():
        state = install_guard.install_state()
        reason = install_guard.lock_message(state)
        enrolled = policy_sync.load_enrollment(decrypt=False) or {}
        central = (
            enrolled.get("central_url")
            or os.environ.get("CLOSE_CENTRAL_URL")
            or "https://close.kirex.online"
        ).rstrip("/")
        print()
        print("====================================================================")
        print("  [!] CLOSE COPILOT IS LOCKED")
        print("====================================================================")
        print(f"  Status:  {state or install_guard.UNENROLLED}")
        print(f"  Reason:  {reason}")
        print(f"  Action:  Activate with an Install Code from {central}:")
        print(f"             itms enroll {central} <CODE>")
        print("====================================================================")
        sys.exit(1)


def launch_web(extra_args=None, port=443):
    """Launches the Django Web Operator Console with automatic browser pop-up."""
    _require_edge_enrolled()
    if extra_args:
        for i, a in enumerate(extra_args):
            if a in ("--port", "-p") and i + 1 < len(extra_args):
                try:
                    port = int(extra_args[i + 1])
                except ValueError:
                    pass

    if is_port_in_use(port):
        url = f"https://127.0.0.1:{port}/"
        print(f"[✓] ITMS Web Console is already running at {url}")
        print("[*] Opening browser...")
        import webbrowser
        webbrowser.open(url)
        return

    try:
        import django
        django.setup()
        from django.core.management import execute_from_command_line

        cmd = [
            MANAGE_PY, "run_web", "--noreload",
            "--port", str(port),
            "--ssl-port", str(port),
        ]
        if extra_args:
            cmd.extend([a for a in extra_args if a not in ("--web", "-w") and not a.startswith("--port")])
        execute_from_command_line(cmd)
    except KeyboardInterrupt:
        print("\n[+] Web server stopped cleanly.")
        sys.exit(0)


def is_service_installed(service_name="ITMSVerificationService"):
    if sys.platform != "win32":
        return False
    import subprocess
    try:
        res = subprocess.run(["sc", "query", service_name], capture_output=True, text=True, creationflags=0x08000000)
        return "SERVICE_NAME" in res.stdout
    except Exception:
        return False


def start_daemon(extra_args=None, port=443):
    """Starts the Web Console as an independent background daemon."""
    _require_edge_enrolled()
    if is_service_installed():
        import subprocess
        print("[*] Starting ITMSVerificationService Windows Service...")
        res = subprocess.run(["net", "start", "ITMSVerificationService"], capture_output=True, text=True)
        if res.returncode == 0 or MSG_ALREADY_STARTED in res.stdout or MSG_ALREADY_STARTED in res.stderr:
            print("[+] ITMSVerificationService is running.")
            return
        elif "Access is denied" in res.stderr or "Access is denied" in res.stdout or "System error 5" in res.stderr or "System error 5" in res.stdout:
            print("[!] Access denied. Elevating privileges to start service...")
            try:
                import ctypes
                ctypes.windll.shell32.ShellExecuteW(None, "runas", "net", "start ITMSVerificationService", None, 1)
                print("[+] UAC prompt launched to start the service.")
                return
            except Exception as e:
                print(f"[!] Failed to elevate: {e}")
        else:
            print(f"[!] Failed to start service:\n{res.stdout}\n{res.stderr}")
            return

    if extra_args:
        for i, a in enumerate(extra_args):
            if a in ("--port", "-p") and i + 1 < len(extra_args):
                try:
                    port = int(extra_args[i + 1])
                except ValueError:
                    pass

    protocol = "https" if port == 443 else "http"
    if is_port_in_use(port):
        url = f"{protocol}://127.0.0.1:{port}/"
        print(f"[✓] ITMS Web Console is already running at {url}")
        print("[*] Opening browser...")
        import webbrowser
        webbrowser.open(url)
        return

    py_exe = get_python_exe(windowless=False)
    log_dir = PROJECT_ROOT / "media"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / "itms_web.log"

    cmd = [py_exe, "-u", str(PROJECT_ROOT / MANAGE_PY), "run_web", "--noreload"]
    if extra_args:
        cmd.extend(extra_args)

    print(f"[*] Starting ITMS Web Console in background on port {port}...")
    import subprocess
    log_fp = open(log_file, "a", encoding="utf-8")

    if sys.platform == "win32":
        CREATE_NEW_PROCESS_GROUP = 0x00000200
        flags = CREATE_NEW_PROCESS_GROUP
        if not py_exe.lower().endswith("pythonw.exe"):
            flags |= 0x08000000  # CREATE_NO_WINDOW
        proc = subprocess.Popen(
            cmd,
            cwd=str(PROJECT_ROOT),
            stdout=log_fp,
            stderr=subprocess.STDOUT,
            creationflags=flags,
        )
    else:
        proc = subprocess.Popen(
            cmd,
            cwd=str(PROJECT_ROOT),
            stdout=log_fp,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )

    pid_file = PROJECT_ROOT / ".itms_web.pid"
    pid_file.write_text(str(proc.pid))

    import time
    time.sleep(2.0)

    # Verify that background process did not immediately terminate/crash
    if proc.poll() is not None:
        log_content = ""
        try:
            log_content = log_file.read_text(encoding="utf-8", errors="replace")[-600:]
        except OSError:
            pass
        print(f"[x] Error: Background Web Console process failed to start (exit code {proc.returncode}).")
        if log_content:
            print(f"Log excerpt:\n{log_content.strip()}")
        if pid_file.is_file():
            pid_file.unlink(missing_ok=True)
        return

    url = f"{protocol}://127.0.0.1:{port}/"
    print(f"[+] ITMS Web Console active in background (PID: {proc.pid}).")
    print(f"[i] URL: {url}")
    print(f"[i] Output logs: {log_file}")
    print("[i] The terminal window can now be closed safely without stopping the server.")
    print("[i] To stop the server at any time, run: itms stop\n")

    if not ("--no-browser" in (extra_args or [])):
        import webbrowser
        webbrowser.open(url)


def stop_server(extra_args=None):
    """Stops any running background Web Console server."""
    if is_service_installed():
        import subprocess
        print("[*] Stopping ITMSVerificationService Windows Service...")
        res = subprocess.run(["net", "stop", "ITMSVerificationService"], capture_output=True, text=True)
        if res.returncode == 0 or "is not started" in res.stdout or "is not started" in res.stderr:
            print(MSG_SERVICE_STOPPED)
        elif "Access is denied" in res.stderr or "Access is denied" in res.stdout or "System error 5" in res.stderr or "System error 5" in res.stdout:
            print("[!] Access denied. Elevating privileges to stop service...")
            try:
                import ctypes
                ctypes.windll.shell32.ShellExecuteW(None, "runas", "net", "stop ITMSVerificationService", None, 1)
                print("[+] UAC prompt launched to stop the service.")
            except Exception as e:
                print(f"[!] Failed to elevate: {e}")
        else:
            print(f"[!] Failed to stop service:\n{res.stdout}\n{res.stderr}")

    pid_file = PROJECT_ROOT / ".itms_web.pid"
    stopped = False

    port = 8000
    if extra_args:
        for idx, a in enumerate(extra_args):
            if a in ("--port", "-p") and idx + 1 < len(extra_args):
                try:
                    port = int(extra_args[idx + 1])
                except ValueError:
                    pass
            elif a.startswith("--port="):
                try:
                    port = int(a.split("=")[1])
                except ValueError:
                    pass

    if pid_file.is_file():
        try:
            pid = int(pid_file.read_text().strip())
            if sys.platform == "win32":
                import subprocess
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True, check=False)
            else:
                try:
                    os.kill(pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
            stopped = True
            print(f"[+] Terminated ITMS Web server process (PID {pid}).")
        except Exception as e:
            print(f"[*] Note: Could not terminate PID from file: {e}")
        finally:
            if pid_file.is_file():
                pid_file.unlink(missing_ok=True)

    # Also terminate any running run_web processes on Windows to prevent orphan processes
    if sys.platform == "win32":
        import subprocess
        try:
            ps_args = [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*run_web*' } | Select-Object -ExpandProperty ProcessId"
            ]
            ps_res = subprocess.run(ps_args, capture_output=True, text=True, check=False)
            for line in ps_res.stdout.splitlines():
                line = line.strip()
                if line.isdigit() and int(line) != os.getpid():
                    subprocess.run(["taskkill", "/F", "/T", "/PID", line], capture_output=True, check=False)
                    stopped = True
        except (subprocess.SubprocessError, OSError):
            pass

    # Verify if target port is still listening
    try:
        clean_port = int(port)
        if not (1 <= clean_port <= 65535):
            clean_port = 8000
    except (ValueError, TypeError):
        clean_port = 8000

    if is_port_in_use(clean_port):
        print(f"[*] Releasing port {clean_port}...")
        if sys.platform == "win32":
            import subprocess
            try:
                res = subprocess.run(["netstat", "-ano"], capture_output=True, text=True, check=False)
                target_suffix = f":{clean_port}"
                for line in res.stdout.splitlines():
                    parts = line.strip().split()
                    if len(parts) >= 5 and "LISTENING" in parts:
                        local_addr = parts[1]
                        if local_addr.endswith(target_suffix):
                            proc_pid = parts[-1]
                            if proc_pid.isdigit() and int(proc_pid) != os.getpid():
                                subprocess.run(["taskkill", "/F", "/T", "/PID", proc_pid], capture_output=True, check=False)
                                stopped = True
            except (subprocess.SubprocessError, OSError):
                pass
        print(f"[+] Port {clean_port} released.")
    elif stopped:
        print("[+] ITMS Web server stopped cleanly.")
    else:
        print("[i] No running ITMS Web server found.")


def run_reset(args=None):
    """Executes clear_data with confirmation guardrails for factory reset."""
    _require_edge_enrolled()
    args = args or []
    is_factory = any(a in ("--factory", "--factory-reset", "factory") for a in args)
    is_forced = any(a in ("-y", "--yes", "--force", "-f") for a in args)

    if is_factory:
        print("\n====================================================================")
        print("  ⚠️  WARNING: ITMS SYSTEM FACTORY RESET")
        print("====================================================================")
        print("This will PERMANENTLY ERASE:")
        print("  - All vehicle installation orders and pairs")
        print("  - All warehouse stock kits, dispatches, deliveries, and ledgers")
        print("  - All vaulted evidence photos, plate crops, and CSV shift reports")
        print("  - All operator sessions and test users (only primary superuser kept)")
        print("====================================================================")
        if not is_forced:
            try:
                confirm = input("Type 'YES' to proceed with complete factory reset: ").strip()
            except (KeyboardInterrupt, EOFError):
                print("\n[!] Operation cancelled.")
                return
            if confirm != "YES":
                print("[!] Reset aborted by operator.")
                return
        print("\n[*] Performing factory reset...")
        import django
        django.setup()
        from django.core.management import call_command
        call_command("clear_data", factory_reset=True)
    else:
        print("[*] Resetting active batches and unassigned queue pairs...")
        import django
        django.setup()
        from django.core.management import call_command
        call_command("clear_data")


def run_prune(args=None):
    """Prunes vaulted photos older than retention policy."""
    days = 30
    if args:
        for a in args:
            if a.isdigit():
                days = int(a)
                break
    print(f"[*] Pruning vaulted photos older than {days} days...")
    import django
    django.setup()
    from django.core.management import call_command
    call_command("prune_vault", days=days)


def run_enroll(args=None):
    """Enrolls this install with the central backoffice: itms enroll <central_url> <code> | --status | --sync-now"""
    import django
    django.setup()
    from django.core.management import call_command
    call_command("itms_enroll", *(args or []))


def run_device(args=None):
    """Device admission: itms device list | approve <CODE> [--user NAME] | block <CODE> [--reason TEXT]"""
    import django
    django.setup()
    from django.core.management import call_command
    call_command("itms_device", *(args or []))


def run_services(args=None):
    """Background services: itms services status | actions | run <ACTION>"""
    import django
    django.setup()
    from django.core.management import call_command
    call_command("itms_services", *(args or []))


def run_pin(args=None):
    """TUI master PIN: itms pin status | set [PIN]"""
    import django
    django.setup()
    from django.core.management import call_command
    call_command("itms_pin", *(args or ["status"]))


def run_fleet(args=None):
    """Central fleet: itms fleet status | token --bond AGM --seats 5 --hours 24 | directive <install> <ACTION>"""
    import django
    django.setup()
    from django.core.management import call_command
    call_command("itms_fleet", *(args or []))


def run_admin_2fa(args=None):
    """Administrator 2-step sign-in: itms admin-2fa status|reset <username>"""
    import django
    django.setup()
    from django.core.management import call_command
    call_command("itms_admin_2fa", *(args or []))


def run_audit(args=None):
    """Verifies SHA-256 cryptographic hashes of all vaulted photos."""
    _require_edge_enrolled()
    print("[*] Running cryptographic SHA-256 vault integrity audit...")
    import django
    django.setup()
    from django.core.management import call_command
    call_command("verify_vault_integrity")


def run_fetch(args=None):
    """Dispatches upstream ITMS queries (orders, stock, bonds)."""
    _require_edge_enrolled()
    args = args or []
    target = args[0].lower() if args else "orders"
    subargs = args[1:]
    import django
    django.setup()
    from django.core.management import call_command

    if target in ("orders", "order"):
        print("[*] Fetching vehicle installation orders from ITMS portal...")
        call_command("fetch_itms_orders", *subargs)
    elif target in ("stock", "kits", "kit"):
        print("[*] Synchronizing warehouse installation kits with ITMS stock...")
        call_command("sync_stock_kits", *subargs)
    elif target in ("bonds", "facilities", "bond"):
        print("[*] Synchronizing bonded facilities and operator accounts...")
        call_command("sync_operator_and_bonds", *subargs)
    else:
        print(f"[!] Unknown fetch target: '{target}'. Available targets: orders, stock, bonds.")


def run_reconcile(args=None):
    """Runs daily shift reconciliation and generates discrepancy reports."""
    _require_edge_enrolled()
    args = args or []
    print("[*] Running shift reconciliation and discrepancy ledger analysis...")
    import django
    django.setup()
    from django.core.management import call_command
    call_command("reconcile_shift", *args)


def run_clear_data(args=None):
    """Executes clear_data management command with argument forwarding."""
    _require_edge_enrolled()
    cleaned_args = []
    if args:
        for a in args:
            if a.lower() == "data":
                continue
            cleaned_args.append(a)

    print("====================================================================")
    print("  CLOSE COPILOT - EVIDENCE & VAULT DATA CLEANUP")
    print("====================================================================")
    try:
        import django
        django.setup()
        from django.core.management import execute_from_command_line
        execute_from_command_line([MANAGE_PY, "clear_data"] + cleaned_args)
    except Exception as exc:
        print(f"[!] Error during clear_data: {exc}")


def launch_tui(extra_args=None):
    """Launches the Textual Terminal User Interface."""
    _require_edge_enrolled()
    try:
        os.environ["DJANGO_ALLOW_ASYNC_UNSAFE"] = "true"
        import django
        django.setup()
        from django.core.management import execute_from_command_line

        cmd = [MANAGE_PY, "run_tui"]
        if extra_args:
            cmd.extend(extra_args)
        execute_from_command_line(cmd)
    except KeyboardInterrupt:
        print("\n[+] TUI closed.")
        sys.exit(0)


def run_status():
    """Runs system diagnostics table."""
    from scripts import bootstrap
    sys.argv = ["bootstrap.py", "--verify-only"]
    bootstrap.main()


def run_bootstrap(extra_args=None):
    """Runs full system bootstrap (models, directories, migrations)."""
    from scripts import bootstrap
    sys.argv = ["bootstrap.py"] + (extra_args or [])
    bootstrap.main()


def run_update(extra_args=None):
    """Triggers system update directly via Django check_updates command or git pull."""
    print("====================================================================")
    print("  CLOSE COPILOT - SYSTEM UPDATE MANAGER")
    print("====================================================================")
    print()
    url = None
    if extra_args:
        for a in extra_args:
            if a.startswith(("http://", "https://")):
                url = a
                break
    try:
        import django
        django.setup()
        from django.core.management import call_command
        if url:
            call_command("check_updates", apply=True, download_url=url)
        else:
            call_command("check_updates", apply=True)
    except Exception as exc:
        print(f"[*] Checking updates via git pull: {exc}")
        if shutil.which("git"):
            import subprocess
            subprocess.run(["git", "pull", "--rebase", "origin", "main"], cwd=PROJECT_ROOT, check=False)
        else:
            print("[*] Git CLI not found in environment; skipped git pull.")

    # Ensure dependencies and bootstrap run in a fresh child process
    py_exe = get_python_exe()
    try:
        req_file = PROJECT_ROOT / "requirements.txt"
        if req_file.is_file():
            import subprocess
            subprocess.run([py_exe, "-m", "pip", "install", "-r", str(req_file)], cwd=PROJECT_ROOT, check=False)
        subprocess.run([py_exe, str(PROJECT_ROOT / "scripts" / "bootstrap.py")], cwd=PROJECT_ROOT, check=False)

        # Ensure Windows Service is kept in sync (installed or updated & restarted)
        if sys.platform == "win32":
            try:
                service_py = PROJECT_ROOT / WINDOWS_SERVICE_PY
                install_bat = PROJECT_ROOT / "install_service.bat"
                res = subprocess.run(["sc", "query", "ITMSVerificationService"], capture_output=True, text=True)
                if "SERVICE_NAME" in res.stdout:
                    print("[*] Updating and restarting ITMSVerificationService Windows Service...")
                    subprocess.run([py_exe, str(service_py), "update", "--startup=auto"], check=False)
                    start_res = subprocess.run(["net", "start", "ITMSVerificationService"], capture_output=True, text=True)
                    if start_res.returncode != 0 and MSG_ALREADY_STARTED not in start_res.stdout:
                        subprocess.run(
                            ["powershell", "-NoProfile", "-Command", "Start-Process cmd -ArgumentList '/c net stop ITMSVerificationService & net start ITMSVerificationService' -Verb RunAs -Wait"],
                            check=False
                        )
                    else:
                        subprocess.run(["net", "stop", "ITMSVerificationService"], check=False, capture_output=True)
                        subprocess.run(["net", "start", "ITMSVerificationService"], check=False, capture_output=True)
                    print("[+] ITMSVerificationService updated and active in background.")
                elif install_bat.is_file():
                    print("[*] Automatically installing ITMSVerificationService for 24/7 background operation...")
                    subprocess.run(
                        ["powershell", "-NoProfile", "-Command", f"Start-Process cmd -ArgumentList '/c `\"{install_bat}`\" /nopause' -Verb RunAs -Wait"],
                        check=False
                    )
                    print("[+] ITMSVerificationService installed and running in background.")
            except Exception as svc_err:
                print(f"[!] Windows service update notice: {svc_err}")
    except Exception as post_exc:
        print(f"[!] Post-update task notice: {post_exc}")


def _report_uninstall():
    """Tell the central server this laptop is being uninstalled (3-second limit; never blocks uninstall)."""
    try:
        import django
        django.setup()
        from core.version import __version__
        from governance.services import policy_sync, telemetry_outbox
        if policy_sync.is_enrolled():
            telemetry_outbox.record_event("UNINSTALL_COMPLETED", from_version=__version__)
            policy_sync.heartbeat_once(timeout=3)
    except Exception:
        pass


def run_uninstall(extra_args=None):
    """Triggers complete application uninstallation."""
    _report_uninstall()
    if sys.platform == "win32":
        # First stop and remove Windows Service if installed
        try:
            res = subprocess.run(["sc", "query", "ITMSVerificationService"], capture_output=True, text=True)
            if "SERVICE_NAME" in res.stdout:
                print("[*] Stopping and removing ITMSVerificationService Windows Service...")
                uninstall_bat = PROJECT_ROOT / "uninstall_service.bat"
                service_py = PROJECT_ROOT / WINDOWS_SERVICE_PY
                if uninstall_bat.is_file():
                    subprocess.run(
                        ["powershell", "-NoProfile", "-Command", f"Start-Process cmd -ArgumentList '/c `\"{uninstall_bat}`\" /nopause' -Verb RunAs -Wait"],
                        check=False
                    )
                elif service_py.is_file():
                    subprocess.run([get_python_exe(), str(service_py), "stop"], check=False, capture_output=True)
                    subprocess.run([get_python_exe(), str(service_py), "remove"], check=False, capture_output=True)
                subprocess.run(["sc", "delete", "ITMSVerificationService"], check=False, capture_output=True)
                print("[+] ITMSVerificationService stopped and removed.")
        except Exception:
            pass

        uninstall_ps1 = PROJECT_ROOT / "uninstall.ps1"
        if not uninstall_ps1.is_file():
            print("[!] uninstall.ps1 not found.")
            return
        cmd = ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(uninstall_ps1)]
        if extra_args:
            cmd.extend(extra_args)
        subprocess.run(cmd, check=False)
    else:
        uninstall_sh = PROJECT_ROOT / "uninstall.sh"
        if not uninstall_sh.is_file():
            print("[!] uninstall.sh not found.")
            return
        cmd = ["bash", str(uninstall_sh)]
        if extra_args:
            cmd.extend(extra_args)
        subprocess.run(cmd, check=False)


def run_service(args):
    """Manages the Windows Service directly from itms CLI."""
    if sys.platform != "win32":
        print("[!] Windows Service is only supported on Windows.")
        return
    action = args[0].lower() if args else "status"
    service_script = PROJECT_ROOT / WINDOWS_SERVICE_PY
    py_exe = get_python_exe()

    if action in ("install", "setup"):
        bat = PROJECT_ROOT / "install_service.bat"
        if bat.is_file():
            print("[*] Launching Windows Service installer with Administrator privileges...")
            subprocess.run(
                ["powershell", "-NoProfile", "-Command", f"Start-Process cmd -ArgumentList '/c `\"{bat}`\" /nopause' -Verb RunAs -Wait"],
                check=False
            )
            time.sleep(1)
            res = subprocess.run(["sc", "query", "ITMSVerificationService"], capture_output=True, text=True)
            if "RUNNING" in res.stdout:
                print("[+] ITMSVerificationService successfully installed and running!")
                print("    Access URL: https://localhost/ (port 443)")
            else:
                print("[+] Service installer completed.")
        else:
            subprocess.run([py_exe, str(service_script), "install"])
            subprocess.run([py_exe, str(service_script), "update", "--startup=auto"])
            subprocess.run([py_exe, str(service_script), "start"])
    elif action in ("remove", "uninstall", "delete"):
        bat = PROJECT_ROOT / "uninstall_service.bat"
        if bat.is_file():
            print("[*] Launching Windows Service uninstaller with Administrator privileges...")
            subprocess.run(
                ["powershell", "-NoProfile", "-Command", f"Start-Process cmd -ArgumentList '/c `\"{bat}`\" /nopause' -Verb RunAs -Wait"],
                check=False
            )
            print("[+] ITMSVerificationService uninstalled.")
        else:
            subprocess.run([py_exe, str(service_script), "stop"])
            subprocess.run([py_exe, str(service_script), "remove"])
    elif action in ("status", "info"):
        res = subprocess.run(["sc", "query", "ITMSVerificationService"], capture_output=True, text=True)
        if "SERVICE_NAME" in res.stdout:
            state = "UNKNOWN"
            for line in res.stdout.splitlines():
                if "STATE" in line:
                    state = line.split(":")[-1].strip()
            print(f"[+] ITMSVerificationService is INSTALLED. Status: {state}")
            print("    Runs 24/7 in background on https://localhost/ (port 443)")
            print("    Away Mode: Active (CPU and network active when screen dims/lid closes)")
        else:
            print("[-] ITMSVerificationService is NOT installed.")
            print("    To install, run: itms service install (or double-click install_service.bat)")
    elif action == "start":
        start_res = subprocess.run(["net", "start", "ITMSVerificationService"], capture_output=True, text=True)
        if start_res.returncode == 0 or MSG_ALREADY_STARTED in start_res.stdout:
            print("[+] ITMSVerificationService is running.")
        else:
            print("[*] Requesting UAC elevation to start ITMSVerificationService...")
            subprocess.run(
                ["powershell", "-NoProfile", "-Command", "Start-Process cmd -ArgumentList '/c net start ITMSVerificationService' -Verb RunAs -Wait"],
                check=False
            )
            time.sleep(1)
            verify = subprocess.run(["sc", "query", "ITMSVerificationService"], capture_output=True, text=True)
            if "RUNNING" in verify.stdout:
                print("[+] ITMSVerificationService started successfully.")
            else:
                print("[!] Check status with: itms service status")
    elif action == "stop":
        stop_res = subprocess.run(["net", "stop", "ITMSVerificationService"], capture_output=True, text=True)
        if stop_res.returncode == 0:
            print(MSG_SERVICE_STOPPED)
        else:
            subprocess.run(
                ["powershell", "-NoProfile", "-Command", "Start-Process cmd -ArgumentList '/c net stop ITMSVerificationService' -Verb RunAs -Wait"],
                check=False
            )
            print(MSG_SERVICE_STOPPED)
    elif action == "restart":
        subprocess.run(
            ["powershell", "-NoProfile", "-Command", "Start-Process cmd -ArgumentList '/c net stop ITMSVerificationService & net start ITMSVerificationService' -Verb RunAs -Wait"],
            check=False
        )
        print("[+] ITMSVerificationService restarted.")
    else:
        print("Usage: itms service [status|install|start|stop|restart|remove]")


def run_manage(args):
    """Passes commands directly through to manage.py."""
    import django
    django.setup()
    from django.core.management import execute_from_command_line
    execute_from_command_line([MANAGE_PY] + args)


def main():
    args = sys.argv[1:]

    # Default action: launch Web Console
    if not args:
        launch_web()
        return

    first = args[0].lower().strip()

    if first in ("--help", "-h", "help", "/?"):
        show_help()
        return

    if first in ("--version", "-v", "version"):
        try:
            from core.version import __version__
            print(f"CLOSE Copilot v{__version__}")
        except (ImportError, AttributeError):
            print("CLOSE Copilot v1.3.4")
        return

    if first in ("start", "--daemon", "--bg", "-bg", "bg", "daemon"):
        start_daemon(args[1:])
        return

    if first in ("stop", "kill", "shutdown"):
        stop_server(args[1:])
        return

    if first in ("restart", "reboot"):
        stop_server(args[1:])
        import time
        time.sleep(1.0)
        start_daemon(args[1:])
        return

    if first in ("clear-data", "cleardata"):
        run_clear_data(args[1:])
        return

    if first in ("clear", "clean"):
        # itms clear data, itms clear --all, itms clear
        run_clear_data(args[1:])
        return

    if first in ("reset", "factory-reset"):
        run_reset(args[1:])
        return

    if first in ("prune", "prune-vault"):
        run_prune(args[1:])
        return

    if first in ("enroll",):
        run_enroll(args[1:])
        return

    if first in ("device", "devices"):
        run_device(args[1:])
        return

    if first in ("admin-2fa", "admin_2fa"):
        run_admin_2fa(args[1:])
        return

    if first in ("services", "service"):
        run_services(args[1:])
        return

    if first == "fleet":
        run_fleet(args[1:])
        return

    if first == "pin":
        run_pin(args[1:])
        return

    if first in ("audit", "verify-vault"):
        run_audit(args[1:])
        return

    if first in ("fetch", "sync-itms"):
        run_fetch(args[1:])
        return

    if first in ("reconcile", "reconcile-shift"):
        run_reconcile(args[1:])
        return

    if first in ("--tui", "-t", "tui"):
        launch_tui(args[1:])
        return

    if first in ("--web", "-w", "web"):
        launch_web(args[1:])
        return

    if first in ("--ssl", "-s", "ssl"):
        launch_web(["--ssl"] + args[1:])
        return

    if first in ("status", "diagnostics", "health", "check"):
        run_status()
        return

    if first in ("bootstrap", "setup", "init"):
        run_bootstrap(args[1:])
        return

    if first in ("update", "upgrade"):
        run_update(args[1:])
        return

    if first in ("rollback", "revert"):
        import django
        django.setup()
        from django.core.management import call_command
        target = args[1] if len(args) > 1 else "v1.0.9"
        call_command("itms_ctl", "rollback", target)
        return

    if first in ("maintenance", "maint"):
        import django
        django.setup()
        from django.core.management import call_command
        sub = args[1] if len(args) > 1 else "status"
        call_command("itms_ctl", "maintenance", sub)
        return

    if first in ("switch", "upstream"):
        import django
        django.setup()
        from django.core.management import call_command
        sub = args[1] if len(args) > 1 else "status"
        call_command("itms_ctl", "switch", sub)
        return

    if first in ("uninstall", "remove"):
        run_uninstall(args[1:])
        return

    if first in ("manage", "django"):
        run_manage(args[1:])
        return

    if first in ("service", "svc"):
        run_service(args[1:])
        return

    # If argument starts with --port or -p, pass directly to web launcher
    if first in ("--port", "-p") or first.startswith("-"):
        launch_web(args)
        return

    # Fallback: forward to Django manage.py
    run_manage(args)


if __name__ == "__main__":
    main()
