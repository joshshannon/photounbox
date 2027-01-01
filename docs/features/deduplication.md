# Deduplication & Dupes Review

PhotoUnbox uses a multi-stage deduplication pipeline so shared family photos, Google Photos cloud edits, bursts, and annual full Takeout re-exports never clutter `/photos`.

## Stage 1: Exact SHA-256 Deduplication

Before any EXIF/XMP metadata is written to a media file, PhotoUnbox computes its raw `SHA-256` content hash and checks `/data/sync.db`:
- Identical files across multiple Google accounts are imported once.
- Annual full re-exports skip already-imported files immediately.
- Files you previously **purged** in Dupes Review keep their `raw_sha256` hash recorded in `/data/sync.db`, so future Takeout exports continue skipping them automatically.

## Edit & Pixel Portrait Reconciliation

Google Photos frequently exports both an original photo and a cloud-edited variant (`-edited`, `-EDIT`, `~2`/`~3`, or Pixel Portrait pairs). Configure how PhotoUnbox resolves same-account edit lineage with `EDIT_POLICY`:

| `EDIT_POLICY` | Behavior |
|---|---|
| `prefer_skip` *(default)* | Keeps the edited version in `/photos` and skips/removes the superseded original cleanly. |
| `prefer_quarantine` | Keeps the edited version in `/photos` and moves the superseded original into `/dupes_review/`. |
| `keep_both` | Imports both the edited photo and original into `/photos`. |

If you change `EDIT_POLICY` later or want to clean up an existing library retroactively, trigger **Reconcile Edits** in the Web UI or run:

```bash
docker exec -it photounbox photounbox reconcile-edits --dry-run
docker exec -it photounbox photounbox reconcile-edits
```

## Stage 2: Perceptual Hashing (`pHash`) & Quarantine

For still images (JPEG, PNG, HEIC, WebP, etc.), PhotoUnbox computes a 64-bit perceptual hash (`ENABLE_PHASH_DEDUPE=true`) and compares candidates within `±PHASH_WINDOW_HOURS` (default `24`) of capture time up to `PHASH_THRESHOLD` Hamming distance (default `4` out of 64 bits).

- **Winner selection:** Higher-resolution images win.
- **Metadata rescue:** If the losing duplicate contains GPS coordinates or a caption missing from the winning copy, PhotoUnbox rescues that metadata onto the winner.
- **Safe quarantine:** Lower-resolution perceptual losers are moved into `/dupes_review/` rather than blindly deleted, ready for visual review.

## Reviewing Duplicates in the Web UI

Open **Dupes Review** in the Web UI to inspect grouped duplicate and burst clusters side-by-side:

![PhotoUnbox Dupes Review](/screenshots/dupes-review-dark.png)

- Toggle which shots to **Keep** vs **Purge** in each group.
- Photos you explicitly keep together are remembered so future scans skip them.
- Click **GPS** chips to open embedded coordinates in Google Maps.
- Use **Restore All / Filtered** to move quarantined photos back into `/photos/` in bulk if you change your mind.

### Full-Screen Filmstrip Lightbox Shortcuts

Click any image to open the full-screen filmstrip lightbox for rapid keyboard culling:

![PhotoUnbox Dupes Lightbox](/screenshots/dupes-lightbox-dark.png)

| Key | Action |
|---|---|
| `←` / `→` or `1`–`9` | Switch between shots in the current group |
| `Space` | Toggle **Keep** on the active shot |
| `O` | Keep **only** the active shot (purge others in group) |
| `K` | **Keep all** shots in the group |
| `Enter` | Apply decision and advance to the next group |
| `↑` / `↓` | Jump to previous / next duplicate group |
| `I` | Toggle Info / EXIF metadata drawer |

## Retroactive Burst & Duplicate Scanning

To scan an existing `/photos/` library for multi-shot bursts or looser near-duplicates (e.g. Hamming distance `8–10` within a 5-minute capture window), click **Scan Library** in Dupes Review or run via CLI:

```bash
# Preview burst groups without moving any files
docker exec -it photounbox photounbox scan-dupes --dry-run --threshold 8 --window-minutes 5

# Quarantine lower-resolution duplicates for review
docker exec -it photounbox photounbox scan-dupes --threshold 8 --window-minutes 5
```

See [CLI Commands — `scan-dupes`](/reference/cli#scan-dupes) for all flags including `--recompute-missing` and `--include-previously-kept`.
