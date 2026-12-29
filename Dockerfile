# Stage 1: Build Vue 3 + Vite + Vuetify 4 (Material Design 3) SPA once on native build host
FROM --platform=$BUILDPLATFORM node:26-slim AS frontend-builder

WORKDIR /frontend

COPY frontend/package.json frontend/package-lock.json* ./
RUN if [ -f package-lock.json ]; then npm ci; else npm install; fi

COPY frontend/ ./
RUN npm run build

# Stage 2: Slim Python + ExifTool runtime serving API + compiled static SPA
FROM python:3.15-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    FRONTEND_DIST_DIR=/app/frontend_dist

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        libheif1 \
        libimage-exiftool-perl \
        tzdata \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Install third-party Python dependencies in a cached layer before copying app source/frontend
COPY pyproject.toml ./
RUN python -c "import pathlib, tomllib; deps = tomllib.loads(pathlib.Path('pyproject.toml').read_text())['project']['dependencies']; pathlib.Path('/tmp/requirements.txt').write_text('\n'.join(deps) + '\n')" \
    && pip install setuptools -r /tmp/requirements.txt \
    && rm -f /tmp/requirements.txt

# Install photounbox itself without re-resolving deps or creating a build-isolation venv
COPY README.md* ./
COPY src/ ./src/
RUN pip install --no-deps --no-build-isolation .

# Copy static SPA last so frontend-only edits never invalidate Python layers
COPY --from=frontend-builder /frontend/dist /app/frontend_dist

# Standard mount points (accounts & OAuth tokens live in /data/sync.db)
RUN mkdir -p /data /staging /photos /dupes_review /backups

LABEL org.opencontainers.image.title="PhotoUnbox" \
      org.opencontainers.image.description="Unbox, merge, deduplicate, and browse Google Photos Takeout archives" \
      org.opencontainers.image.url="https://github.com/joshshannon/photounbox" \
      org.opencontainers.image.source="https://github.com/joshshannon/photounbox" \
      org.opencontainers.image.documentation="https://github.com/joshshannon/photounbox#readme"

EXPOSE 8080

ENTRYPOINT ["photounbox"]
CMD ["daemon"]
