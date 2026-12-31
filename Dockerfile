# Stage 1: Build Vue 3 + Vite + Vuetify 4 (Material Design 3) SPA once on native build host
FROM --platform=$BUILDPLATFORM node:26-slim AS frontend-builder

WORKDIR /frontend

COPY frontend/package.json frontend/package-lock.json* ./
RUN if [ -f package-lock.json ]; then npm ci; else npm install; fi

COPY frontend/ ./
RUN npm run build

# Stage 2: Build isolated Python 3.15 virtualenv on Chainguard Wolfi (glibc -> manylinux wheels)
FROM cgr.dev/chainguard/wolfi-base:latest AS python-builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

RUN apk add --no-cache \
        python-3.15-base \
        py3.15-pip

WORKDIR /build

# Create a pip-free virtualenv so package managers never ship in the production runtime
RUN python3.15 -m venv --without-pip /opt/venv

# Install third-party Python dependencies in a cached layer before copying app source
COPY pyproject.toml ./
RUN python3.15 -c "import pathlib, tomllib; deps = tomllib.loads(pathlib.Path('pyproject.toml').read_text())['project']['dependencies']; pathlib.Path('/tmp/requirements.txt').write_text('\n'.join(deps) + '\n')" \
    && python3.15 -m pip --python /opt/venv/bin/python install --no-cache-dir -r /tmp/requirements.txt \
    && rm -f /tmp/requirements.txt

# Build and install photounbox wheel into /opt/venv (no setuptools/pip left in /opt/venv)
COPY README.md* LICENSE* ./
COPY src/ ./src/
RUN python3.15 -m pip wheel --no-deps --no-build-isolation --wheel-dir /tmp/dist . \
    && python3.15 -m pip --python /opt/venv/bin/python install --no-cache-dir --no-deps /tmp/dist/photounbox-*.whl \
    && rm -rf /tmp/dist

# Stage 3: Minimal hardened Wolfi runtime (no pip, setuptools, ffmpeg, or redundant libheif1)
FROM cgr.dev/chainguard/wolfi-base:latest AS runtime-base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/tmp \
    PATH="/opt/venv/bin:${PATH}" \
    FRONTEND_DIST_DIR=/app/frontend_dist

RUN apk upgrade --no-cache \
    && apk add --no-cache \
        ca-certificates-bundle \
        exiftool \
        python-3.15-base \
        tzdata

WORKDIR /app

COPY --from=python-builder /opt/venv /opt/venv
COPY --from=frontend-builder /frontend/dist /app/frontend_dist
COPY --chmod=755 docker/entrypoint.sh /usr/local/bin/docker-entrypoint.sh

# Default non-root user (UID/GID 1000) and standard mount points
# (accounts & OAuth tokens live in /data/sync.db)
RUN (grep -q ':1000:' /etc/group || echo 'photounbox:x:1000:' >> /etc/group) \
    && (grep -q ':1000:' /etc/passwd || echo 'photounbox:x:1000:1000:PhotoUnbox:/tmp:/sbin/nologin' >> /etc/passwd) \
    && mkdir -p /data /staging /photos /dupes_review /backups \
    && chown 1000:1000 /data /staging /photos /dupes_review /backups

LABEL org.opencontainers.image.title="PhotoUnbox" \
      org.opencontainers.image.description="Unbox, merge, deduplicate, and browse Google Photos Takeout archives" \
      org.opencontainers.image.url="https://github.com/joshshannon/photounbox" \
      org.opencontainers.image.source="https://github.com/joshshannon/photounbox" \
      org.opencontainers.image.documentation="https://github.com/joshshannon/photounbox#readme" \
      org.opencontainers.image.licenses="MIT"

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD ["python", "-c", "import os, urllib.request; port = os.environ.get('WEB_PORT', '8080'); urllib.request.urlopen(f'http://127.0.0.1:{port}/healthz', timeout=4)"]

ENTRYPOINT ["/usr/local/bin/docker-entrypoint.sh"]
CMD ["photounbox", "daemon"]

# Stage 4: Dedicated CI test target (only built when `--target test` is requested)
FROM runtime-base AS test

COPY pyproject.toml /tmp/pyproject.toml
RUN apk add --no-cache py3.15-pip \
    && /usr/bin/python3.15 -c "import pathlib, tomllib; deps = tomllib.loads(pathlib.Path('/tmp/pyproject.toml').read_text())['project']['optional-dependencies']['dev']; pathlib.Path('/tmp/dev-requirements.txt').write_text('\n'.join(deps) + '\n')" \
    && /usr/bin/python3.15 -m pip --python /opt/venv/bin/python install --no-cache-dir -r /tmp/dev-requirements.txt \
    && rm -f /tmp/pyproject.toml /tmp/dev-requirements.txt

ENTRYPOINT ["pytest"]
CMD ["-v", "/app/tests"]

# Stage 5: Default final production target (non-root UID/GID 1000; skips test stage)
FROM runtime-base AS runtime

USER 1000:1000
