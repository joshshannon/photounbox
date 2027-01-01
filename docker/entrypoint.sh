#!/bin/sh
set -eu

# Preserve backwards compatibility when passing photounbox subcommands or flags
# directly (e.g. `docker run photounbox run --local-only` or `--help`).
if [ "$#" -eq 0 ]; then
    set -- photounbox daemon
else
    case "$1" in
        daemon|run|reconcile-edits|scan-dupes|backup-db|restore-db|rotate-key|-*)
            set -- photounbox "$@"
            ;;
    esac
fi

exec "$@"
