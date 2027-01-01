# Why PhotoUnbox & Architecture

PhotoUnbox is designed from the ground up to provide reliable, automated, viewer-agnostic archival of Google Photos libraries across multiple accounts.

## Why This Architecture?

1. **Google Photos API changes (March 31, 2025):** Google removed full-library read scopes (`photoslibrary.readonly`, `photoslibrary`, `photoslibrary.sharing`) from the Google Photos Library API. The replacement Picker API requires manual interactive selection, making headless API syncing unviable.
2. **Captures shared photos & cloud edits:** Unlike phone-only sync, Google Takeout exports shared photos saved from others and edits/creations made inside Google Photos (`-edited` variants and Pixel Portraits).
3. **Encrypted OAuth 2.0 refresh tokens stored in SQLite:** Google API keys cannot access private Drive files, and Service Accounts do not own personal Drive libraries. Each Google account authorizes once through the PhotoUnbox Web UI (backed by your Google Cloud OAuth 2.0 Web client in **Production** mode), storing AES-256-GCM encrypted refresh tokens (with per-account Associated Data) in `/data/sync.db` (keyed by `TOKEN_ENCRYPTION_KEY`) while keeping short-lived access tokens strictly in memory.
4. **Viewer-agnostic output:** PhotoUnbox writes a clean, standard `YYYY/MM/` media directory with embedded EXIF/XMP/QuickTime metadata—ready for Immich, PhotoPrism, DigiKam, Apple Photos, Plex, or plain file browsing, with zero lock-in.

## Sync Pipeline

Every sync run moves media through four deterministic stages:

### 1. Fetch from Google Drive (or Local Staging)
- Polls each connected account independently via Google Drive API v3 with **per-account failure isolation** (an auth or network error on one account never blocks other accounts).
- Waits for multi-part Takeout exports (`001..N`) to settle (`DRIVE_SETTLE_SECONDS`) so partially written uploads are never downloaded prematurely.
- Streams archive parts in parallel (`DOWNLOAD_WORKERS`) with automatic HTTP `Range` resume into `/staging`, pipelining extraction workers (`EXTRACT_WORKERS`) behind downloads.
- Also supports manually dropped `.zip` archives in `/staging/` or `/staging/<account_name>/` via [Local Staging Mode](/guide/local-staging).

### 2. Extract & Embed Metadata
- Prioritizes canonical `Photos from YYYY` folders to avoid duplicating album copies.
- Matches Google's `.json` sidecars—including truncated filenames, numbered suffixes, and `-edited` variants.
- Writes timezone-aware capture timestamps, GPS coordinates, captions/descriptions, Favorites (`XMP:Rating=5`), and People tags into standard embedded EXIF/XMP/QuickTime tags via `exiftool`.
- Respects Google Photos trash status (`SKIP_TRASHED` and optional `PURGE_TRASHED_FROM_LIBRARY`).

### 3. Deduplicate Across Accounts
- **Stage 1 (Exact SHA-256):** Computes raw content hashes *before* metadata writes so identical files across accounts or annual re-exports are deduplicated immediately.
- **Edit & Pixel Portrait reconciliation:** Links same-account Google Photos edits (`-edited`, `-EDIT`, `~2`/`~3`) and Pixel Portraits to their originals according to `EDIT_POLICY`.
- **Stage 2 (Perceptual Hashing / pHash):** Compares 64-bit perceptual hashes of still images within a configurable capture-time window (`PHASH_WINDOW_HOURS`) and Hamming distance (`PHASH_THRESHOLD`).
- **Metadata rescue & quarantine:** Missing GPS or captions from losing duplicates are rescued onto the winning copy, and lower-resolution perceptual duplicates are quarantined in `/dupes_review/` rather than blindly deleted.

### 4. Organize, Back Up & Notify
- Renames files cleanly (`RENAME_PATTERN`), keeping Live Photo / Motion Photo pairs together, and atomically moves them into `/photos/YYYY/MM/`.
- Saves nightly hot SQLite backups to `/backups` (`BACKUP_CRON`) so accounts, sync state, and purge decisions are preserved and `/photos` can always be rebuilt from Takeout archives.
- Optionally sends [Ntfy and generic JSON webhook notifications](/features/notifications) for sync status, OAuth re-auth issues, stale Takeout schedules, and backup failures.
