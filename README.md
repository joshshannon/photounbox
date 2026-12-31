<p align="center">
  <img src="docs/logo.png" alt="PhotoUnbox Logo" width="96" height="96" />
</p>

# PhotoUnbox

> **Unbox, merge & deduplicate Google Photos Takeout archives.**

A self-hosted, multi-account, viewer-agnostic Docker container that automatically fetches **Google Photos** Google Takeout `.zip` exports directly from multiple Google Drive accounts via the native Google Drive API, merges Google's `.json` sidecar metadata back into standard embedded EXIF/XMP/QuickTime tags via `exiftool`, deduplicates across all accounts (exact SHA-256 + perceptual image hashing), and outputs a single clean chronological `YYYY/MM/` media library.

- **Viewer-agnostic & lightweight** — Pure Python + `exiftool`, with no coupling to Immich, Plex, `rclone`, or `ffmpeg`.
- **Clean `YYYY/MM/` library** — Plain chronological folder tree with no album clutter or leftover `.json` sidecars.
- **Multi-account & idempotent** — Merges exports across multiple Google accounts and safely handles annual full re-exports.
- **Built-in Web UI (port `8080`)** — Connect Google accounts via OAuth 2.0, browse your library with EXIF/video playback, review duplicates side-by-side, inspect logs, and monitor storage.
- **Smart deduplication** — Exact SHA-256 matching, Google Photos edit/Portrait reconciliation, and perceptual hashing (`pHash`) with quarantine review.
- **Automated backups & self-healing** — Nightly SQLite snapshots preserve accounts and purge decisions so `/photos` can be rebuilt from Takeout archives.
- **Ntfy alerts & renewal reminders** — Optional push notifications for sync status, OAuth re-auth issues, stale Takeout schedules, and backup errors.
- **Single-container deployment** — Hardened, non-root multi-arch image (`amd64`/`arm64`) ready for Docker or Kubernetes.

---

## Screenshots

| Dashboard (Dark Mode) | Dashboard (Light Mode) |
|---|---|
| ![PhotoUnbox Dashboard Dark Mode](docs/screenshots/dashboard-dark.png) | ![PhotoUnbox Dashboard Light Mode](docs/screenshots/dashboard-light.png) |

| Photo Library Browser (Timeline Scrubber & Lightbox) | Google Accounts (OAuth 2.0 Management) |
|---|---|
| ![PhotoUnbox Photo Library](docs/screenshots/photo-library-dark.png) | ![PhotoUnbox Google Accounts](docs/screenshots/accounts-dark.png) |

| Dupes Review (Grouped Burst & Duplicate Review) | Full-Screen Filmstrip Lightbox (Decisions & EXIF) |
|---|---|
| ![PhotoUnbox Dupes Review](docs/screenshots/dupes-review-dark.png) | ![PhotoUnbox Dupes Lightbox](docs/screenshots/dupes-lightbox-dark.png) |

| Sync Runs History (Per-Run Logs & Cleanup) | System Config & Database Backups |
|---|---|
| ![PhotoUnbox Sync Runs History](docs/screenshots/sync-runs-dark.png) | ![PhotoUnbox System Config and Backups](docs/screenshots/config-backups-dark.png) |

---

## Why This Architecture?

1. **Google Photos API changes (March 31, 2025):** Google removed full-library read scopes (`photoslibrary.readonly`, `photoslibrary`, `photoslibrary.sharing`) from the Google Photos Library API. The replacement Picker API requires manual interactive selection, making headless API syncing unviable.
2. **Captures shared photos & cloud edits:** Unlike phone-only sync, Google Takeout exports shared photos saved from others and edits/creations made inside Google Photos (`-edited` variants).
3. **Encrypted OAuth 2.0 refresh tokens stored in SQLite:** Google API keys cannot access private Drive files, and Service Accounts don't own personal Drive libraries. Each Google account authorizes once through the PhotoUnbox Web UI (backed by your Google Cloud OAuth 2.0 Web client in **Production** mode), storing AES-256-GCM encrypted refresh tokens (with per-account Associated Data) in `/data/sync.db` (keyed by `TOKEN_ENCRYPTION_KEY`) while keeping short-lived access tokens strictly in memory.

---

## Architecture & Pipeline

1. **Fetch from Google Drive (or Local Staging)** — Polls each connected account independently via Drive API v3 (with per-account failure isolation), waits for multi-part Takeout exports (`001..N`) to settle, and downloads them into `/staging`. Manually dropped `.zip` archives in `/staging/` are also supported.
2. **Extract & Embed Metadata** — Prioritizes canonical `Photos from YYYY` folders to avoid album duplicates, matches Google's `.json` sidecars (including truncated and `-edited` variants), and writes timezone-aware timestamps, GPS, captions, Favorites, and People tags into embedded EXIF/XMP/QuickTime metadata via `exiftool`.
3. **Deduplicate Across Accounts** — Runs exact `SHA-256` matching first (before metadata writes), followed by same-account edit/Portrait reconciliation and perceptual `pHash` matching for still images. Missing GPS or captions are rescued onto the winning copy, and lower-resolution perceptual duplicates are quarantined in `/dupes_review/` rather than blindly deleted.
4. **Organize, Back Up & Notify** — Outputs renamed files (keeping Live Photo pairs together) into `/photos/YYYY/MM/`, saves nightly hot SQLite backups to `/backups` for self-healing restores, and optionally sends Ntfy notifications.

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

### Step 2: Deploy the Container (Docker / Kubernetes)

Create the 5 host directories (no `/config` directory needed):

```bash
mkdir -p data staging photos dupes_review backups
```

Generate a required `TOKEN_ENCRYPTION_KEY` (a base64-encoded 32-byte / 256-bit AES-256-GCM key used to encrypt Google OAuth refresh tokens at rest in `/data/sync.db` and database backups):

```bash
openssl rand -base64 32
```

*(Alternatively, with Python: `python3 -c "import base64, secrets; print(base64.b64encode(secrets.token_bytes(32)).decode())"`.)*

Configure `TOKEN_ENCRYPTION_KEY`, `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, and `BASE_URL` in your `.env` (or container environment / Kubernetes secrets) and start the container:

```bash
cp .env.example .env
# Edit .env with TOKEN_ENCRYPTION_KEY, GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET, BASE_URL, TZ
docker compose up -d
```

> **Token encryption key management:** PhotoUnbox will refuse to start if `TOKEN_ENCRYPTION_KEY` is missing or invalid. Store this key securely alongside your other secrets (not inside `/backups`) so SQLite database backups stay protected at rest. If you ever rotate `TOKEN_ENCRYPTION_KEY` — or upgrade from an older unencrypted database — existing accounts will automatically show a **Needs Re-auth** badge; simply click **Reconnect** on each account to re-authorize and store a newly encrypted refresh token.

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

Refresh tokens are encrypted at rest with `TOKEN_ENCRYPTION_KEY` in `/data/sync.db`, while short-lived access tokens are kept in memory only and refreshed automatically on every run. If a token is ever revoked (or `TOKEN_ENCRYPTION_KEY` is rotated), the account shows a **Needs Re-auth** chip with a 1-click reconnect button.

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
4. Open **Dupes Review** in the UI to review grouped duplicate & burst clusters together, toggle which shots to **Keep** vs **Purge** in each group (photos you keep together are remembered so future scans skip them), click **GPS** chips to open embedded coordinates in Google Maps, or open the full-screen filmstrip lightbox for fast keyboard culling (`←`/`→`/`1–9` switch shot, `Space` toggle Keep, `O` keep only this, `K` keep all, `Enter` apply & next group, `↑`/`↓` prev/next group, `I` Info/EXIF). You can also click **Scan Library** (or run `photounbox scan-dupes`) to retroactively scan existing `/photos/` for multi-shot bursts, or **Restore All / Filtered** to move quarantined photos back to `/photos/` in bulk. Purged `raw_sha256` hashes remain in `/data/sync.db` so future full exports continue skipping them.

---

## Local Staging Mode & CLI

Drop Takeout `.zip` archives directly into `/staging/` (imported as `local`) or `/staging/<account_name>/` and trigger **Local-Only Dry-Run** in the UI, or run via CLI:

```bash
docker exec -it photounbox photounbox run --dry-run
docker exec -it photounbox photounbox run --account alice --dry-run
docker exec -it photounbox photounbox run --local-only
docker exec -it photounbox photounbox run --keep-staging-zips
docker exec -it photounbox photounbox backup-db
docker exec -it photounbox photounbox reconcile-edits --dry-run
docker exec -it photounbox photounbox reconcile-edits
# Retroactively scan existing /photos/ for burst photo groups & near-duplicates
docker exec -it photounbox photounbox scan-dupes --dry-run --threshold 8 --window-minutes 5
docker exec -it photounbox photounbox scan-dupes --threshold 8 --window-minutes 5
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
| `TOKEN_ENCRYPTION_KEY` | *(required)* | Required base64-encoded 32-byte (256-bit) AES-256-GCM key (44 chars) used to encrypt Google OAuth refresh tokens at rest in `/data/sync.db` and backups. Generate with `openssl rand -base64 32`. |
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
| `/staging` | Temporary per-account download & extraction workspace (also accepts manually dropped `.zip` archives). |
| `/photos` | Clean, viewer-agnostic `YYYY/MM/` output library. |
| `/dupes_review` | Quarantine folder for lower-resolution perceptual duplicate losers. |
| `/backups` | Automated nightly and on-demand hot SQLite database backups (`photounbox-sync-*.db`). |

---

## License

PhotoUnbox is licensed under the [MIT License](LICENSE).
