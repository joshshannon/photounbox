# Configuration & Volumes Reference

All PhotoUnbox settings are configured via environment variables and can be inspected (with secrets masked) in the Web UI under **System Config**.

Secret variables (`TOKEN_ENCRYPTION_KEY`, `GOOGLE_CLIENT_SECRET`, `AUTH_SESSION_SECRET`, `NTFY_TOKEN`, `WEBHOOK_URL`, and `WEBHOOK_TOKEN`) also accept a `*_FILE` variant (for example, `TOKEN_ENCRYPTION_KEY_FILE=/run/secrets/token_encryption_key`) to read the secret from a mounted file instead of a plain environment variable. Setting both `<NAME>` and `<NAME>_FILE` raises a startup configuration error.

## Google OAuth, Encryption & Access Control

| Variable | Default | Description |
|---|---|---|
| `TOKEN_ENCRYPTION_KEY` | *(required)* | Base64-encoded 32-byte (256-bit) AES-256-GCM key (44 chars) used to encrypt Google OAuth refresh tokens at rest in `/data/sync.db` and backups. Generate with `openssl rand -base64 32`. |
| `GOOGLE_CLIENT_ID` | *(empty)* | Google Cloud OAuth 2.0 Web Application Client ID. |
| `GOOGLE_CLIENT_SECRET` | *(empty)* | Google Cloud OAuth 2.0 Web Application Client Secret. |
| `BASE_URL` | `http://localhost:8080` | Public HTTPS URL of PhotoUnbox (builds `<BASE_URL>/oauth/callback` and Ntfy click links). |
| `GOOGLE_DRIVE_SCOPE` | *(auto)* | Optional OAuth scope override. Automatically defaults to `https://www.googleapis.com/auth/drive.readonly` when `DELETE_FROM_DRIVE=false`, or `https://www.googleapis.com/auth/drive` when `DELETE_FROM_DRIVE=true`. Startup fails if `DELETE_FROM_DRIVE=true` is explicitly paired with `drive.readonly`. |
| `AUTH_ALLOWED_EMAILS` | *(empty)* | Comma-separated Google emails allowed to sign in to the Web UI via Google OIDC (reuses `GOOGLE_CLIENT_ID`/`GOOGLE_CLIENT_SECRET` and `/oauth/callback`). Empty disables built-in login. |
| `AUTH_SESSION_TTL_HOURS` | `168` | Signed `HttpOnly` OIDC session cookie lifetime in hours (default 7 days). |
| `AUTH_SESSION_SECRET` | *(auto-generated)* | Optional HMAC secret for signing session cookies. When unset, a random key is generated and persisted at `/data/.session_secret`. |

## Schedule, Sync Behavior & Performance

| Variable | Default | Description |
|---|---|---|
| `SCHEDULE_CRON` | `0 3 * * *` | 5-field cron schedule (in container `TZ`) for automated sync runs. |
| `BACKUP_CRON` | `0 2 * * *` | 5-field cron schedule for nightly online SQLite backups to `BACKUP_DIR` (`off` disables). |
| `BACKUP_RETENTION_COUNT` | `7` | Number of most recent SQLite backup files retained in `BACKUP_DIR` (`0` keeps all). |
| `RUN_ON_STARTUP` | `false` | Run an immediate sync pass when starting in `daemon` mode. |
| `DRY_RUN` | `false` | Simulate scheduled runs without modifying `/photos`, `/dupes_review`, SQLite, or Drive. *(Note: `.env.example` and `docker-compose.yml` default to `true` for safe first boot.)* |
| `DELETE_FROM_DRIVE` | `false` | Delete processed Takeout zips from Google Drive **only** after a zero-error batch when `DRY_RUN=false`. |
| `KEEP_STAGING_ZIPS` | `false` | Keep downloaded/local Takeout `.zip` / `.tgz` archives in `/staging` after completed sync runs. Already-staged archives with matching byte sizes are reused automatically while completed batches in `sync.db` are skipped. |
| `DRIVE_SETTLE_SECONDS` | `300` | Wait until remote Drive zips are at least N seconds old before downloading. |
| `DOWNLOAD_WORKERS` | `3` | Concurrent Google Drive archive part downloads per batch using HTTP streaming with automatic `Range` resume (`1` disables parallel downloads). |
| `EXTRACT_WORKERS` | `2` | Concurrent zip extraction workers pipelined behind downloads (`2` is ideal for SSDs; set `1` on spinning HDDs to avoid seek thrashing). |
| `DISK_SPACE_MULTIPLIER` | `2.5` | Minimum free staging space factor relative to compressed archive size (must be `>= 1.0`). |

## Deduplication, Edits, Metadata & Naming

| Variable | Default | Description |
|---|---|---|
| `ENABLE_PHASH_DEDUPE` | `true` | Enable Stage 2 perceptual hashing for still images (JPEG, PNG, HEIC, WebP, etc.). |
| `PHASH_THRESHOLD` | `4` | Maximum 64-bit pHash Hamming distance (`0`–`64`) to consider two images perceptual duplicates. |
| `PHASH_WINDOW_HOURS` | `24` | Only compare pHash candidates within `±N` hours of capture time. |
| `EDIT_POLICY` | `prefer_skip` | How to handle same-account Google Photos edits (`-edited`, `-EDIT`, `~2`/`~3`) and Pixel Portraits vs. originals: `prefer_skip`, `prefer_quarantine`, or `keep_both`. |
| `SKIP_TRASHED` | `true` | Skip Google Photos items in Takeout `Trash/`/`Bin/` folders or marked `"trashed": true` in JSON sidecars. |
| `PURGE_TRASHED_FROM_LIBRARY` | `false` | When `true` (with `SKIP_TRASHED=true`), also remove previously imported files from `/photos` or `/dupes_review` if the same account later exports them as trashed. |
| `RENAME_PATTERN` | `{YYYY}-{MM}-{DD}_{HH}-{mm}-{ss}_{original_stem}` | Output filename pattern for `/photos/YYYY/MM/`. Placeholders: `{YYYY}`, `{MM}`, `{DD}`, `{HH}`, `{mm}`, `{ss}`, `{original_stem}`, `{account}`. |
| `WRITE_FAVORITES_METADATA` | `true` | Embed Google Photos `favorited: true` items as standard `XMP:Rating=5`. |
| `WRITE_PEOPLE_METADATA` | `true` | Embed Google Photos `people` names into `XMP-iptcExt:PersonInImage`, `XMP-dc:Subject`, and `IPTC:Keywords` (still images), merged non-destructively. |

## Notifications

| Variable | Default | Description |
|---|---|---|
| `NTFY_URL` | *(empty)* | Optional combined Ntfy server URL and topic (e.g. `http://ntfy/photounbox`) for sync, OAuth re-auth, renewal, disk/Drive quota, backup failure, and restart alerts. Embedded credentials (`user:pass@`) and query strings are rejected. |
| `NTFY_TOKEN` | *(empty)* | Optional Ntfy Bearer access token (`tk_...`) sent via `Authorization: Bearer` for authenticated Ntfy servers (masked in **System Config** and never exposed via API; supports `NTFY_TOKEN_FILE`). |
| `WEBHOOK_URL` | *(empty)* | Optional generic HTTP(S) webhook URL receiving structured JSON alert payloads (Discord, Slack, Gotify, Apprise, Home Assistant, etc.; masked in **System Config**; supports `WEBHOOK_URL_FILE`). |
| `WEBHOOK_TOKEN` | *(empty)* | Optional Bearer token sent via `Authorization: Bearer` on `WEBHOOK_URL` requests (masked in **System Config**; supports `WEBHOOK_TOKEN_FILE`). |
| `STALE_EXPORT_ALERT_DAYS` | `40` | Flag enabled accounts with a **Takeout Stale** badge in the UI and send a per-account renewal reminder after N days without a processed Takeout export (`0` disables). |

## Runtime, Paths & Logging

| Variable | Default | Description |
|---|---|---|
| `WEB_HOST` | `0.0.0.0` | Built-in Web UI bind address. |
| `WEB_PORT` | `8080` | Built-in Web UI port. |
| `TZ` | `UTC` | Timezone for EXIF local timestamps and cron scheduling (e.g. `America/New_York`). |
| `LOG_LEVEL` | `INFO` | Logging verbosity: `DEBUG`, `INFO`, `WARNING`, or `ERROR`. |
| `RUN_LOG_RETENTION_DAYS` | `90` | Days to retain per-run log files in `/data/logs/run-<id>.log` (`0` keeps forever). |
| `DATA_DIR` | `/data` | Override internal path for SQLite state (`sync.db`) and run logs. |
| `STAGING_DIR` | `/staging` | Override internal path for downloaded/local archives and extraction. |
| `PHOTOS_DIR` | `/photos` | Override internal path for the organized `YYYY/MM/` media library. |
| `DUPES_REVIEW_DIR` | `/dupes_review` | Override internal path for quarantined perceptual duplicates. |
| `BACKUP_DIR` | `/backups` | Override internal path for nightly SQLite backups. |

## Volumes

| Container Path | Purpose |
|---|---|
| `/data` | Persistent shared SQLite database (`sync.db`) storing encrypted OAuth accounts, dedupe hashes, run history, and per-run logs. |
| `/staging` | Temporary per-account download & extraction workspace (also accepts manually dropped `.zip`, `.tgz`, and `.tar.gz` archives). |
| `/photos` | Clean, viewer-agnostic `YYYY/MM/` output library. |
| `/dupes_review` | Quarantine folder for lower-resolution perceptual duplicate losers. |
| `/backups` | Automated nightly and on-demand hot SQLite database backups (`photounbox-sync-*.db`). |
