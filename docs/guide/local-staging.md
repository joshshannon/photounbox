# Local Staging Mode

You do not need to connect Google Drive to use PhotoUnbox. If you already downloaded Google Takeout `.zip`, `.tgz`, or `.tar.gz` archives manually, drop them straight into `/staging` and run in local-only mode.

## Directory Layout

Place `.zip`, `.tgz`, or `.tar.gz` files in either:

- `/staging/` — imported under the default `local` account name
- `/staging/<account_name>/` — imported under `<account_name>` (e.g. `/staging/alice/takeout-20260101T000000Z-001.tgz` or `.zip`)

Multi-part Takeout exports (`-001.zip`/`-002.zip` or `-001.tgz`/`-002.tgz`) are automatically grouped by batch ID and extracted together.

## Running Local-Only Syncs

From the **Web UI**, click **Local-Only Dry-Run** (or trigger a local-only sync from the Dashboard).

From the **CLI**:

```bash
# Preview a local-only run without writing to /photos or /dupes_review
docker exec -it photounbox photounbox run --local-only --dry-run

# Run a live local-only import
docker exec -it photounbox photounbox run --local-only

# Target a single local account folder
docker exec -it photounbox photounbox run --local-only --account alice

# Keep .zip archives in /staging after completion (useful for re-runs or metadata backfill)
docker exec -it photounbox photounbox run --local-only --keep-staging-zips
```

## Retaining Staging Archives (`KEEP_STAGING_ZIPS`)

By default (`KEEP_STAGING_ZIPS=false`), PhotoUnbox cleans up processed `.zip` archives in `/staging` after a successful batch.

Setting `KEEP_STAGING_ZIPS=true` (or passing `--keep-staging-zips`):
- Retains downloaded and local `.zip` files in `/staging` after completed sync and backfill runs.
- Automatically reuses already-staged zips with matching byte sizes on subsequent runs so Google Drive parts aren't re-downloaded.
- Still skips already-completed batches recorded in `/data/sync.db` to prevent redundant extraction unless you explicitly pass `--force-resync`.
