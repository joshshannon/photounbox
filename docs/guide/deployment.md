# Deploy the Container

PhotoUnbox ships as a single hardened, non-root multi-arch (`linux/amd64`, `linux/arm64`) container image built on Chainguard Wolfi.

## Create Host Directories

Create the 5 persistent host directories (no `/config` directory is needed):

```bash
mkdir -p data staging photos dupes_review backups
```

See the [Volumes reference](/reference/configuration#volumes) for details on what each directory stores.

## Generate `TOKEN_ENCRYPTION_KEY`

PhotoUnbox encrypts all Google OAuth refresh tokens at rest inside `/data/sync.db` (and SQLite backups) using AES-256-GCM with per-account Associated Data. Generate a required 32-byte (256-bit) base64-encoded key:

```bash
openssl rand -base64 32
```

Alternatively, with Python:

```bash
python3 -c "import base64, secrets; print(base64.b64encode(secrets.token_bytes(32)).decode())"
```

::: warning Keep `TOKEN_ENCRYPTION_KEY` safe and separate from `/backups`
PhotoUnbox refuses to start if `TOKEN_ENCRYPTION_KEY` is missing or invalid. Store this key securely alongside your other secrets (not inside `/backups`) so SQLite database backups stay encrypted at rest.

If you ever rotate `TOKEN_ENCRYPTION_KEY`—or upgrade from an older unencrypted database—existing accounts automatically display a **Needs Re-auth** badge; simply click **Reconnect** on each account to re-authorize and store a newly encrypted refresh token.
:::

## Configure `.env` and Start with Docker Compose

Copy `.env.example` and configure at least `TOKEN_ENCRYPTION_KEY`, `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `BASE_URL`, and `TZ`:

```bash
cp .env.example .env
# Edit .env with your credentials and preferences
docker compose up -d
```

Here is a minimal `docker-compose.yml` using the prebuilt GHCR image:

```yaml
services:
  photounbox:
    image: ghcr.io/joshshannon/photounbox:latest
    container_name: photounbox
    restart: unless-stopped
    # Runs as UID/GID 1000:1000 by default; override for NAS setups if needed
    # user: "1000:1000"
    read_only: true
    tmpfs:
      - /tmp:noexec,nosuid,size=256m
    cap_drop:
      - ALL
    security_opt:
      - no-new-privileges:true
    ports:
      - "8080:8080"
    environment:
      TOKEN_ENCRYPTION_KEY: "${TOKEN_ENCRYPTION_KEY}"
      GOOGLE_CLIENT_ID: "${GOOGLE_CLIENT_ID}"
      GOOGLE_CLIENT_SECRET: "${GOOGLE_CLIENT_SECRET}"
      BASE_URL: "https://photounbox.example.com"
      TZ: "America/New_York"
      DRY_RUN: "true"
      DELETE_FROM_DRIVE: "false"
      # Optional: protect Web UI with built-in Sign in with Google
      # AUTH_ALLOWED_EMAILS: "alice@example.com,bob@example.com"
      # Optional: Ntfy push notifications (set NTFY_TOKEN for authenticated Ntfy servers)
      # NTFY_URL: "http://ntfy/photounbox"
      # NTFY_TOKEN: "${NTFY_TOKEN}"
    volumes:
      - ./data:/data
      - ./staging:/staging
      - ./photos:/photos
      - ./dupes_review:/dupes_review
      - ./backups:/backups
```

## Non-Root User & NAS Permissions

The container runs as non-root UID/GID `1000:1000` by default. Ensure the 5 mounted host directories are writable by that UID/GID, or set Docker's standard `user: "<uid>:<gid>"` override in `docker-compose.yml` for your NAS or host:

| Platform | Typical `user:` Override |
|---|---|
| Standard Linux host | `1000:1000` (default) |
| Unraid | `99:100` |
| Synology DSM | `1026:100` |
| TrueNAS SCALE | `568:568` |

## Container Image Tags

Multi-arch (`linux/amd64`, `linux/arm64`) images are published to `ghcr.io/joshshannon/photounbox`:

| Tag | Tracks | Notes |
|---|---|---|
| `:latest` | Latest stable `vX.Y.Z` release | Recommended for most deployments; automatically rebuilt weekly with fresh Chainguard Wolfi security updates. |
| `:0.4` / `:0.4.0` | Specific minor or patch release | Pin to a minor (`:0.4`) or exact (`:0.4.0`) release (`:1` is also published once `>=1.0.0`). Latest stable tags also receive weekly Wolfi base-image rebuilds. |
| `:edge` | `main` branch | Unreleased development builds (`:sha-<commit>` also available), automatically rebuilt weekly with fresh Wolfi packages. |

### Verifying Image Provenance & SBOM

Every published multi-arch image includes an embedded SPDX SBOM, SLSA BuildKit provenance, and a GitHub Sigstore build provenance attestation. Verify official images with the GitHub CLI:

```bash
gh attestation verify oci://ghcr.io/joshshannon/photounbox:latest --owner joshshannon
```

### Docker / Kubernetes Secret Files (`*_FILE`)

Instead of passing secrets as plain environment variables, you can mount secret files (for example via Docker Compose `secrets:` or Kubernetes Secret volumes) using the `*_FILE` suffix on any secret variable:

- `TOKEN_ENCRYPTION_KEY_FILE`
- `GOOGLE_CLIENT_SECRET_FILE`
- `AUTH_SESSION_SECRET_FILE`
- `NTFY_TOKEN_FILE`
- `WEBHOOK_URL_FILE`
- `WEBHOOK_TOKEN_FILE`

Set either `<NAME>` or `<NAME>_FILE`, not both (trailing newlines are stripped automatically, and mounted secret files must be readable by the container's UID/GID):

```yaml
services:
  photounbox:
    image: ghcr.io/joshshannon/photounbox:latest
    environment:
      TOKEN_ENCRYPTION_KEY_FILE: /run/secrets/token_encryption_key
      GOOGLE_CLIENT_SECRET_FILE: /run/secrets/google_client_secret
      GOOGLE_CLIENT_ID: your-client-id.apps.googleusercontent.com
      BASE_URL: https://photounbox.example.com
    secrets:
      - token_encryption_key
      - google_client_secret

secrets:
  token_encryption_key:
    file: ./secrets/token_encryption_key.txt
  google_client_secret:
    file: ./secrets/google_client_secret.txt
```

### Health & Readiness Probes (`/healthz`, `/readyz`)

PhotoUnbox exposes unauthenticated `GET /healthz` (used by the built-in Docker `HEALTHCHECK`) and `GET /readyz` (for Kubernetes `readinessProbe` / reverse-proxy health checks). Both endpoints verify SQLite readability (`/data/sync.db`) and write access across `/data`, `/staging`, `/photos`, `/dupes_review`, and `/backups`, returning `200 OK` when healthy or `503 Service Unavailable` with per-check status when the database or a mount is degraded.

::: tip Optional Built-In Google OIDC Login
Want to lock down the Web UI and `/api/*` endpoints? Set `AUTH_ALLOWED_EMAILS=alice@example.com,bob@example.com` to enable native **Sign in with Google** using your existing OAuth credentials—no external forward-auth proxy required. See [Authentication & Security](/features/authentication).
:::

Next: [Connect Accounts & Schedule Takeout](/guide/takeout-setup)
