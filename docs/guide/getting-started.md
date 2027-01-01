# Getting Started

Follow these five steps to go from zero to automated multi-account Google Photos archival.

## Setup Overview

1. **[Create a Google Cloud OAuth 2.0 Web Client](/guide/google-oauth)** — Enable Google Drive API, publish your personal OAuth consent screen to **Production** mode (so refresh tokens do not expire every 7 days), and create a Web Application Client ID and Secret.
2. **[Deploy the Container](/guide/deployment)** — Create the 5 persistent host directories, generate `TOKEN_ENCRYPTION_KEY`, configure `.env`, and launch PhotoUnbox via Docker Compose or Kubernetes.
3. **[Connect Google Accounts](/guide/takeout-setup#step-3-connect-each-google-account-in-the-web-ui)** — Open the PhotoUnbox Web UI and connect one or more Google accounts with one click.
4. **[Schedule Google Takeout](/guide/takeout-setup#step-4-configure-scheduled-incremental-google-takeout)** — Configure recurring exports to Google Drive on each account.
5. **[Dry-Run, Go Live & Review Dupes](/guide/takeout-setup#step-5-dry-run-go-live-review-dupes)** — Verify your first batch safely in `DRY_RUN` mode, switch to live imports, and cull any near-duplicates in Dupes Review.

::: tip Just want to test with existing Takeout `.zip` files?
You can skip Google Cloud OAuth entirely at first and drop `.zip` archives straight into `/staging/`. See [Local Staging Mode](/guide/local-staging).
:::

## Prerequisites

- Docker & Docker Compose (or Kubernetes) on `linux/amd64` or `linux/arm64`
- A public or LAN HTTPS URL for your PhotoUnbox Web UI (`BASE_URL`, e.g., `https://photounbox.example.com`) if you are connecting Google Drive accounts via OAuth 2.0
- Sufficient staging disk space (at least `2.5×` the compressed size of your largest Takeout export batch, configurable via `DISK_SPACE_MULTIPLIER`)
