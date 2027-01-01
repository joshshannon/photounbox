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

## `backfill-metadata`

Non-destructively embed Takeout Favorites (`XMP:Rating=5`), People/face tags, GPS coordinates, and descriptions into existing library files.

```bash
# Preview updates across all accounts
docker exec -it photounbox photounbox backfill-metadata --dry-run

# Backfill from local zips in /staging only
docker exec -it photounbox photounbox backfill-metadata --local-only

# Backfill from a specific Takeout zip or extracted directory (repeatable)
docker exec -it photounbox photounbox backfill-metadata --source /staging/takeout-20260101T000000Z-001.zip

# Limit to a single account
docker exec -it photounbox photounbox backfill-metadata --account alice
```

| Flag | Description |
|---|---|
| `--source <path>` | Path to a Takeout `.zip` archive or extracted Takeout directory (repeatable; skips Drive when set). |
| `--account <name>` | Limit Drive or `/staging` backfill to a single account name. |
| `--local-only` | Skip Google Drive and only backfill from local `.zip` archives in `/staging`. |
| `--dry-run` | Preview how many library files would be updated without modifying files or `sync.db`. |
| `--include-quarantined` | Also backfill quarantined files in `/dupes_review/` (default targets active `/photos/` files). |
| `--keep-staging-zips` | Override `KEEP_STAGING_ZIPS=true` to retain Drive-downloaded archives in `/staging`. |

## `backup-db`

Create an online hot backup of `/data/sync.db` into `BACKUP_DIR`, prune old snapshots according to `BACKUP_RETENTION_COUNT`, and print JSON metadata.

```bash
docker exec -it photounbox photounbox backup-db
```
