# `gphotos-takeout-sync`

A self-hosted, multi-account, viewer-agnostic Docker container that automatically fetches **Google Photos** Google Takeout `.zip` exports from multiple Google Drive accounts, merges Google's `.json` sidecar metadata back into standard embedded EXIF/XMP/QuickTime tags via `exiftool`, deduplicates across all accounts (exact SHA-256 + perceptual image hashing), and outputs a single clean chronological `YYYY/MM/` media library.

- **Pure Python + `exiftool` + `rclone` only** — zero coupling to Immich, `immich-go`, Plex, or any photo manager's API or database.
- **No album clutter, no leftover `.json` sidecars** — `/photos` is a plain, self-contained `YYYY/MM/` tree readable by any photo viewer or file browser.
- **Multi-account & idempotent** — safely merges exports from multiple Google accounts (e.g., you + spouse) and safely handles Google's annual full re-exports without duplicating files.

---

## Why This Architecture?

1. **Google Photos API changes (March 31, 2025):** Google removed full-library read scopes (`photoslibrary.readonly`, `photoslibrary`, `photoslibrary.sharing`) from the Google Photos Library API. The replacement Picker API requires manual interactive selection, making headless API syncing unviable.
2. **Captures shared photos & cloud edits:** Unlike phone-only sync, Google Takeout exports shared photos saved from others and edits/creations made inside Google Photos (`-edited` variants).
3. **OAuth 2.0 refresh tokens via `rclone`:** Google API keys cannot access private Drive files, and Service Accounts don't own personal Drive libraries. Separate OAuth 2.0 `rclone` remotes (backed by a Google Cloud OAuth app published to **Production** mode) allow reliable, unattended long-lived access per account.

---

## Architecture & Pipeline

1. **Multi-Account Drive Fetch (`rclone` + OAuth 2.0)**
   - Polls each enabled account in `/config/accounts.yaml` independently with failure isolation (an expired token or error on one account never blocks others).
   - Groups multi-part exports by `(account, export_timestamp_prefix)` and waits until all contiguous parts (`001..N`) are present, settled, and fully downloaded into `/staging/<account>/<batch_id>/` before extracting.
   - Supports a **local-inbox fallback** for manually dropped `.zip` files in `/staging/`.
2. **Extract & Metadata Merge (Python + `exiftool`)**
   - Checks available disk space on `/staging` (~2.5× archive size) before extracting.
   - Ignores album organization and prioritizes canonical `Photos from YYYY` folders so Takeout's album duplicates are skipped cleanly.
   - Matches Google Takeout's quirky sidecar names: `.json`, `.supplemental-metadata.json`, ~46-character filename truncation, duplicate counter flips (`IMG_1234(1).jpg` ↔ `IMG_1234.jpg.supplemental-metadata(1).json` / `.json(1)`), and `-edited` variants falling back to the unedited file's JSON.
   - Writes timezone-aware timestamps:
     - **Images:** Converts UTC Takeout timestamps to `TZ` for `EXIF:DateTimeOriginal` + `OffsetTimeOriginal` + `XMP:DateTimeOriginal`.
     - **Videos (MP4/MOV):** Writes `QuickTime:CreateDate` in **UTC** (per QuickTime spec) and `Keys:CreationDate` in local `TZ` with explicit offset so photo viewers don't shift video times by several hours.
   - Writes GPS from `geoData` (falling back to `geoDataExif`; ignoring `0.0, 0.0`) and non-empty `description`. Never overwrites valid existing embedded EXIF/GPS with empty values.
   - Updates filesystem `mtime` to match capture time.
3. **Two-Stage Cross-Account Deduplication (`/data/sync.db` + `imagehash`)**
   - **Stage 1 (Exact `raw_sha256`):** Hashed *before* `exiftool` modifies the file so identical shared photos across accounts or yearly full re-exports are skipped even if each account's JSON differs.
   - **Stage 2 (Perceptual `pHash`, still images incl. HEIC/HEIF):**
     - Scoped to active, non-`-edited` photos within `±PHASH_WINDOW_HOURS` (default `24h`) and Hamming distance `<= PHASH_THRESHOLD` (default `4`).
     - `-edited` variants are always skipped so crops/edits are never merged into originals.
     - **Winner selection:** Higher resolution (`width × height`) → larger `file_size` → incumbent.
     - **Metadata rescue:** If the losing copy has GPS or description that the winner lacks, those tags are merged into the winner via `exiftool` before quarantining the loser.
     - **Quarantine, never blind-delete:** Losing copies (including lower-res existing files replaced by a higher-res upgrade) are moved to `/dupes_review/` and logged in SQLite.
4. **Chronological Output (`/photos/YYYY/MM/`)**
   - Formats filenames with `RENAME_PATTERN` (default `{YYYY}-{MM}-{DD}_{HH}-{mm}-{ss}_{original_stem}`).
   - Keeps Live Photo / Motion Photo pairs (`.HEIC`/`.JPG` + `.MOV`) in the same `YYYY/MM/` folder with matching renamed stems.
   - Falls back to `/photos/UnknownDate/` if neither JSON nor embedded EXIF has a date.

---

## Step-by-Step Setup

### Step 1: Create a Google Cloud OAuth 2.0 Client ID (Production Mode)

> **Important:** You **must** publish your Google Cloud OAuth consent screen to **Production** mode.
> In Google Cloud's default **Testing** mode, OAuth 2.0 refresh tokens **expire automatically every 7 days**, which will break unattended scheduled syncs. For personal use (you and your spouse), switching to **Production** mode does **not** require submitting your app for formal Google verification — you simply click through Google's "unverified app" warning screen once per account during initial `rclone` authorization.

1. Go to the [Google Cloud Console](https://console.cloud.google.com/) and create a new project (e.g., `gphotos-takeout-sync`).
2. Navigate to **APIs & Services → Library**, search for **Google Drive API**, and click **Enable**.
3. Navigate to **APIs & Services → OAuth consent screen** (or **Google Auth Platform → Audience / Branding**):
   - Choose **External** user type.
   - Fill in an App Name (e.g., `gphotos-takeout-sync`) and your email for support/developer contact.
   - Save through Scopes (no extra config required here; `rclone` requests the Drive scope).
   - Under **Publishing status**, click **Publish App** to move from **Testing** → **In production**. (Ignore any prompt to submit for verification — formal verification is only needed for public third-party apps.)
4. Navigate to **APIs & Services → Credentials → Create Credentials → OAuth client ID**:
   - Application type: **Desktop app**
   - Name: `rclone-takeout-sync`
   - Copy the generated **Client ID** and **Client Secret**.

*(You only need **one** Google Cloud OAuth Client ID — both Google accounts can authorize against it.)*

---

### Step 2: Create Separate `rclone` OAuth Remotes (`config/rclone.conf`)

Create the local config directory and configure one `rclone` Google Drive remote per Google account:

```bash
mkdir -p config data staging photos dupes_review
```

Run `rclone config` (either locally or using the built container image):

```bash
rclone --config ./config/rclone.conf config
```

Repeat the following once per Google account (e.g., `gdrive_a` for Account A, `gdrive_b` for Account B):

1. `n` (New remote)
2. Name: `gdrive_a` (then `gdrive_b` on the second pass)
3. Storage: `drive` (Google Drive)
4. `client_id`: paste your **Google Cloud OAuth Client ID** from Step 1
5. `client_secret`: paste your **Google Cloud OAuth Client Secret** from Step 1
6. `scope`:
   - Choose `1` (`drive` — full access) if you plan to enable `DELETE_FROM_DRIVE=true` later, **or**
   - Choose `2` (`drive.readonly`) if you want strictly read-only Drive access (`DELETE_FROM_DRIVE=false`).
7. Leave `service_account_file` **blank** (we use OAuth 2.0 user refresh tokens, not Service Accounts).
8. Complete the browser OAuth flow for that Google account:
   - When Google displays *"Google hasn't verified this app"*, click **Advanced → Go to gphotos-takeout-sync (unsafe)** and grant permission.
9. Confirm the remote is **not** a Shared Drive (`n`) and save (`y`).

Verify both remotes can list their Takeout folders:

```bash
rclone --config ./config/rclone.conf lsd gdrive_a:Takeout
rclone --config ./config/rclone.conf lsd gdrive_b:Takeout
```

---

### Step 3: Configure `accounts.yaml` and `.env`

Copy the example templates and customize them:

```bash
cp accounts.yaml.example config/accounts.yaml
cp .env.example .env
```

Edit `config/accounts.yaml` to match your `rclone.conf` remote names:

```yaml
accounts:
  - name: "account_a"
    remote: "gdrive_a"
    path: "Takeout"
    enabled: true
  - name: "account_b"
    remote: "gdrive_b"
    path: "Takeout"
    enabled: true
```

Edit `.env` to set your timezone (`TZ`), file ownership (`PUID`/`PGID`), and `SCHEDULE_CRON`. Keep `DRY_RUN=true` and `DELETE_FROM_DRIVE=false` for your first test run!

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

> **Annual Renewal Note:** Google Takeout schedules expire after **1 year** (6 bi-monthly exports). Set a yearly calendar reminder to restart the Takeout schedule on each account. When you restart it next year, Google begins with a **full export** again — `gphotos-takeout-sync`'s persistent `/data/sync.db` exact + perceptual deduplication makes full re-exports completely safe and idempotent. Just ensure `/staging` has ~2.5× the full export size in free space during that yearly run.

---

### Step 5: Run a Safe Dry-Run First

Build the container and execute a one-off dry-run:

```bash
docker compose build
docker compose run --rm gphotos-takeout-sync run --dry-run
```

You can also target a single account or run against manually dropped local zips in `./staging/`:

```bash
# Single account dry-run
docker compose run --rm gphotos-takeout-sync run --account account_a --dry-run

# Local-inbox only (skip Google Drive rclone polling)
docker compose run --rm gphotos-takeout-sync run --local-only --dry-run
```

Inspect the structured `BATCH_SUMMARY`, `ACCOUNT_SUMMARY`, and `COMBINED_SUMMARY` logs. In `--dry-run` mode, nothing is written to `/photos`, `/dupes_review`, or `/data/sync.db`, and no files are deleted from `/staging` or Google Drive.

When satisfied:
1. Set `DRY_RUN=false` in `.env`.
2. Run a live pass or start the scheduled container:
   ```bash
   docker compose up -d
   docker compose logs -f
   ```
3. Only after verifying imported files in `./photos/`, optionally flip `DELETE_FROM_DRIVE=true` in `.env` to auto-delete processed Takeout zips from Drive after zero-error batches.

---

## Inspecting `/dupes_review/`

Whenever Stage 2 perceptual hashing finds two versions of the same photo (e.g., a compressed copy shared via messaging vs. the full-resolution camera original), the higher-resolution / less-compressed winner stays in `/photos/` (with any missing GPS or description rescued from the loser) and the loser is moved to `./dupes_review/`.

Inspect quarantined matches in SQLite before deleting files in `./dupes_review/`:

```bash
sqlite3 ./data/sync.db "
SELECT q.dest_path AS quarantined,
       q.width || 'x' || q.height AS loser_res,
       w.dest_path AS winner_in_photos,
       w.width || 'x' || w.height AS winner_res,
       q.hamming_distance AS dist
FROM media_files q
JOIN media_files w ON q.duplicate_of_id = w.id
WHERE q.status = 'quarantined'
ORDER BY q.processed_at DESC;
"
```

Once you have reviewed the files in `./dupes_review/`, you can safely delete them from disk (their `raw_sha256` remains in `/data/sync.db` so they will be skipped automatically if they appear in a future yearly full export).

---

## Local-Inbox Fallback Mode

You can process manually downloaded Takeout `.zip` files without configuring Google Drive or `rclone.conf`:

- Drop zips into `./staging/` (imported under account `"local"`), **or**
- Drop zips into `./staging/<account_name>/` (attributed to `<account_name>`).

Then run:

```bash
docker compose run --rm gphotos-takeout-sync run --local-only
```

---

## Configuration Reference

### Environment Variables

| Variable | Default | Description |
|---|---|---|
| `SCHEDULE_CRON` | `0 3 * * *` | 5-field cron schedule (in container `TZ`). Set to `once` to run once and exit. |
| `RUN_ON_STARTUP` | `false` | Run an immediate sync pass when starting in `daemon` mode. |
| `DRY_RUN` | `true` (compose) | Simulate all actions without modifying `/photos`, `/dupes_review`, SQLite, or Drive. |
| `DELETE_FROM_DRIVE` | `false` | Delete processed Takeout zips from Google Drive **only** after a zero-error batch when `DRY_RUN=false`. |
| `ENABLE_PHASH_DEDUPE` | `true` | Enable Stage 2 perceptual hashing for still images (JPEG/PNG/HEIC/WebP/etc.). |
| `PHASH_THRESHOLD` | `4` | Maximum Hamming distance (out of 64 bits) to consider two images perceptual duplicates. |
| `PHASH_WINDOW_HOURS` | `24` | Only compare pHash candidates within `±N` hours of capture time. |
| `RENAME_PATTERN` | `{YYYY}-{MM}-{DD}_{HH}-{mm}-{ss}_{original_stem}` | Output filename pattern (also accepts `YYYY-MM-DD_HH-MM-SS_<original_stem>`). |
| `DRIVE_SETTLE_SECONDS` | `300` | Wait until remote Drive zips are at least N seconds old before downloading. |
| `DISK_SPACE_MULTIPLIER` | `2.5` | Minimum free staging space factor relative to compressed archive size. |
| `PUID` / `PGID` | `1000` / `1000` | Ownership applied to created files and directories. |
| `TZ` | `America/New_York` | Timezone for EXIF local timestamps and cron scheduling. |
| `LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING`, or `ERROR`. |

### Volumes

| Container Path | Purpose |
|---|---|
| `/config` | Holds `rclone.conf` (mounted read-write so `rclone` can persist refreshed OAuth tokens) and `accounts.yaml`. |
| `/data` | Persistent shared SQLite database (`sync.db`) across all accounts. |
| `/staging` | Temporary per-account download & extraction workspace (also serves as local zip inbox). |
| `/photos` | Clean, viewer-agnostic `YYYY/MM/` output library. |
| `/dupes_review` | Quarantine folder for lower-resolution perceptual duplicate losers. |

---

## Running the Test Suite

Run the full `pytest` suite (including real `exiftool`, `pillow-heif` HEIC handling, and `imagehash` tests) inside Docker:

```bash
docker build -t gphotos-takeout-sync:test .
docker run --rm -v "$(pwd)/tests:/app/tests:ro" --entrypoint sh gphotos-takeout-sync:test \
  -c "pip install -q pytest && pytest /app/tests"
```
