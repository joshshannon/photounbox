# Connect Accounts, Schedule Takeout & Go Live

Once PhotoUnbox is running, finish setup directly from the Web UI and Google Takeout.

## Connect Each Google Account in the Web UI

1. Open your configured `BASE_URL` (e.g. `https://photounbox.example.com`) in your browser.
2. Navigate to **Google Accounts**, enter an account label (e.g. `alice`), keep the Drive folder as `Takeout` (or customize it), and click **Connect Google**.
3. Sign in with Google—click **Advanced → Go to PhotoUnbox (unsafe)** on the personal-app consent screen—and approve Drive access.
4. Repeat for each additional account (family members can open the same URL on their own device and click **Connect Google**).

![PhotoUnbox Google Accounts](/screenshots/accounts-dark.png)

Refresh tokens are encrypted at rest with `TOKEN_ENCRYPTION_KEY` in `/data/sync.db`, while short-lived access tokens stay in memory only and refresh automatically on every run. If a token is ever revoked (or `TOKEN_ENCRYPTION_KEY` is rotated), the account displays a **Needs Re-auth** chip with a 1-click reconnect button.

## Configure Scheduled Incremental Google Takeout

Log in to [Google Takeout](https://takeout.google.com/) separately for **each** Google account:

1. Click **Deselect all**, then check **only Google Photos**.
2. Click **Next step**.
3. Configure delivery:
   - **Destination:** **Add to Drive** (Google automatically saves archives into the `Takeout/` folder on Drive).
   - **Frequency:** **Export every 2 months for 1 year** (or monthly if offered) and choose **incremental / new and updated data** where available.
   - **File type & size:** `.zip` or `.tgz` (e.g. `10 GB` or `50 GB` split size—multi-part archives in `.zip`, `.tgz`, and `.tar.gz` are all handled automatically; `.tgz` is especially well-suited for Linux/NAS hosts and large splits).
4. Click **Create export**.

::: tip Annual Renewal Tracking
Google Takeout schedules expire after **1 year**. PhotoUnbox tracks each connected account's last processed Takeout export, flags overdue accounts with a **Takeout Stale** badge in the UI, and sends a per-account Ntfy renewal reminder after `STALE_EXPORT_ALERT_DAYS` (default `40` days) with no new export.

When you restart the schedule next year, Google starts with a **full export** again—`/data/sync.db`'s exact + perceptual deduplication makes full re-exports completely safe and idempotent.
:::

## Dry-Run, Go Live & Review Dupes

1. Click **Run Dry-Run** in the PhotoUnbox UI (and monitor live progress on the Dashboard, **Sync Runs**, or **Logs**) to verify everything safely without modifying `/photos`, `/dupes_review`, or Google Drive.
2. When satisfied, set `DRY_RUN=false` in your container environment (or click **Run Sync Now** for a one-off live run).
3. After verifying imported files in `/photos` (or browsing them in **Photo Library**), optionally set `DELETE_FROM_DRIVE=true` so processed Takeout zips are removed from Google Drive automatically—only after zero-error batches when `DRY_RUN=false`.
4. Open **Dupes Review** in the UI to review grouped duplicate and burst clusters, keep or purge shots, or launch the full-screen filmstrip lightbox for fast keyboard culling.

See [Deduplication & Dupes Review](/features/deduplication) for full details on pHash tuning, keyboard shortcuts, and retroactive scans.
