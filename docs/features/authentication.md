# Authentication & Security

PhotoUnbox is hardened for self-hosted deployments with non-root execution, encrypted OAuth refresh tokens, and optional native Google OIDC authentication.

## AES-256-GCM Refresh Token Encryption

Every connected Google account's OAuth 2.0 refresh token is encrypted at rest in `/data/sync.db` (and therefore also in `/backups/*.db`) using **AES-256-GCM** with per-account Associated Data, keyed by `TOKEN_ENCRYPTION_KEY`.

- Short-lived OAuth access tokens are kept **strictly in memory** and never written to disk.
- Removing a connected Google account automatically deletes the local record and issues a best-effort revocation request to Google (`https://oauth2.googleapis.com/revoke`).
- PhotoUnbox refuses to start if `TOKEN_ENCRYPTION_KEY` is missing or invalid (must be a base64-encoded 32-byte / 256-bit key, e.g. from `openssl rand -base64 32`).
- Store `TOKEN_ENCRYPTION_KEY` in your secret manager, `.env`, or Kubernetes Secret—**never** inside `/backups`.

### Rotating `TOKEN_ENCRYPTION_KEY`

Use the built-in `photounbox rotate-key` CLI command to atomically re-encrypt every connected account's refresh token under a new key **without forcing anyone to re-authorize via OAuth**:

1. **Stop PhotoUnbox** so no background sync is active during rotation:
   ```bash
   docker compose stop photounbox
   ```
2. **Generate a new 32-byte key** (`openssl rand -base64 32`) and preview the rotation with `--dry-run` (by default `rotate-key` reads the current key from `TOKEN_ENCRYPTION_KEY` / `TOKEN_ENCRYPTION_KEY_FILE`, and reads the new key from `NEW_TOKEN_ENCRYPTION_KEY`, `NEW_TOKEN_ENCRYPTION_KEY_FILE`, or `--new-key-file` so keys stay out of shell history):
   ```bash
   NEW_KEY=$(openssl rand -base64 32)
   docker compose run --rm -e NEW_TOKEN_ENCRYPTION_KEY="$NEW_KEY" photounbox rotate-key --dry-run
   ```
3. **Run the live rotation** (automatically saves an integrity-verified `pre-rotate-sync-*.db` safety backup in `/backups` first and updates all rows in a single atomic transaction):
   ```bash
   docker compose run --rm -e NEW_TOKEN_ENCRYPTION_KEY="$NEW_KEY" photounbox rotate-key
   ```
4. **Update `TOKEN_ENCRYPTION_KEY`** (or your `TOKEN_ENCRYPTION_KEY_FILE` secret) in `.env` / Compose / Komodo to the new key and start PhotoUnbox:
   ```bash
   docker compose up -d photounbox
   ```

::: tip Rotating without the old key (or recovering from a lost key)
If you ever lose the old key (or swap `TOKEN_ENCRYPTION_KEY` directly without running `rotate-key`), PhotoUnbox still starts cleanly: affected accounts display a **Needs Re-auth** badge in the Web UI and recover immediately when you click **Reconnect**.
:::

## Built-In Google OIDC Web UI Login (Optional)

To protect the Web UI and `/api/*` endpoints without deploying external forward-auth middleware, set `AUTH_ALLOWED_EMAILS` to a comma-separated allowlist of Google email addresses:

```dotenv
AUTH_ALLOWED_EMAILS=alice@example.com,bob@example.com
AUTH_SESSION_TTL_HOURS=168
```

- Reuses your existing `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, and `<BASE_URL>/oauth/callback` redirect URI—**no extra Google Cloud Console configuration needed**.
- Issues signed `HttpOnly` session cookies (`AUTH_SESSION_TTL_HOURS` defaults to `168` hours / 7 days), binds OIDC sign-in callbacks to a short-lived `HttpOnly` browser cookie to prevent login CSRF, and ties Drive account-connect callbacks to the signed-in user session.
- Supports instant per-user server-side session revocation via **Sign out everywhere** (`POST /auth/logout-all`), which increments that user's revocation counter in `/data/.session_epochs.json` (`0600`) and immediately invalidates all of their previously issued session cookies across browsers and devices without signing out other users.
- Emits structured `AUDIT` log entries (recording `actor=<email>` or `anonymous`, `action`, and target details) in container logs for destructive Web UI actions including account deletion, batch resets, backup deletion, run deletion, library/dupe purges, and global sign-out.
- Uses `AUTH_SESSION_SECRET` for HMAC signing; if left unset, a cryptographically random secret is automatically generated and persisted at `/data/.session_secret`.
- Displays the signed-in user's Google profile avatar, name, and Sign Out menu in the Web UI top bar.
- Leave `AUTH_ALLOWED_EMAILS` empty to allow open access on a trusted private LAN or behind your own reverse-proxy authentication.
- Interactive API docs (`/docs`, `/redoc`, `/openapi.json`) are automatically protected by the same OIDC session check whenever `AUTH_ALLOWED_EMAILS` is configured.

::: info Why Google OIDC? (Generic OIDC Roadmap)
Because fetching Takeout archives from Google Drive already requires a Google Cloud OAuth 2.0 client (`GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET`), built-in login uses Google OIDC directly with zero additional identity-provider configuration. Generic OIDC discovery (for Authentik, Authelia, Pocket ID, or Keycloak) may be added in a future release; in the meantime, leave `AUTH_ALLOWED_EMAILS` empty if you prefer protecting PhotoUnbox with your own reverse-proxy authentication layer.
:::

## CSRF Protection & Security Headers

PhotoUnbox applies defense-in-depth HTTP hardening on all Web UI and API responses:

- **Cross-origin CSRF protection:** Mutating requests (`POST`, `PUT`, `PATCH`, `DELETE`) on `/api/*` and `/auth/*` validate `Sec-Fetch-Site` (blocking `cross-site` and sibling-subdomain `same-site` requests) as well as `Origin` / `Referer` against `BASE_URL` and the request host. Sign-out is `POST /auth/logout` only.
- **Security response headers:** Every response sets `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: same-origin`, `Permissions-Policy`, and a route-appropriate `Content-Security-Policy` (including a strict `default-src 'none'` media policy on `/api/media/file/*` and `/api/media/thumb/*`), plus `Strict-Transport-Security` whenever `BASE_URL` uses `https://`.

::: warning Reverse Proxy & HTTPS
When using built-in OIDC login behind a reverse proxy (Traefik, Caddy, Nginx, Cloudflare Tunnel, etc.), set `BASE_URL` to your external `https://...` URL so OAuth callbacks and secure session cookies match the browser origin.
:::

## Hardened Non-Root Container & Supply Chain

- Built on **Chainguard Wolfi** with a pip-free Python runtime (no `pip`, `setuptools`, `ffmpeg`, or extra package managers in the production image).
- Runs as non-root `1000:1000` by default (overridable via Docker `user: "<uid>:<gid>"`) and supports `read_only: true`, `tmpfs: /tmp:noexec,nosuid`, `cap_drop: [ALL]`, and `security_opt: [no-new-privileges:true]`.
- Supports `*_FILE` secret loading (`TOKEN_ENCRYPTION_KEY_FILE`, `GOOGLE_CLIENT_SECRET_FILE`, `AUTH_SESSION_SECRET_FILE`, `NTFY_TOKEN_FILE`, `WEBHOOK_URL_FILE`, `WEBHOOK_TOKEN_FILE`) for Docker Secrets and Kubernetes mounted Secret volumes.
- Sets `0600` permissions (best-effort on POSIX filesystems) on `/data/sync.db`, WAL/SHM sidecars, `.session_secret`, `.session_epochs.json`, `.alert_state.json`, and `/backups/*.db`.
- Weekly automated base-image rebuilds refresh Wolfi security updates for `:latest`, pinned latest minor/patch tags, and `:edge`, with CI gating on fixable HIGH/CRITICAL Trivy CVEs and publishing SPDX SBOM + SLSA build provenance attestations (`gh attestation verify oci://ghcr.io/joshshannon/photounbox:latest --owner joshshannon`).
