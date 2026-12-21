#!/usr/bin/env bash
#
# 1-Click Shell Installer for CLOSE Copilot (macOS / Linux)
# Usage: curl -fsSL https://raw.githubusercontent.com/KIREX01/itms_verification/release/linux/install.sh | bash
#

set -e

INSTALL_DIR="${INSTALL_DIR:-$HOME/.local/share/itms-verification}"
REPO_URL="https://github.com/KIREX01/itms_verification.git"
# Installs and updates follow the Linux release branch (finished releases only, never main).
RELEASE_BRANCH="release/linux"
ZIP_URL="https://github.com/KIREX01/itms_verification/archive/refs/heads/release/linux.zip"

echo "===================================================================="
echo "   CLOSE COPILOT - 1-CLICK INSTALLER (macOS / Linux)"
echo "===================================================================="
echo ""
echo "[>] Target Installation Directory: $INSTALL_DIR"

mkdir -p "$INSTALL_DIR"

# 1. Fetch Codebase
if [ -d "$INSTALL_DIR/.git" ]; then
    echo "[*] Existing git repository detected. Updating..."
    cd "$INSTALL_DIR"
    git fetch origin "$RELEASE_BRANCH" || true
    git checkout -f -B "$RELEASE_BRANCH" "origin/$RELEASE_BRANCH" || true
elif command -v git >/dev/null 2>&1; then
    echo "[>] Cloning repository via git..."
    git clone --depth 1 --branch "$RELEASE_BRANCH" "$REPO_URL" "$INSTALL_DIR"
else
    echo "[>] Git not found. Downloading release archive..."
    TEMP_ZIP="/tmp/itms_verification_$$.zip"
    TEMP_DIR="/tmp/itms_extract_$$"
    curl -fsSL "$ZIP_URL" -o "$TEMP_ZIP"
    unzip -q "$TEMP_ZIP" -d "$TEMP_DIR"
    EXTRACTED_DIR=$(find "$TEMP_DIR" -mindepth 1 -maxdepth 1 -type d | head -n 1)
    cp -R "$EXTRACTED_DIR"/* "$INSTALL_DIR"/
    rm -rf "$TEMP_ZIP" "$TEMP_DIR"
fi

cd "$INSTALL_DIR"
chmod +x itms scripts/bootstrap.py 2>/dev/null || true

# 1.5 System Dependencies (Tesseract OCR & OpenCV libs)
if command -v apt-get >/dev/null 2>&1; then
    MISSING_PKGS=()
    command -v tesseract >/dev/null 2>&1 || MISSING_PKGS+=(tesseract-ocr)
    (dpkg -s libgl1 >/dev/null 2>&1 || dpkg -s libgl1-mesa-glx >/dev/null 2>&1) || MISSING_PKGS+=(libgl1)
    (dpkg -s libglib2.0-0 >/dev/null 2>&1 || dpkg -s libglib2.0-0t64 >/dev/null 2>&1) || MISSING_PKGS+=(libglib2.0-0)
    if [[ ${#MISSING_PKGS[@]} -gt 0 ]]; then
        echo "[>] Installing required system dependencies (${MISSING_PKGS[*]})..."
        if [[ "$(id -u)" -eq 0 ]]; then
            apt-get update -qq && apt-get install -y -qq "${MISSING_PKGS[@]}" || true
        elif command -v sudo >/dev/null 2>&1; then
            sudo apt-get update -qq && sudo apt-get install -y -qq "${MISSING_PKGS[@]}" || true
        fi
    fi
fi

# 2. Python Environment & Virtualenv
echo "[>] Verifying Python 3 environment..."
PYTHON_BIN=""
for cmd in python3 python; do
    if command -v "$cmd" >/dev/null 2>&1; then
        if "$cmd" -c 'import sys; exit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null; then
            PYTHON_BIN="$cmd"
            break
        fi
    fi
done

if [ -z "$PYTHON_BIN" ]; then
    echo "[x] Python 3.10+ is required. Please install Python 3.11 or 3.12."
    exit 1
fi

if [ ! -f ".venv/bin/python" ]; then
    echo "[>] Creating isolated virtual environment (.venv)..."
    "$PYTHON_BIN" -m venv .venv
fi

# 3. Install Dependencies
echo ""
echo "===================================================================="
echo "   INSTALLING PROJECT PYTHON DEPENDENCIES (requirements.txt)"
echo "===================================================================="
.venv/bin/pip install --upgrade pip --quiet
.venv/bin/pip install -r requirements.txt

# 4. Bootstrap Resources
echo ""
echo "[>] Running system bootstrap (AI plate models & migrations)..."
.venv/bin/python scripts/bootstrap.py

# 4b. Enroll with the central server (required for edge installations)
CLOSE_CENTRAL_URL="${CLOSE_CENTRAL_URL:-https://close.kirex.online}"
ENROLLED=0
LOCK_CHECK_PY="import os, sys, django; os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'itms_project.settings'); django.setup(); from governance.services import install_guard; sys.exit(0 if not install_guard.is_locked() else 2)"
if .venv/bin/python -c "$LOCK_CHECK_PY" >/dev/null 2>&1; then
    ENROLLED=1
fi

if [ "$ENROLLED" -ne 1 ]; then
    if [ -z "${CLOSE_ENROLL_TOKEN:-}" ] && [ -r /dev/tty ]; then
        echo ""
        echo "===================================================================="
        echo "  [!] ENROLLMENT CODE REQUIRED TO ACTIVATE CLOSE COPILOT"
        echo "===================================================================="
        echo "  Ask your administrator for an Install Code from $CLOSE_CENTRAL_URL"
        printf "  Enter Install Code (or press Enter to finish locked): " >/dev/tty
        read -r CLOSE_ENROLL_TOKEN </dev/tty || CLOSE_ENROLL_TOKEN=""
    fi
    if [ -n "${CLOSE_ENROLL_TOKEN:-}" ]; then
        echo ""
        echo "[>] Enrolling this computer with $CLOSE_CENTRAL_URL ..."
        if .venv/bin/python itms_cli.py enroll "$CLOSE_CENTRAL_URL" "$CLOSE_ENROLL_TOKEN"; then
            if .venv/bin/python -c "$LOCK_CHECK_PY" >/dev/null 2>&1; then
                ENROLLED=1
            fi
        else
            echo "[!] Enrollment did not complete. Run later: itms enroll $CLOSE_CENTRAL_URL <code>"
        fi
    fi
fi
if [ "$ENROLLED" -ne 1 ]; then
    echo "[!] This install is LOCKED until enrolled: itms enroll $CLOSE_CENTRAL_URL <code>"
fi

# 5. Global CLI Command Configuration
echo ""
echo "[>] Configuring global system-wide 'itms' command..."
LOCAL_BIN="$HOME/.local/bin"
mkdir -p "$LOCAL_BIN"
ln -sf "$INSTALL_DIR/itms" "$LOCAL_BIN/itms"
chmod +x "$INSTALL_DIR/itms" "$LOCAL_BIN/itms"

if [ -w "/usr/local/bin" ]; then
    ln -sf "$INSTALL_DIR/itms" "/usr/local/bin/itms" 2>/dev/null || true
    echo "    [+] Registered /usr/local/bin/itms"
else
    echo "    [+] Registered $LOCAL_BIN/itms"
fi

export PATH="$LOCAL_BIN:$PATH"
export ITMS_HOME="$INSTALL_DIR"

if [ "$ENROLLED" -eq 1 ]; then
    echo ""
    echo "===================================================================="
    echo "   [✓] CLOSE COPILOT READY FOR USE!"
    echo "===================================================================="
    echo "Location: $INSTALL_DIR"
    echo "Commands: 'itms'       -> Launches Web Operator Console (Default)"
    echo "          'itms --tui' -> Launches Terminal User Interface (TUI)"
    echo "          'itms status'-> Check system health & database"
    echo "Database: SQLite (db.sqlite3)"
    echo "Login:    Sign in with your central company / operator account"
    echo "===================================================================="
    echo ""

    # 6. Launch if running interactively
    if [ -t 0 ] || [ -n "$DISPLAY" ] || [ "$(uname)" = "Darwin" ]; then
        echo "[>] Starting CLOSE Copilot..."
        ./itms
    fi
else
    echo ""
    echo "===================================================================="
    echo "   [!] CLOSE COPILOT INSTALLED BUT LOCKED"
    echo "===================================================================="
    echo "Location: $INSTALL_DIR"
    echo "Status:   Waiting for central enrollment (app launch blocked)"
    echo "Action:   Obtain an Install Code from $CLOSE_CENTRAL_URL and run:"
    echo "            itms enroll $CLOSE_CENTRAL_URL <CODE>"
    echo "===================================================================="
    echo ""
fi
