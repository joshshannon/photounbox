#!/bin/sh
set -eu

# Preserve backwards compatibility when passing photounbox subcommands or flags
# directly (e.g. `docker run photounbox run --local-only` or `--help`).
if [ "$#" -eq 0 ]; then
    set -- photounbox daemon
else
    case "$1" in
        daemon|run|reconcile-edits|backup-db|-*)
            set -- photounbox "$@"
            ;;
    esac
fi

# If already launched as a non-root user (e.g. `docker run --user 1000:1000`
# or Kubernetes runAsNonRoot), skip privilege drop and execute directly.
if [ "$(id -u)" -ne 0 ]; then
    exec "$@"
fi

# Default to Wolfi's built-in nonroot UID/GID (65532) when PUID/PGID are unset.
# Explicitly setting PUID=0 allows opting into root on hosts that require it.
TARGET_UID="${PUID:-65532}"
TARGET_GID="${PGID:-${TARGET_UID}}"

case "$TARGET_UID" in
    ''|*[!0-9]*)
        echo "Invalid PUID: $TARGET_UID (must be a non-negative integer)" >&2
        exit 1
        ;;
esac
case "$TARGET_GID" in
    ''|*[!0-9]*)
        echo "Invalid PGID: $TARGET_GID (must be a non-negative integer)" >&2
        exit 1
        ;;
esac

if [ "$TARGET_UID" -eq 0 ]; then
    exec "$@"
fi

# Ensure top-level mount points exist and are writable by TARGET_UID:TARGET_GID.
# Avoid recursive chown on media/staging/backup mounts so startup remains instant
# on large libraries and network shares.
DATA_DIR_PATH="${DATA_DIR:-/data}"
STAGING_DIR_PATH="${STAGING_DIR:-/staging}"
PHOTOS_DIR_PATH="${PHOTOS_DIR:-/photos}"
DUPES_DIR_PATH="${DUPES_REVIEW_DIR:-/dupes_review}"
BACKUP_DIR_PATH="${BACKUP_DIR:-/backups}"

for dir in "$DATA_DIR_PATH" "$STAGING_DIR_PATH" "$PHOTOS_DIR_PATH" "$DUPES_DIR_PATH" "$BACKUP_DIR_PATH"; do
    mkdir -p "$dir" 2>/dev/null || true
    chown "$TARGET_UID:$TARGET_GID" "$dir" 2>/dev/null || true
done

# Migrate root-owned app state inside /data (sync.db, logs, thumb cache) when
# upgrading from older containers that ran as root.
chown -R "$TARGET_UID:$TARGET_GID" "$DATA_DIR_PATH" 2>/dev/null || true

export HOME=/tmp
exec setpriv \
    --reuid="$TARGET_UID" \
    --regid="$TARGET_GID" \
    --clear-groups \
    --no-new-privs \
    "$@"
