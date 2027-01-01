<p align="center">
  <img src="docs/public/logo.png" alt="PhotoUnbox Logo" width="96" height="96" />
</p>

<h1 align="center">PhotoUnbox</h1>

<p align="center">
  <strong>Unbox, merge &amp; deduplicate Google Photos Takeout archives.</strong>
</p>

<p align="center">
  <a href="https://joshshannon.github.io/photounbox/"><strong>Documentation</strong></a> ·
  <a href="https://joshshannon.github.io/photounbox/guide/getting-started">Getting Started</a> ·
  <a href="https://joshshannon.github.io/photounbox/reference/configuration">Configuration</a> ·
  <a href="https://joshshannon.github.io/photounbox/reference/cli">CLI Reference</a> ·
  <a href="https://joshshannon.github.io/photounbox/gallery">Screenshots</a>
</p>

---

A self-hosted, multi-account, viewer-agnostic Docker container that automatically fetches **Google Photos** Google Takeout `.zip`, `.tgz`, and `.tar.gz` exports directly from multiple Google Drive accounts via the native Google Drive API, merges Google's `.json` sidecar metadata back into standard embedded EXIF/XMP/QuickTime tags via `exiftool`, deduplicates across all accounts (exact SHA-256 + perceptual image hashing), and outputs a single clean chronological `YYYY/MM/` media library.

- **Viewer-agnostic & lightweight** — Pure Python + `exiftool`, with no coupling to Immich, Plex, `rclone`, or `ffmpeg`.
- **Clean `YYYY/MM/` library** — Plain chronological folder tree with no album clutter or leftover `.json` sidecars.
- **Multi-account & idempotent** — Merges exports across multiple Google accounts and safely handles annual full re-exports.
- **Built-in Web UI (port `8080`)** — Connect Google accounts via OAuth 2.0, browse your library with EXIF/video playback, review duplicates side-by-side, inspect logs, and monitor storage.
- **Smart deduplication** — Exact SHA-256 matching, Google Photos edit/Portrait reconciliation, and perceptual hashing (`pHash`) with quarantine review.
- **Automated backups & self-healing** — Nightly SQLite snapshots preserve accounts and purge decisions so `/photos` can be rebuilt from Takeout archives.
- **Alerts, webhooks & renewal reminders** — Optional Ntfy and generic JSON webhook notifications for sync status, OAuth re-auth issues, stale Takeout schedules, disk/Drive quota warnings, and backup errors.
- **Single-container deployment** — Hardened, non-root multi-arch image (`amd64`/`arm64`) built on Chainguard Wolfi, ready for Docker or Kubernetes.

---

## Screenshots

| Dashboard (Dark Mode) | Photo Library Browser |
|---|---|
| ![PhotoUnbox Dashboard Dark Mode](docs/public/screenshots/dashboard-dark.png) | ![PhotoUnbox Photo Library](docs/public/screenshots/photo-library-dark.png) |

| Dupes Review (Burst & Duplicate Culling) | Full-Screen Filmstrip Lightbox |
|---|---|
| ![PhotoUnbox Dupes Review](docs/public/screenshots/dupes-review-dark.png) | ![PhotoUnbox Dupes Lightbox](docs/public/screenshots/dupes-lightbox-dark.png) |

*See all Light & Dark screenshots in the [Screenshot Gallery](https://joshshannon.github.io/photounbox/gallery).*

---

## Quick Start

```bash
# 1. Create persistent host directories
mkdir -p data staging photos dupes_review backups

# 2. Generate a required 256-bit token encryption key
openssl rand -base64 32

# 3. Copy .env.example, add TOKEN_ENCRYPTION_KEY, Google OAuth credentials, BASE_URL, and TZ
cp .env.example .env

# 4. Launch PhotoUnbox (Web UI on port 8080)
docker compose up -d
```

Multi-arch (`linux/amd64`, `linux/arm64`) images are published to `ghcr.io/joshshannon/photounbox` (`:latest`, `:1` / `:1.0` / `:1.0.0`, and `:edge`).

---

## Documentation

Full guides and reference documentation are hosted at **[joshshannon.github.io/photounbox](https://joshshannon.github.io/photounbox/)**:

- **[Getting Started & Step-by-Step Setup](https://joshshannon.github.io/photounbox/guide/getting-started)** — Google Cloud OAuth 2.0 (Production mode), Docker/NAS deployment, connecting accounts, and scheduling Takeout.
- **[How PhotoUnbox Works](https://joshshannon.github.io/photounbox/guide/architecture)** — March 2025 Google Photos API changes and the 4-stage sync pipeline.
- **[Deduplication & Dupes Review](https://joshshannon.github.io/photounbox/features/deduplication)** — SHA-256, edit/Portrait reconciliation, pHash quarantine, lightbox shortcuts, and `scan-dupes`.
- **[Metadata & Organization](https://joshshannon.github.io/photounbox/features/metadata)** — EXIF/XMP/QuickTime, Favorites, People tags, and Live Photos.
- **[Authentication & Security](https://joshshannon.github.io/photounbox/features/authentication)** — AES-256-GCM refresh token encryption and optional built-in Google OIDC login.
- **[Backups & Self-Healing](https://joshshannon.github.io/photounbox/features/backups)** — Integrity-verified nightly SQLite backups, `restore-db`, and disaster recovery.
- **[Notifications & Webhooks](https://joshshannon.github.io/photounbox/features/notifications)** — Ntfy push alerts, generic JSON webhooks (`WEBHOOK_URL`), and stale Takeout renewal reminders.
- **[Configuration & Volumes Reference](https://joshshannon.github.io/photounbox/reference/configuration)** — Complete environment variable and volume tables.
- **[CLI Reference](https://joshshannon.github.io/photounbox/reference/cli)** — `run`, `scan-dupes`, `backup-db`, `restore-db`, and `rotate-key`.
- **[Local Development & Testing](https://joshshannon.github.io/photounbox/development/local-dev)** — Docker dev environment, Playwright E2E, pytest, and local docs preview.

---

## License

PhotoUnbox is licensed under the [MIT License](LICENSE).
