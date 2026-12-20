# Note App — Multi-Tenant Notes Application (SaaS)

A plain multi-tenant notes web application deployed strictly through the team's PaaS CLI (`paas/paas.py`).

## 1. Architecture & Multi-Tenancy

- **Self-service customer sign-up & auth:** Customers register at `POST /api/signup` or through the web UI (`/`). Passwords are stored using salted `scrypt`, and sessions use stateless HMAC-SHA256 tokens (`Bearer` header or `HttpOnly` cookie) so any replica (`saas-1`, `saas-2`, ...) validates requests independently.
- **Strict per-customer isolation:** Every database read/write/delete filters on `customer = claims["customer"]`. Attempting to read, edit, or delete another customer's note returns `404`.
- **Shared PostgreSQL database (Supabase):** Every replica connects directly to PostgreSQL via `SAAS_DATABASE_URL` (and optional `SAAS_DB_SCHEMA`, e.g. `staging` vs `public`). All replicas are stateless and share one database with zero synchronization issues across workers. Without `SAAS_DATABASE_URL`, the app falls back to `SAAS_STORE_URL` or local SQLite (`SAAS_DB_PATH`) for offline unit tests.
- **Metering contract (`provider/meter/app_usage.py`):** Every authenticated response emits `X-Customer: <customer_slug>`; unauthenticated `/health` and `/` omit it so the PaaS NGINX router logs `paas <msec> <status> <customer>` (`-` when absent).

## 2. API Reference

| Endpoint | Authentication | Description |
|---|---|---|
| `GET /health` | None | Returns `{"status": "ok", "app": "noteapp", "version": ..., "replica": ..., "store": "shared"\|"local", "db": "postgres"\|"sqlite"}` |
| `GET /` | Optional | Plain single-page Note App UI (shows live version, serving replica, and customer) |
| `POST /api/signup` | None | Creates account `{customer, password}`, returns `201` + `token` + `X-Customer` |
| `POST /api/login` | None | Authenticates customer, returns `200` + `token` + `X-Customer` |
| `POST /api/logout` | Optional | Clears session cookie |
| `GET /api/me` | Required | Caller profile, note count, version, replica |
| `GET /api/notes` | Required | Lists only the caller customer's notes |
| `POST /api/notes` | Required | Creates a note (`201`) owned by the caller customer |
| `GET / PUT / DELETE /api/notes/<id>` | Required | Operates on a note only if `customer` matches (`404` otherwise) |

## 3. Local Lint, Tests & Docker

```bash
python3 saas/lint.py
python3 -m unittest discover -s saas -p "test_*.py" -v
docker build --build-arg APP_VERSION=dev -t note-app:dev saas
```

## 4. Deployment via PaaS CLI

`saas/deploy.py` deploys strictly through `paas/paas.py` (never `hubctl`, `docker` on hosts, Cloud API, or `vdc-containers` directly). App names have no hyphens (`saas` for production, `saasstaging` for staging) to satisfy `paas.py` and `app_usage.py`.

```bash
export PAAS_URL=http://<lab-pc>:47001
export PAAS_TOKEN='<paas-bearer-token>'
export SAAS_SECRET='<hmac-secret>'
export SAAS_DATABASE_URL='<supabase-postgres-connection-string>'

python3 saas/deploy.py deploy saas ghcr.io/<owner>/cloudnotes-saas:latest \
  --db-schema public --replicas 2 --port 80 --smoke --e2e-isolation
```

## 5. CI/CD Application Pipeline

See [pipeline.yml](pipeline.yml) and [../.github/workflows/saas.yml](../.github/workflows/saas.yml):
1. `test`: `saas/lint.py` + `unittest` (stops pipeline on failure).
2. `build_and_push`: builds `saas/Dockerfile`, tags with commit SHA, pushes to GHCR.
3. `deploy_staging`: deploys `saasstaging` (`--db-schema staging`) and runs multi-tenant isolation smoke test.
4. `deploy_production`: deploys `saas` (`--db-schema public --replicas 2`) with automatic rollback on smoke failure.

Required GitHub Actions Secrets: `VDC_USER`, `VDC_PASS`, `PAAS_TOKEN`, `SAAS_SECRET`, `SAAS_DATABASE_URL`.
