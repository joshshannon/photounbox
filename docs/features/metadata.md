# Metadata & Library Organization

PhotoUnbox merges Google Takeout `.json` sidecars back into standard embedded metadata using `exiftool` so your photo library stays portable across every photo viewer.

## Embedded EXIF, XMP & QuickTime Metadata

During extraction, PhotoUnbox matches each media file with its corresponding Google Takeout JSON sidecar—handling truncated filenames, duplicate numeric suffixes, and `-edited` variants—and writes:

- **Capture timestamps:** Converts UTC Takeout timestamps into your configured `TZ` for `EXIF:DateTimeOriginal` and QuickTime `Keys:CreationDate`.
- **GPS coordinates:** Embeds latitude, longitude, and altitude when missing from the raw file.
- **Descriptions / captions:** Preserves Google Photos captions in standard EXIF/XMP description tags.
- **Favorites (`WRITE_FAVORITES_METADATA=true`):** Embeds Google Photos `favorited: true` items as standard `XMP:Rating=5`, recognized by Immich, Apple Photos, DigiKam, PhotoPrism, and Lightroom.
- **People / face tags (`WRITE_PEOPLE_METADATA=true`):** Merges Google Photos `people` names non-destructively into `XMP-iptcExt:PersonInImage`, `XMP-dc:Subject`, and `IPTC:Keywords` on still images without overwriting existing tags.

::: tip Backfilling an Existing Library
Already imported photos before enabling Favorites or People tags? Use `backfill-metadata` to non-destructively embed missing Favorites, People tags, GPS, and descriptions into existing `/photos/` files from your Takeout archives:

```bash
docker exec -it photounbox photounbox backfill-metadata --dry-run
docker exec -it photounbox photounbox backfill-metadata --local-only
docker exec -it photounbox photounbox backfill-metadata --source /staging/takeout-20260101T000000Z-001.zip
```
:::

## Clean `YYYY/MM/` Organization & Renaming

Media files are placed into a flat, viewer-agnostic chronological hierarchy:

```text
/photos/
└── 2026/
    └── 07/
        ├── 2026-07-14_18-22-05_IMG_4821.HEIC
        ├── 2026-07-14_18-22-05_IMG_4821.MOV
        └── 2026-07-15_09-10-42_PXL_20260715_131042100.jpg
```

- **Canonical folder preference:** Prioritizes Takeout's `Photos from YYYY` folders so album copies don't create unnecessary duplicates.
- **Live Photo pairing:** Apple Live Photo `.HEIC`/`.JPG` + `.MOV` pairs keep matching stems in the same `YYYY/MM/` directory so viewers continue recognizing them as Live Photos.
- **Customizable filenames (`RENAME_PATTERN`):** Defaults to `{YYYY}-{MM}-{DD}_{HH}-{mm}-{ss}_{original_stem}`. Supported placeholders:
  - `{YYYY}`, `{MM}`, `{DD}`, `{HH}`, `{mm}`, `{ss}`
  - `{original_stem}`
  - `{account}`

## Trashed Items

- `SKIP_TRASHED=true` *(default)* skips items inside Takeout `Trash/` or `Bin/` folders as well as items marked `"trashed": true` in JSON sidecars.
- `PURGE_TRASHED_FROM_LIBRARY=true` *(opt-in)* also removes previously imported copies from `/photos` or `/dupes_review` if the same account later exports them as trashed.

## Built-In Photo Library Browser

Browse your organized `/photos` tree directly in the PhotoUnbox Web UI with a chronological timeline scrubber, account filters, EXIF inspection drawer, and native video playback:

![PhotoUnbox Photo Library](/screenshots/photo-library-dark.png)
