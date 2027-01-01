# Local Development & Testing

Develop and visually test the Python backend, Vue 3 + Vuetify 4 frontend, and VitePress documentation site entirely with Docker—zero host Node or Python installation required.

## Backend & Frontend Dev Servers

Start the local FastAPI backend (`:8000`) and Vite HMR frontend (`:5173`) with automatically seeded demo data:

```bash
docker compose -f docker-compose.dev.yml up -d --build backend frontend
```

Open `http://localhost:5173` in your browser. Changes in `src/` and `frontend/src/` reload automatically.

### Reset Seeded Demo Data

```bash
docker compose -f docker-compose.dev.yml exec backend python /app/scripts/seed_dev_data.py --reset
```

## Playwright E2E & Visual Screenshots

Run the Playwright E2E suite (which also captures Light/Dark verification screenshots into `frontend/screenshots/`):

```bash
docker compose -f docker-compose.dev.yml --profile test run --rm playwright
```

## Python `pytest` Suite

Build and run the dedicated multi-stage test target in the `Dockerfile`:

```bash
docker build --target test -t photounbox:test .
docker run --rm -v "$(pwd)/tests:/app/tests:ro" photounbox:test
```

## Previewing Documentation Locally

Preview this VitePress documentation site locally on `http://localhost:5174/photounbox/` using Docker:

```bash
docker compose -f docker-compose.dev.yml --profile docs up docs
```

Or run a one-off production docs build check:

```bash
docker compose -f docker-compose.dev.yml --profile docs run --rm docs sh -c "npm ci && npm run docs:build"
```
