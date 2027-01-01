# Backups, Self-Healing & Notifications

PhotoUnbox protects your sync state automatically with online SQLite snapshots and optional Ntfy push alerts.

## Automated SQLite Backups

`/data/sync.db` stores your encrypted OAuth accounts, imported/purged `SHA-256` and `pHash` records, duplicate keep decisions, and sync history. Because `/photos` can always be rebuilt from Takeout archives, keeping `/data/sync.db` backed up makes the entire stack self-healing.

- **Nightly hot backups:** Runs on `BACKUP_CRON` (default `0 2 * * *` in container `TZ`, set `off` to disable) using SQLite's native online backup API—safe to run live while WAL mode is active.
- **Retention pruning:** Keeps the newest `BACKUP_RETENTION_COUNT` snapshots (default `7`; set `0` to keep all) in `/backups` as `photounbox-sync-*.db`.
- **On-demand backups & downloads:** Trigger or download snapshots directly from **Config & Backups** in the Web UI, or run:

```bash
docker exec -it photounbox photounbox backup-db
```

![PhotoUnbox System Config and Backups](/screenshots/config-backups-dark.png)

### Restoring from a Backup

1. Stop the PhotoUnbox container.
2. Copy the desired snapshot from `/backups/photounbox-sync-<timestamp>.db` over `/data/sync.db` (and remove any stale `/data/sync.db-wal` / `/data/sync.db-shm` files).
3. Ensure the same `TOKEN_ENCRYPTION_KEY` is configured in your environment (or reconnect accounts after boot if rotating keys).
4. Start the container.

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
