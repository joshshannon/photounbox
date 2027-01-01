# CLI Commands

Every PhotoUnbox workflow can be invoked inside the running container via `docker exec -it photounbox photounbox <subcommand>`.

## `run`

Execute a single sync pass and exit (returns exit code `0` on zero errors, `1` otherwise).

```bash
# Dry-run across all connected accounts
docker exec -it photounbox photounbox run --dry-run

# Sync a single connected account
docker exec -it photounbox photounbox run --account alice --dry-run

# Process only manually staged archives in /staging (skip Google Drive)
docker exec -it photounbox photounbox run --local-only

# Keep downloaded/local .zip/.tgz files in /staging after completion
docker exec -it photounbox photounbox run --keep-staging-zips

# Re-process a specific batch even if already marked completed in sync.db
docker exec -it photounbox photounbox run --force-resync --batch takeout-20261229T030000Z
```

| Flag | Description |
|---|---|
| `--account <name>` | Process only a single connected account name (or local staging subfolder). |
| `--dry-run` | Override `DRY_RUN=true` for this run. |
| `--local-only` | Skip Google Drive API polling and only process local `.zip`, `.tgz`, or `.tar.gz` archives in `/staging`. |
| `--keep-staging-zips` | Override `KEEP_STAGING_ZIPS=true` for this run. |
| `--force-resync` | Re-process Takeout batches even if already marked completed in `/data/sync.db`. |
| `--batch <id>` | Limit sync to a single Takeout batch ID (e.g. `takeout-20261229T030000Z`). |

## `daemon`

Run the built-in Web UI + background `SCHEDULE_CRON` and `BACKUP_CRON` schedulers. This is the default container `CMD`. Accepts the same common flags as `run`.

## `scan-dupes`

Retroactively scan existing active `/photos/` for perceptual duplicates and multi-shot burst groups.

```bash
# Preview burst groups without moving files or updating sync.db
docker exec -it photounbox photounbox scan-dupes --dry-run --threshold 8 --window-minutes 5

# Quarantine lower-resolution burst duplicates into /dupes_review/
docker exec -it photounbox photounbox scan-dupes --threshold 8 --window-minutes 5
```

| Flag | Description |
|---|---|
| `--dry-run` | Preview duplicate groups and distance distribution without moving files or updating `sync.db`. |
| `--threshold <0–64>` | Maximum 64-bit pHash Hamming distance (defaults to `PHASH_THRESHOLD`; try `8`–`10` for bursts). |
| `--window-minutes <N>` | Capture-time comparison window in minutes (mutually exclusive with `--window-hours`). |
| `--window-hours <N>` | Capture-time comparison window in hours (defaults to `PHASH_WINDOW_HOURS`). |
| `--account <name>` | Limit duplicate scan to photos from a single account. |
| `--recompute-missing` | Compute pHash from disk for active still images missing a stored `phash` in `sync.db`. |
| `--include-previously-kept` | Re-evaluate photos previously marked "keep together" during Dupes Review. |

## `reconcile-edits`

Retroactively reconcile Google Photos edits (`-edited`, `-EDIT`, `~2`/`~3`) and Pixel Portraits in your existing library using the configured `EDIT_POLICY`.

```bash
docker exec -it photounbox photounbox reconcile-edits --dry-run
docker exec -it photounbox photounbox reconcile-edits
```

## `backup-db`

Create an integrity-verified online hot backup of `/data/sync.db` into `BACKUP_DIR`, prune old snapshots according to `BACKUP_RETENTION_COUNT`, and print JSON metadata.

```bash
docker exec -it photounbox photounbox backup-db
```

## `restore-db`

Verify a SQLite backup snapshot (`PRAGMA integrity_check` + PhotoUnbox schema check), save a pre-restore safety copy of the existing database, remove stale `-wal`/`-shm` sidecars, and atomically restore it over `/data/sync.db`. Always stop the running container first.

```bash
# Preview restoring the newest backup in /backups
docker compose run --rm photounbox restore-db --latest --dry-run

# Restore the newest backup in /backups
docker compose run --rm photounbox restore-db --latest

# Restore a specific backup by filename (inside BACKUP_DIR) or full path
docker compose run --rm photounbox restore-db photounbox-sync-20260701-020000.db
```

| Flag | Description |
|---|---|
| `backup` | Optional positional path to a `.db` snapshot or bare filename inside `BACKUP_DIR`. |
| `--latest` | Automatically select the newest `photounbox-sync-*.db` snapshot in `BACKUP_DIR`. |
| `--dry-run` | Verify integrity and schema and print the planned restore JSON without modifying `/data/sync.db`. |
| `--no-safety-backup` | Skip saving a `pre-restore-sync-*.db` safety copy of the existing `/data/sync.db` before replacing it. |

## `rotate-key`

Atomically re-encrypt all stored Google OAuth refresh tokens in `/data/sync.db` from the current `TOKEN_ENCRYPTION_KEY` to a new key without requiring users to re-authorize via OAuth. Always stop the running container first, then update `TOKEN_ENCRYPTION_KEY` (or `TOKEN_ENCRYPTION_KEY_FILE`) before starting it again.

```bash
# Preview decryption and validate the new key (reads current key from container env)
docker compose run --rm -e NEW_TOKEN_ENCRYPTION_KEY="<new-base64-key>" photounbox rotate-key --dry-run

# Perform atomic rotation (saves a pre-rotate-sync-*.db backup in /backups first)
docker compose run --rm -e NEW_TOKEN_ENCRYPTION_KEY="<new-base64-key>" photounbox rotate-key

# Or load keys from secret files (avoids shell history / process listings)
docker compose run --rm photounbox rotate-key --old-key-file /run/secrets/old_key --new-key-file /run/secrets/new_key
```

| Flag | Description |
|---|---|
| `--old-key <key>` | Current base64 `TOKEN_ENCRYPTION_KEY` (defaults to container `TOKEN_ENCRYPTION_KEY` / `TOKEN_ENCRYPTION_KEY_FILE`). |
| `--old-key-file <path>` | Read the current encryption key from a file. |
| `--new-key <key>` | New base64 `TOKEN_ENCRYPTION_KEY` (alternative to `NEW_TOKEN_ENCRYPTION_KEY` / `NEW_TOKEN_ENCRYPTION_KEY_FILE`). |
| `--new-key-file <path>` | Read the new encryption key from a file. |
| `--dry-run` | Verify decryption of every stored account with the old key and validate the new key without modifying `/data/sync.db`. |
| `--no-backup` | Skip saving a `pre-rotate-sync-*.db` safety backup before re-encrypting. |
