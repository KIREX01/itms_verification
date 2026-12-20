#!/usr/bin/env bash
set -euo pipefail

# Incremental Evidence Photo Backup Sync for CLOSE Copilot
# Syncs /opt/itms/media/vault and /opt/itms/media/crops incrementally to the backup host (e.g. ssh meet)
# without deleting previously backed-up files on the remote target.

ITMS_DIR="${ITMS_DIR:-/opt/itms}"
VAULT_DIR="${VAULT_DIR:-$ITMS_DIR/media/vault}"
CROPS_DIR="${CROPS_DIR:-$ITMS_DIR/media/crops}"
LOCK_FILE="${LOCK_FILE:-/tmp/itms-photo-backup.lock}"

if [ -f "$ITMS_DIR/.env" ]; then
    set -a
    # shellcheck disable=SC1091
    source <(grep -E '^ARCHIVE_' "$ITMS_DIR/.env" || true)
    set +a
fi

ARCHIVE_REMOTE_HOST="${ARCHIVE_REMOTE_HOST:-meet}"
ARCHIVE_PHOTO_REMOTE_DIR="${ARCHIVE_PHOTO_REMOTE_DIR:-backups/itms_media}"
# Guard against local root HOME=/root tilde expansion if an env file contains ~/...
case "$ARCHIVE_PHOTO_REMOTE_DIR" in
    /root/*) ARCHIVE_PHOTO_REMOTE_DIR="${ARCHIVE_PHOTO_REMOTE_DIR#/root/}" ;;
esac

if [ -z "$ARCHIVE_REMOTE_HOST" ]; then
    echo "[photo-backup] ARCHIVE_REMOTE_HOST is empty; skipping."
    exit 0
fi

exec 9>"$LOCK_FILE"
if ! flock -n 9; then
    echo "[photo-backup] Another backup sync is already running; skipping."
    exit 0
fi

SSH_OPTS="-o BatchMode=yes -o ConnectTimeout=15"

echo "[photo-backup] Ensuring target directories on $ARCHIVE_REMOTE_HOST:$ARCHIVE_PHOTO_REMOTE_DIR"
ssh $SSH_OPTS "$ARCHIVE_REMOTE_HOST" "mkdir -p $ARCHIVE_PHOTO_REMOTE_DIR/vault $ARCHIVE_PHOTO_REMOTE_DIR/crops"

if [ -d "$VAULT_DIR" ]; then
    echo "[photo-backup] Syncing vault -> $ARCHIVE_REMOTE_HOST:$ARCHIVE_PHOTO_REMOTE_DIR/vault/"
    rsync -az --partial --no-owner --no-group --info=stats2 \
        -e "ssh $SSH_OPTS" \
        "$VAULT_DIR/" "$ARCHIVE_REMOTE_HOST:$ARCHIVE_PHOTO_REMOTE_DIR/vault/"
fi

if [ -d "$CROPS_DIR" ]; then
    echo "[photo-backup] Syncing crops -> $ARCHIVE_REMOTE_HOST:$ARCHIVE_PHOTO_REMOTE_DIR/crops/"
    rsync -az --partial --no-owner --no-group --info=stats2 \
        -e "ssh $SSH_OPTS" \
        "$CROPS_DIR/" "$ARCHIVE_REMOTE_HOST:$ARCHIVE_PHOTO_REMOTE_DIR/crops/"
fi

echo "[photo-backup] Sync complete."
