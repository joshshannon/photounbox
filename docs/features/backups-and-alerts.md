# Backups, Self-Healing & Notifications

PhotoUnbox protects your sync state automatically with online SQLite snapshots and optional Ntfy push alerts.

## Automated SQLite Backups

`/data/sync.db` stores your encrypted OAuth accounts, imported/purged `SHA-256` and `pHash` records, duplicate keep decisions, and sync history. Because `/photos` can always be rebuilt from Takeout archives, keeping `/data/sync.db` backed up makes the entire stack self-healing.

- **Nightly hot backups:** Runs on `BACKUP_CRON` (default `0 2 * * *` in container `TZ`, set `off` to disable) using SQLite's native online backup API—safe to run live while WAL mode is active.
- **Automatic integrity verification:** Every snapshot is verified with `PRAGMA integrity_check` before it is moved into `/backups`. If verification fails, the temporary file is discarded and PhotoUnbox fires a backup-failure notification immediately.
- **Retention pruning:** Keeps the newest `BACKUP_RETENTION_COUNT` snapshots (default `7`; set `0` to keep all) in `/backups` as `photounbox-sync-*.db`.
- **On-demand backups, downloads & deletion:** Trigger, download, or delete stored snapshots directly from **Config & Backups** in the Web UI (deleting a snapshot permanently removes its `.db` file from `/backups`), or run:

```bash
docker exec -it photounbox photounbox backup-db
```

![PhotoUnbox System Config and Backups](/screenshots/config-backups-dark.png)

## Restoring from Automated Backups

PhotoUnbox includes a built-in `restore-db` CLI helper that verifies a backup snapshot's integrity and schema, saves a pre-restore safety copy of your current `/data/sync.db`, cleans up stale `-wal`/`-shm` sidecars, and atomically swaps the restored database into place with `0600` permissions.

::: warning Stop the running container first
Always stop the running PhotoUnbox daemon before restoring `/data/sync.db` so no active process holds SQLite or WAL handles open during the swap.
:::

### Recommended: Automated Restore with `photounbox restore-db`

1. **Stop the running PhotoUnbox container:**
   ```bash
   docker compose stop photounbox
   ```
2. **Preview and verify the backup before modifying anything (`--dry-run`):**
   ```bash
   # Verify the newest automated backup in /backups
   docker compose run --rm photounbox restore-db --latest --dry-run

   # Or verify a specific snapshot by filename (in /backups) or full path
   docker compose run --rm photounbox restore-db photounbox-sync-20260701-020000.db --dry-run
   ```
3. **Run the restore:**
   ```bash
   # Restore the newest automated backup (saves a pre-restore-sync-*.db safety copy in /backups first)
   docker compose run --rm photounbox restore-db --latest

   # Or restore a specific snapshot
   docker compose run --rm photounbox restore-db photounbox-sync-20260701-020000.db
   ```
4. **Confirm `TOKEN_ENCRYPTION_KEY` matches** the key that was active when the backup was created (if the key changed, accounts still load and show **Needs Re-auth** so you can click **Reconnect**).
5. **Start PhotoUnbox again:**
   ```bash
   docker compose up -d photounbox
   ```

### Manual File Restore (Host Filesystem)

If you prefer restoring directly on the host without `docker compose run`:

1. Stop PhotoUnbox (`docker compose stop photounbox`).
2. Delete any existing `/data/sync.db-wal` and `/data/sync.db-shm` sidecar files on the host.
3. Copy the chosen snapshot from `/backups/photounbox-sync-<timestamp>.db` over `/data/sync.db` and ensure ownership matches your container `UID:GID` (default `1000:1000`) with mode `0600`.
4. Start PhotoUnbox (`docker compose up -d photounbox`).

### Full Disaster Recovery (Lost `/photos` and `/data`)

Because `/data/sync.db` records every imported, quarantined, superseded, and permanently purged hash:

1. Restore your latest `sync.db` backup using the steps above.
2. Start PhotoUnbox and trigger a sync against a fresh Google Takeout export (via Drive or `/staging`).
3. PhotoUnbox automatically **self-heals** missing active `/photos` and quarantined `/dupes_review` files back to their original paths while keeping all previously purged, superseded, and trashed items skipped.

## Ntfy Push Notifications

Set `NTFY_URL` to a combined Ntfy server URL and topic (for example, `http://ntfy/photounbox` or `https://ntfy.sh/my-private-topic`) to receive push notifications with direct links back to your PhotoUnbox Web UI (`BASE_URL`).

For authenticated self-hosted Ntfy servers or protected `ntfy.sh` topics, also set `NTFY_TOKEN` to an Ntfy access token (`tk_...`). PhotoUnbox sends it as an `Authorization: Bearer <token>` header and masks it in **System Config** and API responses:

```dotenv
NTFY_URL=https://ntfy.example.com/photounbox
NTFY_TOKEN=tk_your_access_token
```

::: warning Keep credentials out of `NTFY_URL`
PhotoUnbox rejects `NTFY_URL` values containing embedded credentials (`user:pass@host`) or query strings (`?auth=...`) so secrets are never exposed in **System Config** or container logs. Always configure Ntfy authentication via `NTFY_TOKEN`.
:::

PhotoUnbox sends alerts for:
- **Sync completion & errors:** Manual and CLI runs always notify; scheduled cron runs notify whenever at least one Takeout batch is processed or an error occurs (quiet no-op cron runs are suppressed to avoid noise).
- **OAuth re-auth needed:** Alerts immediately if a Google account's refresh token is revoked or unreadable.
- **Stale Takeout renewal reminders:** Alerts per account when no new Takeout export has been processed within `STALE_EXPORT_ALERT_DAYS` (default `40` days; set `0` to disable), helping you renew expiring 1-year Takeout schedules before gaps appear.
- **Backup failures & container restarts.**

![PhotoUnbox Sync Runs History](/screenshots/sync-runs-dark.png)
