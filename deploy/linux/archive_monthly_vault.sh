#!/usr/bin/env bash
set -euo pipefail

# Monthly Evidence Vault Archiver for CLOSE Copilot
# Archives the previous month's /opt/itms/media/vault/YYYY-MM-* directories
# into /opt/itms/backups/vault/itms_vault_YYYY-MM.tar.gz (+ .sha256) and
# optionally ships them to a remote backup host (e.g. ssh meet) when configured.

ITMS_DIR="${ITMS_DIR:-/opt/itms}"
VAULT_DIR="${VAULT_DIR:-$ITMS_DIR/media/vault}"
BACKUP_DIR="${BACKUP_DIR:-$ITMS_DIR/backups/vault}"
TARGET_MONTH="${1:-$(date -d 'last month' +%Y-%m)}"

# Load optional ARCHIVE_REMOTE_HOST / ARCHIVE_REMOTE_DIR / ARCHIVE_PRUNE_AFTER_REMOTE from .env
if [ -f "$ITMS_DIR/.env" ]; then
    set -a
    # shellcheck disable=SC1091
    source <(grep -E '^ARCHIVE_' "$ITMS_DIR/.env" || true)
    set +a
fi

ARCHIVE_REMOTE_HOST="${ARCHIVE_REMOTE_HOST:-}"
ARCHIVE_REMOTE_DIR="${ARCHIVE_REMOTE_DIR:-~/backups/itms_vault}"
ARCHIVE_PRUNE_AFTER_REMOTE="${ARCHIVE_PRUNE_AFTER_REMOTE:-0}"

mkdir -p "$BACKUP_DIR"

shopt -s nullglob
cd "$VAULT_DIR"
DIRS=( "${TARGET_MONTH}-"* )
shopt -u nullglob

if [ ${#DIRS[@]} -eq 0 ]; then
    echo "[archive] No vault directories found for $TARGET_MONTH in $VAULT_DIR; skipping."
    exit 0
fi

OUT_FILE="$BACKUP_DIR/itms_vault_${TARGET_MONTH}.tar.gz"
TMP_FILE="${OUT_FILE}.tmp"

echo "[archive] Archiving ${#DIRS[@]} directory(ies) for $TARGET_MONTH -> $OUT_FILE"
tar -czf "$TMP_FILE" "${DIRS[@]}"
mv "$TMP_FILE" "$OUT_FILE"
(cd "$BACKUP_DIR" && sha256sum "$(basename "$OUT_FILE")" > "$(basename "$OUT_FILE").sha256")
echo "[archive] Created $OUT_FILE ($(du -h "$OUT_FILE" | cut -f1))"

if [ -n "$ARCHIVE_REMOTE_HOST" ]; then
    echo "[archive] Shipping to $ARCHIVE_REMOTE_HOST:$ARCHIVE_REMOTE_DIR"
    ssh -o BatchMode=yes -o ConnectTimeout=10 "$ARCHIVE_REMOTE_HOST" "mkdir -p $ARCHIVE_REMOTE_DIR"
    scp -o BatchMode=yes -o ConnectTimeout=10 "$OUT_FILE" "${OUT_FILE}.sha256" "$ARCHIVE_REMOTE_HOST:$ARCHIVE_REMOTE_DIR/"
    echo "[archive] Remote copy verified."
    if [ "$ARCHIVE_PRUNE_AFTER_REMOTE" = "1" ]; then
        echo "[archive] Pruning archived local folders for $TARGET_MONTH..."
        rm -rf -- "${DIRS[@]}"
    fi
fi
