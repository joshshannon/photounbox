---
layout: home

hero:
  name: PhotoUnbox
  text: Unbox, merge & deduplicate Google Photos Takeout archives
  tagline: A self-hosted, multi-account, viewer-agnostic Docker container that turns Google Takeout exports into a clean chronological YYYY/MM/ media library.
  image:
    src: /logo.png
    alt: PhotoUnbox Logo
  actions:
    - theme: brand
      text: Get Started
      link: /guide/getting-started
    - theme: alt
      text: Configuration Reference
      link: /reference/configuration
    - theme: alt
      text: View Gallery
      link: /gallery

features:
  - icon: 📦
    title: Viewer-Agnostic & Lightweight
    details: Pure Python + exiftool with no coupling to Immich, Plex, rclone, or ffmpeg. Outputs a plain chronological YYYY/MM/ folder tree with zero leftover .json sidecars.
  - icon: 👥
    title: Multi-Account & Idempotent
    details: Automatically fetches Google Takeout .zip and .tgz exports from multiple Google Drive accounts via native OAuth 2.0 and safely handles annual full re-exports.
  - icon: 🧬
    title: Smart Two-Stage Deduplication
    details: Combines exact SHA-256 matching, Google Photos edit & Pixel Portrait reconciliation, and 64-bit perceptual hashing (pHash) with non-destructive quarantine review.
  - icon: 🏷️
    title: Rich Embedded Metadata
    details: Merges Google's .json sidecars back into standard EXIF, XMP, and QuickTime tags—preserving timestamps, GPS, captions, Favorites (XMP:Rating=5), and People tags.
  - icon: 🖥️
    title: Built-In Web UI
    details: Connect Google accounts, browse your library with EXIF inspection and video playback, cull burst duplicates in a keyboard-driven filmstrip lightbox, and inspect logs.
  - icon: 🛡️
    title: Encrypted, Backed Up & Alerted
    details: AES-256-GCM encrypted OAuth refresh tokens, optional Google OIDC login, nightly online SQLite backups, and optional Ntfy/webhook alerts, quota warnings, and Takeout renewal reminders.
---

<div class="vp-doc" style="max-width: 1152px; margin: 32px auto 0; padding: 0 24px;">

## At a Glance

PhotoUnbox runs as a single hardened, non-root multi-arch container (`linux/amd64`, `linux/arm64`) with a built-in Web UI on port `8080`.

<div class="screenshot-grid">
  <figure class="screenshot-card">

![PhotoUnbox Dashboard Dark Mode](/screenshots/dashboard-dark.png)

  <figcaption><strong>Dashboard (Dark Mode)</strong>Monitor sync health, connected accounts, storage usage, and trigger runs on demand.</figcaption>
  </figure>
  <figure class="screenshot-card">

![PhotoUnbox Photo Library](/screenshots/photo-library-dark.png)

  <figcaption><strong>Photo Library Browser</strong>Browse your chronological YYYY/MM/ library with timeline scrubbing, EXIF inspection, and video playback.</figcaption>
  </figure>
</div>

</div>
