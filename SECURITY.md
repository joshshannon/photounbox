# Security Policy

## Supported Versions

Security updates (including weekly Chainguard Wolfi base-image rebuilds and Trivy CVE gates) are provided for the latest stable release series:

| Version | Supported |
|---|---|
| `1.x` (latest stable) | Yes |
| `0.x` (pre-1.0) | No |

## Reporting a Vulnerability

Please **do not** open a public GitHub issue for security vulnerabilities.

Instead, report vulnerabilities privately via **[GitHub Private Vulnerability Reporting](https://github.com/joshshannon/photounbox/security/advisories/new)**.

When reporting an issue, please include:
- A clear description of the vulnerability and potential impact
- Steps to reproduce or a minimal proof of concept
- Affected PhotoUnbox version / container digest and deployment configuration (e.g., OIDC enabled, reverse proxy setup)

We aim to acknowledge reports within **72 hours** and coordinate disclosure once a fix is ready and published.

## Hardening & Supply-Chain Verification

For deployment hardening recommendations—including `TOKEN_ENCRYPTION_KEY` rotation, least-privilege Google Drive OAuth scopes, built-in Google OIDC login, `*_FILE` secret mounts, non-root/read-only container execution, and verifying GHCR Sigstore build provenance attestations—see the [Authentication & Security](https://joshshannon.github.io/photounbox/features/authentication) and [Deploy Container](https://joshshannon.github.io/photounbox/guide/deployment) documentation.
