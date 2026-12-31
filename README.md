<p align="center">
  <img src="docs/logo.png" alt="PhotoUnbox Logo" width="96" height="96" />
</p>

# PhotoUnbox

> **Unbox, merge & deduplicate Google Photos Takeout archives.**

A self-hosted, multi-account, viewer-agnostic Docker container that automatically fetches **Google Photos** Google Takeout `.zip` exports directly from multiple Google Drive accounts via the native Google Drive API, merges Google's `.json` sidecar metadata back into standard embedded EXIF/XMP/QuickTime tags via `exiftool`, deduplicates across all accounts (exact SHA-256 + perceptual image hashing), and outputs a single clean chronological `YYYY/MM/` media library.

- **Pure Python + `exiftool` only** — zero coupling to Immich, `immich-go`, Plex, or any photo manager's API or database, and **no `rclone`, `ffmpeg`, or manual config files**.
- **Built-in Material Design 3 Web UI (Vue 3 + Vite + Vuetify 4, port `8080`)** — Light / Dark / System mode, Dashboard with live active sync progress & **Storage / Disk Space telemetry** (per-account footprint, reclaimed space, mounted volume headroom), **Photo Library** browser (timeline scrubber, video & Live Photo playback, **Lightbox Info/EXIF drawer** showing camera/exposure, GPS, captions, Favorites & People tags, and multi-select permanent purge), 1-click Google OAuth 2.0 account connect/reconnect with **on-demand Google Drive quota, `/Takeout` folder size, & pending batch inspection**, **Sync Runs History** (with per-run logs & run deletion), dedicated **Container Logs**, side-by-side **Dupes Review** (with full-screen decision lightbox, keyboard shortcuts, swipe, and clickable Google Maps GPS links), and read-only **System Config** with Database Backups and Ntfy testing.
- **Automated nightly SQLite backups & self-healing library restore** — hot SQLite snapshots in `/backups` remember all accounts and duplicate/purge decisions without backing up raw photo files; restoring `sync.db` and re-syncing Takeouts automatically restores missing library files while keeping purged/superseded items skipped.
- **Ntfy push notifications & renewal reminders** — single `NTFY_URL` env var sends alerts for manual runs, non-skipped scheduled runs (start & finish), Google OAuth re-auth failures, per-account stale Takeout renewal reminders (`STALE_EXPORT_ALERT_DAYS`, default 40 days), scheduled backup errors, and interrupted container restarts.
- **Single-container deployment** — multi-stage Docker build compiles the Vue SPA in `node:26-slim` and serves only static assets from the final hardened Chainguard `wolfi-base` (Python 3.15, non-root `1000:1000`) runtime.
- **No album clutter, no leftover `.json` sidecars** — `/photos` is a plain, self-contained `YYYY/MM/` tree readable by any photo viewer or file browser.
- **Multi-account & idempotent** — safely merges exports from multiple Google accounts (e.g., you + spouse) and handles Google's annual full re-exports without duplicating files.

---

## Screenshots

| Dashboard (Dark Mode) | Dashboard (Light Mode) |
|---|---|
| ![PhotoUnbox Dashboard Dark Mode](docs/screenshots/dashboard-dark.png) | ![PhotoUnbox Dashboard Light Mode](docs/screenshots/dashboard-light.png) |

| Photo Library Browser (Timeline Scrubber & Lightbox) | Google Accounts (OAuth 2.0 Management) |
|---|---|
| ![PhotoUnbox Photo Library](docs/screenshots/photo-library-dark.png) | ![PhotoUnbox Google Accounts](docs/screenshots/accounts-dark.png) |

| Dupes Review (Side-by-Side Quarantine Viewer) | Full-Screen Lightbox (Instant Decisions & Shortcuts) |
|---|---|
| ![PhotoUnbox Dupes Review](docs/screenshots/dupes-review-dark.png) | ![PhotoUnbox Dupes Lightbox](docs/screenshots/dupes-lightbox-dark.png) |

| Sync Runs History (Per-Run Logs & Cleanup) | System Config & Database Backups |
|---|---|
| ![PhotoUnbox Sync Runs History](docs/screenshots/sync-runs-dark.png) | ![PhotoUnbox System Config and Backups](docs/screenshots/config-backups-dark.png) |

---

## Why This Architecture?

1. **Google Photos API changes (March 31, 2025):** Google removed full-library read scopes (`photoslibrary.readonly`, `photoslibrary`, `photoslibrary.sharing`) from the Google Photos Library API. The replacement Picker API requires manual interactive selection, making headless API syncing unviable.
2. **Captures shared photos & cloud edits:** Unlike phone-only sync, Google Takeout exports shared photos saved from others and edits/creations made inside Google Photos (`-edited` variants).
3. **Native OAuth 2.0 refresh tokens stored in SQLite:** Google API keys cannot access private Drive files, and Service Accounts don't own personal Drive libraries. Each Google account authorizes once through the PhotoUnbox Web UI (backed by your Google Cloud OAuth 2.0 Web client in **Production** mode), storing refresh tokens persistently in `/data/sync.db`.

---

## Architecture & Pipeline

1. **Multi-Account Native Drive Fetch (Google Drive API v3 + OAuth 2.0)**
   - Polls each enabled account stored in `/data/sync.db` independently with failure isolation (an expired/revoked token on one account flags it `Needs Re-auth` in the Web UI and never blocks other accounts).
   - Groups multi-part exports by `(account, export_timestamp_prefix)` and waits until all contiguous parts (`001..N`) are present, settled, and fully downloaded into `/staging/<account>/<batch_id>/` before extracting.
   - Supports a **local-inbox fallback** for manually dropped `.zip` files in `/staging/`.
2. **Extract & Metadata Merge (Python + `exiftool`)**
   - Checks available disk space on `/staging` (~2.5× archive size) before extracting.
   - Ignores album organization and prioritizes canonical `Photos from YYYY` folders so Takeout's album duplicates are skipped cleanly.
   - Matches Google Takeout's quirky sidecar names: `.json`, `.supplemental-metadata.json`, ~46-character filename truncation, duplicate counter flips (`IMG_1234(1).jpg` ↔ `IMG_1234.jpg.supplemental-metadata(1).json` / `.json(1)`), and `-edited` variants falling back to the unedited file's JSON (including cross-extension `.HEIC` → `.jpg`).
   - Writes timezone-aware timestamps:
     - **Images:** Converts UTC Takeout timestamps to `TZ` for `EXIF:DateTimeOriginal` + `OffsetTimeOriginal` + `XMP:DateTimeOriginal`.
     - **Videos (MP4/MOV):** Writes `QuickTime:CreateDate` in **UTC** (per QuickTime spec) and `Keys:CreationDate` in local `TZ` with explicit offset so photo viewers don't shift video times by several hours.
   - Writes GPS from `geoData` (falling back to `geoDataExif`; ignoring `0.0, 0.0`), non-empty `description`, **Favorites** (`favorited: true` → `XMP:Rating=5`), and **People / face tags** (`people` → `XMP-iptcExt:PersonInImage`, `XMP-dc:Subject`, and `IPTC:Keywords` on still images, merged non-destructively without clobbering existing keywords). Never overwrites valid existing embedded EXIF/GPS/ratings with empty values.
   - Updates filesystem `mtime` to match capture time. Non-fatal ExifTool quirks (e.g., JPEG bytes misnamed `.heic`/`.png`, read-only `.mpg` files, or truncated videos) fall back to filesystem `mtime` and are tracked as `metadata_warnings` without failing the batch or retaining archives.
3. **Two-Stage Cross-Account Deduplication (`/data/sync.db` + `imagehash`)**
   - **Stage 1 (Exact `raw_sha256`):** Hashed *before* `exiftool` modifies the file so identical shared photos across accounts or yearly full re-exports are skipped even if each account's JSON differs.
   - **Stage 2 (Google Photos Edit Lineage + Perceptual `pHash`, still images incl. HEIC/HEIF):**
     - **Same-account Edit & Pixel Portrait Lineage (`EDIT_POLICY`, default `prefer_skip`):** Automatically recognizes Google Photos cloud edits (`-edited`, `-EDIT`), Android/Pixel "Save copy" revisions (`~2`, `~3`, …), and Pixel Portrait pairs (`.PORTRAIT` / `.PORTRAIT-01.COVER` over `.PORTRAIT.ORIGINAL` / `.PORTRAIT-02.ORIGINAL`, plus legacy `00100*PORTRAIT_...` over `00000IMG_...`), while leaving camera RAW negatives (`.dng`, etc.) untouched. Higher-rank edits win over originals within the same account even when cropped or smaller in file size, rescuing missing GPS/captions first. With `prefer_skip`, superseded originals are skipped/replaced and recorded in SQLite so future full exports skip them; with `prefer_quarantine`, originals move to `/dupes_review/` tagged as `Google Photos Edit`; with `keep_both`, both are preserved.
     - **Perceptual `pHash`:** Scoped to active photos within `±PHASH_WINDOW_HOURS` (default `24h`) and pHash distance `<= PHASH_THRESHOLD` (default `4`).
     - **Winner selection:** Same-account edit rank (when `EDIT_POLICY != keep_both`) → higher resolution (`width × height`) → larger `file_size` → incumbent.
     - **Metadata rescue:** If the losing copy has GPS or description that the winner lacks, those tags are merged into the winner via `exiftool` before superseding or quarantining the loser.
     - **Quarantine, never blind-delete (pHash):** Losing perceptual duplicates are moved to `/dupes_review/` and shown side-by-side with the winning photo in the **Dupes Review** page.
     - **Retroactive edit cleanup:** Run `photounbox reconcile-edits [--dry-run]` via CLI to reconcile legacy edit/original pairs already in `/photos` and `/dupes_review`.
4. **Chronological Output (`/photos/YYYY/MM/`), Backups & Notifications**
   - Formats filenames with `RENAME_PATTERN` (default `{YYYY}-{MM}-{DD}_{HH}-{mm}-{ss}_{original_stem}`).
   - Keeps Live Photo / Motion Photo pairs (`.HEIC`/`.JPG` + `.MOV`) in the same `YYYY/MM/` folder with matching renamed stems.
   - Falls back to `/photos/UnknownDate/` if neither JSON nor embedded EXIF has a date.
   - **Nightly SQLite Hot Backups & Self-Healing Restore:** Automated online SQLite snapshots to `/backups` (`BACKUP_CRON`, default `0 2 * * *`, keeping the last `BACKUP_RETENTION_COUNT=7`), plus on-demand backup & download on `/config`. If `/photos` is ever lost, restoring `sync.db` and syncing Takeout archives automatically restores missing `active` and `quarantined` files while keeping `purged`, `superseded`, and `trashed` decisions skipped.
   - **Ntfy Push Notifications:** Set `NTFY_URL` (e.g., `http://ntfy/photounbox`) to receive alerts on manual/CLI sync completion, non-skipped scheduled runs (start & finish with `Review Dupes` links), Google OAuth `needs_reauth`, scheduled backup failures, and interrupted runs recovered after container restarts.

---

## Step-by-Step Setup

### Step 1: Create a Google Cloud OAuth 2.0 Web Client (Production Mode)

> **Important:** You **must** publish your Google Cloud OAuth consent screen to **Production** mode.
> In Google Cloud's default **Testing** mode, OAuth 2.0 refresh tokens **expire automatically every 7 days**, which breaks unattended syncs. For personal use (you and your spouse), switching to **Production** mode does **not** require formal Google verification — you simply click *Advanced → Go to PhotoUnbox (unsafe)* once per account during initial sign-in.

1. Go to the [Google Cloud Console](https://console.cloud.google.com/) and create a project (e.g., `PhotoUnbox`).
2. Navigate to **APIs & Services → Library**, search for **Google Drive API**, and click **Enable**.
3. Navigate to **APIs & Services → OAuth consent screen** (or **Google Auth Platform → Audience / Branding**):
   - Choose **External** user type.
   - Enter an App Name (`PhotoUnbox`) and your email.
   - Under **Publishing status**, click **Publish App** (**Testing** → **In production**). Ignore prompts to submit for verification.
4. Navigate to **APIs & Services → Credentials → Create Credentials → OAuth client ID**:
   - Application type: **Web application**
   - Name: `PhotoUnbox`
   - **Authorized redirect URIs:** Add your Web UI callback URL, e.g.:
     ```text
     https://photounbox.example.com/oauth/callback
     ```
   - Copy the generated **Client ID** and **Client Secret**.

*(One Google Cloud OAuth Client ID serves all Google accounts — you and your spouse both connect through it.)*

---

### Step 2: Deploy the Container (Docker Compose / Komodo / Traefik)

Create the 5 host directories (no `/config` directory needed):

```bash
mkdir -p data staging photos dupes_review backups
```

Configure `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, and `BASE_URL` in your `.env` (or Komodo Environment tab) and start the container:

```bash
cp .env.example .env
# Edit .env with GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET, BASE_URL, TZ
docker compose up -d
```

> **Non-root container (`1000:1000`):** The image runs as UID/GID `1000:1000` by default. Ensure the mounted host directories are writable by that UID/GID, or set Docker's standard `user: "<uid>:<gid>"` override in `docker-compose.yml` if your host/NAS uses a different user (e.g. `99:100` on Unraid, `1026:100` on Synology, `568:568` on TrueNAS).

> **Built-in Google OIDC Login (optional):** Set `AUTH_ALLOWED_EMAILS=alice@example.com,bob@example.com` to protect the Web UI and `/api/*` endpoints with native **Sign in with Google** authentication (displaying your Google profile photo, name, and Sign Out menu in the top bar). It reuses your existing `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, and `<BASE_URL>/oauth/callback` redirect URI — no extra Google Cloud Console setup or external forward-auth middleware needed. Leave `AUTH_ALLOWED_EMAILS` unset if you prefer open access on a private LAN or external proxy auth.

#### Container Image Tags

Multi-arch (`linux/amd64`, `linux/arm64`) images are published to `ghcr.io/joshshannon/photounbox`:

| Tag | Tracks | Notes |
|---|---|---|
| `:latest` | Latest stable `vX.Y.Z` release | Recommended for most deployments; automatically rebuilt weekly with fresh Chainguard Wolfi security updates. |
| `:0.3` / `:0.3.0` | Specific minor or patch release | Pin to a minor (`:0.3`) or exact (`:0.3.0`) release (`:1` is also published once `>=1.0.0`). The latest stable release tags also receive weekly Wolfi base-image rebuilds. |
| `:edge` | `main` branch | Unreleased development builds (`:sha-<commit>` also available), automatically rebuilt weekly with fresh Wolfi packages. |

---

### Step 3: Connect Each Google Account in the Web UI

1. Open `BASE_URL` (e.g., `https://photounbox.example.com`) in your browser.
2. Under **Google Accounts**, enter an account label (e.g., `alice`), keep the Drive folder as `Takeout` (or customize it), and click **Connect Google**.
3. Sign in with Google (click **Advanced → Go to PhotoUnbox (unsafe)** on the personal-app screen) and approve Drive access.
4. Repeat for your spouse's account (they can open the same page on their own device and click **Connect Google**).

Refresh tokens are saved directly in `/data/sync.db` and automatically refreshed on every run. If a token is ever revoked, the account shows a **Needs Re-auth** chip with a 1-click reconnect button.

---

### Step 4: Configure Scheduled Incremental Google Takeout on Each Account

Log in to [Google Takeout](https://takeout.google.com/) separately for **each** Google account:

1. Click **Deselect all**, then check **only Google Photos**.
2. Click **Next step**.
3. Configure delivery:
   - **Destination:** **Add to Drive** (Google automatically saves zips into the `Takeout/` folder on Drive).
   - **Frequency:** **Export every 2 months for 1 year** (or monthly if offered) and choose **incremental / new and updated data** where available.
   - **File type & size:** `.zip` (e.g., `10 GB` or `50 GB` split size — multi-part zips are handled automatically).
4. Click **Create export**.

> **Annual Renewal Note:** Google Takeout schedules expire after **1 year**. PhotoUnbox automatically tracks each connected account's last processed Takeout export, flags overdue accounts with a **Takeout Stale** badge in the UI, and sends a per-account Ntfy renewal reminder after `STALE_EXPORT_ALERT_DAYS` (default `40` days) with no new export. When you restart the schedule next year, Google begins with a **full export** again — `/data/sync.db`'s exact + perceptual deduplication makes full re-exports completely safe and idempotent.

---

### Step 5: Dry-Run, Go Live & Review `/dupes_review/`

1. Click **Run Dry-Run** in the PhotoUnbox UI (and monitor live progress on the Dashboard, **Sync Runs**, or **Logs**) to verify everything safely without modifying `/photos`, `/dupes_review`, or Drive.
2. When satisfied, set `DRY_RUN=false` in your container environment (or click **Run Sync Now** for a one-off live run).
3. After verifying imported files in `/photos` (or browsing them in **Photo Library**), optionally set `DELETE_FROM_DRIVE=true` so processed Takeout zips are deleted from Google Drive after zero-error batches.
4. Open **Dupes Review** in the UI to compare quarantined duplicates side-by-side against the winning photo in `/photos`, click **GPS** chips to open embedded coordinates in Google Maps, or open the full-screen zoom viewer for fast review with instant decisions (`P` Purge Quarantined, `K` Keep Both, `S` Swap Winner & purge old copy, `Shift+P` Purge Both, `←`/`→`/`Space` compare, `↑`/`↓` prev/next pair). Purged `raw_sha256` hashes remain in `/data/sync.db` so future full exports continue skipping them.

---

## Local-Inbox Fallback Mode & CLI

Drop Takeout `.zip` archives directly into `/staging/` (imported as `local`) or `/staging/<account_name>/` and trigger **Local-Only Dry-Run** in the UI, or run via CLI:

```bash
docker exec -it photounbox photounbox run --dry-run
docker exec -it photounbox photounbox run --account alice --dry-run
docker exec -it photounbox photounbox run --local-only
docker exec -it photounbox photounbox run --keep-staging-zips
docker exec -it photounbox photounbox backup-db
docker exec -it photounbox photounbox reconcile-edits --dry-run
docker exec -it photounbox photounbox reconcile-edits
# Backfill Favorites (XMP:Rating=5), People/face tags, GPS, and descriptions into an existing /photos library
docker exec -it photounbox photounbox backfill-metadata --dry-run
docker exec -it photounbox photounbox backfill-metadata --local-only
docker exec -it photounbox photounbox backfill-metadata --source /staging/takeout-20260101T000000Z-001.zip
docker exec -it photounbox photounbox backfill-metadata --account alice
```

---

## Local Development & Playwright Testing

Develop and visually test both backend and frontend locally with Docker (zero host Node or Python required):

```bash
# Start local dev backend (:8000) + Vite HMR frontend (:5173) with seeded demo data
docker compose -f docker-compose.dev.yml up -d --build backend frontend

# Run Playwright E2E suite & capture Light/Dark screenshots in frontend/screenshots/
docker compose -f docker-compose.dev.yml --profile test run --rm playwright

# Reset demo seed data
docker compose -f docker-compose.dev.yml exec backend python /app/scripts/seed_dev_data.py --reset

# Run Python pytest suite inside the dedicated test stage
docker build --target test -t photounbox:test .
docker run --rm -v "$(pwd)/tests:/app/tests:ro" photounbox:test
```

---

## Configuration Reference

### Environment Variables

| Variable | Default | Description |
|---|---|---|
| `GOOGLE_CLIENT_ID` | *(empty)* | Google Cloud OAuth 2.0 Web Application Client ID. |
| `GOOGLE_CLIENT_SECRET` | *(empty)* | Google Cloud OAuth 2.0 Web Application Client Secret. |
| `BASE_URL` | `http://localhost:8080` | Public HTTPS URL of PhotoUnbox (builds `<BASE_URL>/oauth/callback`). |
| `GOOGLE_DRIVE_SCOPE` | `https://www.googleapis.com/auth/drive` | OAuth scope (`drive` for optional Drive cleanup, or `drive.readonly`). |
| `AUTH_ALLOWED_EMAILS` | *(empty)* | Comma-separated Google emails allowed to sign in to the Web UI via Google OIDC (reuses `GOOGLE_CLIENT_ID`/`GOOGLE_CLIENT_SECRET` and `/oauth/callback`). Empty disables built-in login. |
| `AUTH_SESSION_TTL_HOURS` | `168` | Signed `HttpOnly` OIDC session cookie lifetime in hours (default 7 days). |
| `AUTH_SESSION_SECRET` | *(auto-generated)* | Optional HMAC secret for signing session cookies. When unset, a random key is auto-generated and persisted at `/data/.session_secret`. |
| `WEB_HOST` / `WEB_PORT` | `0.0.0.0` / `8080` | Built-in Web UI bind address and port. |
| `SCHEDULE_CRON` | `0 3 * * *` | 5-field cron schedule (in container `TZ`). |
| `BACKUP_CRON` | `0 2 * * *` | 5-field cron schedule for nightly online SQLite backups to `BACKUP_DIR` (`off` disables). |
| `BACKUP_RETENTION_COUNT` | `7` | Number of most recent SQLite backup files to retain in `BACKUP_DIR` (`0` keeps all). |
| `NTFY_URL` | *(empty)* | Optional combined Ntfy server URL and topic (e.g., `http://ntfy/photounbox`) for sync, OAuth re-auth, renewal, backup failure, and restart alerts. |
| `STALE_EXPORT_ALERT_DAYS` | `40` | Flag enabled accounts with a **Takeout Stale** badge in the UI and send a per-account Ntfy renewal reminder on each sync after N days without a processed Takeout export (`0` disables). |
| `RUN_ON_STARTUP` | `false` | Run an immediate sync pass when starting in `daemon` mode. |
| `DRY_RUN` | `false` | Simulate scheduled runs without modifying `/photos`, `/dupes_review`, SQLite, or Drive. |
| `DELETE_FROM_DRIVE` | `false` | Delete processed Takeout zips from Drive **only** after a zero-error batch when `DRY_RUN=false`. |
| `KEEP_STAGING_ZIPS` | `false` | Keep downloaded/local Takeout `.zip` archives in `/staging` after completed sync and backfill runs. Already-staged zips with matching byte sizes are reused automatically on subsequent runs (avoiding re-downloads), while already-completed batches in `sync.db` are skipped to prevent repeat extraction. |
| `SKIP_TRASHED` | `true` | Skip Google Photos items in Takeout `Trash/`/`Bin/` folders or marked `"trashed": true` in JSON sidecars. |
| `PURGE_TRASHED_FROM_LIBRARY` | `false` | When `true` (with `SKIP_TRASHED=true`), also remove previously imported files from `/photos` or `/dupes_review` if the same account later exports them as trashed. |
| `ENABLE_PHASH_DEDUPE` | `true` | Enable Stage 2 perceptual hashing for still images (JPEG/PNG/HEIC/WebP/etc.). |
| `PHASH_THRESHOLD` | `4` | Maximum pHash distance (out of 64 bits) to consider two images perceptual duplicates. |
| `PHASH_WINDOW_HOURS` | `24` | Only compare pHash candidates within `±N` hours of capture time. |
| `EDIT_POLICY` | `prefer_skip` | How to handle same-account Google Photos edits (`-edited`, `-EDIT`, `~2`/`~3`) and Pixel Portraits vs. originals: `prefer_skip` (keep edit, skip/remove original cleanly), `prefer_quarantine` (keep edit, move original to `/dupes_review/`), or `keep_both` (keep both in `/photos/`). |
| `RENAME_PATTERN` | `{YYYY}-{MM}-{DD}_{HH}-{mm}-{ss}_{original_stem}` | Output filename pattern (also accepts `YYYY-MM-DD_HH-MM-SS_<original_stem>`). |
| `WRITE_FAVORITES_METADATA` | `true` | Embed Google Photos `favorited: true` items as standard `XMP:Rating=5` (recognized by Immich, Apple Photos, DigiKam, PhotoPrism, Lightroom). |
| `WRITE_PEOPLE_METADATA` | `true` | Embed Google Photos `people` names into `XMP-iptcExt:PersonInImage`, `XMP-dc:Subject`, and `IPTC:Keywords` (still images), merged non-destructively with existing tags. |
| `DRIVE_SETTLE_SECONDS` | `300` | Wait until remote Drive zips are at least N seconds old before downloading. |
| `DOWNLOAD_WORKERS` | `3` | Concurrent Google Drive archive part downloads per batch using HTTP streaming with automatic `Range` resume (`1` disables parallel downloads). |
| `EXTRACT_WORKERS` | `2` | Concurrent zip extraction workers pipelined behind downloads (`2` is ideal for SSDs; set `1` on spinning HDDs to avoid seek thrashing). |
| `DISK_SPACE_MULTIPLIER` | `2.5` | Minimum free staging space factor relative to compressed archive size. |
| `TZ` | `UTC` | Timezone for EXIF local timestamps and cron scheduling. |
| `LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING`, or `ERROR`. |
| `RUN_LOG_RETENTION_DAYS` | `90` | Days to retain per-run log files in `/data/logs/run-<id>.log` (set `0` to keep forever). |
| `DATA_DIR` / `STAGING_DIR` / `PHOTOS_DIR` / `DUPES_REVIEW_DIR` / `BACKUP_DIR` | `/data`, `/staging`, `/photos`, `/dupes_review`, `/backups` | Optional overrides for internal container paths. |

### Volumes

| Container Path | Purpose |
|---|---|
| `/data` | Persistent shared SQLite database (`sync.db`) storing OAuth accounts, dedupe hashes, run history, and per-run logs. |
| `/staging` | Temporary per-account download & extraction workspace (also serves as local zip inbox). |
| `/photos` | Clean, viewer-agnostic `YYYY/MM/` output library. |
| `/dupes_review` | Quarantine folder for lower-resolution perceptual duplicate losers. |
| `/backups` | Automated nightly and on-demand hot SQLite database backups (`photounbox-sync-*.db`). |

---

## License

PhotoUnbox is licensed under the [MIT License](LICENSE).
