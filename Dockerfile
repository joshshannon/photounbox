# Stage 1: Build Vue 3 + Vite + Vuetify 4 (Material Design 3) SPA
FROM node:26-slim AS frontend-builder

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

COPY pyproject.toml README.md* ./
COPY src/ ./src/
COPY --from=frontend-builder /frontend/dist /app/frontend_dist

RUN pip install --upgrade pip \
    && pip install .

# Standard mount points (accounts & OAuth tokens live in /data/sync.db)
RUN mkdir -p /data /staging /photos /dupes_review

EXPOSE 8080

ENTRYPOINT ["photounbox"]
CMD ["daemon"]
