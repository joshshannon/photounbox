# Authentication & Security

PhotoUnbox is hardened for self-hosted deployments with non-root execution, encrypted OAuth refresh tokens, and optional native Google OIDC authentication.

## AES-256-GCM Refresh Token Encryption

Every connected Google account's OAuth 2.0 refresh token is encrypted at rest in `/data/sync.db` (and therefore also in `/backups/*.db`) using **AES-256-GCM** with per-account Associated Data, keyed by `TOKEN_ENCRYPTION_KEY`.

- Short-lived OAuth access tokens are kept **strictly in memory** and never written to disk.
- PhotoUnbox refuses to start if `TOKEN_ENCRYPTION_KEY` is missing or invalid (must be a base64-encoded 32-byte / 256-bit key, e.g. from `openssl rand -base64 32`).
- Store `TOKEN_ENCRYPTION_KEY` in your secret manager, `.env`, or Kubernetes Secret—**never** inside `/backups`.

### Rotating `TOKEN_ENCRYPTION_KEY`

If you rotate `TOKEN_ENCRYPTION_KEY` (or migrate from an older unencrypted database):
1. Update `TOKEN_ENCRYPTION_KEY` in your container environment and restart PhotoUnbox.
2. Connected accounts automatically display a **Needs Re-auth** badge in the Web UI.
3. Click **Reconnect** on each account to authorize once and persist a newly encrypted refresh token.

## Built-In Google OIDC Web UI Login (Optional)

To protect the Web UI and `/api/*` endpoints without deploying external forward-auth middleware, set `AUTH_ALLOWED_EMAILS` to a comma-separated allowlist of Google email addresses:

```dotenv
AUTH_ALLOWED_EMAILS=alice@example.com,bob@example.com
AUTH_SESSION_TTL_HOURS=168
```

- Reuses your existing `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, and `<BASE_URL>/oauth/callback` redirect URI—**no extra Google Cloud Console configuration needed**.
- Issues signed `HttpOnly` session cookies (`AUTH_SESSION_TTL_HOURS` defaults to `168` hours / 7 days).
- Uses `AUTH_SESSION_SECRET` for HMAC signing; if left unset, a cryptographically random secret is automatically generated and persisted at `/data/.session_secret`.
- Displays the signed-in user's Google profile avatar, name, and Sign Out menu in the Web UI top bar.
- Leave `AUTH_ALLOWED_EMAILS` empty to allow open access on a trusted private LAN or behind your own reverse-proxy authentication.

::: warning Reverse Proxy & HTTPS
When using built-in OIDC login behind a reverse proxy (Traefik, Caddy, Nginx, Cloudflare Tunnel, etc.), set `BASE_URL` to your external `https://...` URL so OAuth callbacks and secure session cookies match the browser origin.
:::

## Hardened Non-Root Container

- Built on **Chainguard Wolfi** with a pip-free Python runtime (no `pip`, `setuptools`, `ffmpeg`, or extra package managers in the production image).
- Runs as non-root `1000:1000` by default (overridable via Docker `user: "<uid>:<gid>"`).
- Weekly automated base-image rebuilds refresh Wolfi security updates for `:latest`, pinned latest minor/patch tags, and `:edge`.
