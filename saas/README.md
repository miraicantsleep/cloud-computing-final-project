# CloudNotes — Multi-Tenant Notes SaaS (Part 2)

A multi-tenant notes web application built with the Python 3.12 standard library, deployed strictly through the team's PaaS CLI (`paas/paas.py`).

## 1. Architecture & Multi-Tenancy

- **Self-service customer sign-up & auth:** Customers register at `POST /api/signup` or through the web UI (`/`). Passwords are stored using salted `scrypt`, and sessions use stateless HMAC-SHA256 tokens (`Bearer` header or `HttpOnly` cookie) so any replica (`saas-1`, `saas-2`, ...) validates requests independently.
- **Strict per-customer isolation:** Every database read/write/delete filters on `customer = claims["customer"]`. Attempting to read, edit, or delete another customer's note returns `404`.
- **Shared store mode (`SAAS_ROLE=store` / `SAAS_STORE_URL`):** Replicas can run statelessly against an internal store container (`SAAS_STORE_URL=http://<store-ip>:<port>`) or locally with SQLite WAL (`SAAS_DB_PATH`).
- **Metering contract (`provider/meter/app_usage.py`):** Every authenticated response emits `X-Customer: <customer_slug>`; unauthenticated `/health` and `/` omit it so the PaaS NGINX router logs `paas <msec> <status> <customer>` (`-` when absent).

## 2. API Endpoints

| Method & Path | Auth | Behavior |
|---|---|---|
| `GET /health` | None | Returns `{"status": "ok", "app": "cloudnotes", "version": ..., "replica": ...}` |
| `GET /` | Optional | Single-page CloudNotes UI (shows live version, serving replica, and workspace) |
| `POST /api/signup` | None | Creates workspace `{customer, password}`, returns `201` + `token` + `X-Customer` |
| `POST /api/login` | None | Authenticates workspace, returns `200` + `token` + `X-Customer` |
| `POST /api/logout` | Optional | Clears session cookie |
| `GET /api/me` | Required | Caller profile, note count, version, replica |
| `GET /api/notes` | Required | Lists only the caller customer's notes |
| `POST /api/notes` | Required | Creates a note (`201`) owned by the caller customer |
| `GET / PUT / DELETE /api/notes/<id>` | Required | Operates on a note only if `customer` matches (`404` otherwise) |

## 3. Local Lint, Tests & Docker

```bash
python3 saas/lint.py
python3 -m unittest discover -s saas -p "test_*.py" -v
docker build --build-arg APP_VERSION=dev -t cloudnotes-saas:dev saas
```

## 4. Deploy via PaaS CLI (`Rule 2` compliant)

`saas/deploy.py` deploys strictly through `paas/paas.py` (never `hubctl`, `docker` on hosts, Cloud API, or `vdc-containers` directly). App names have no hyphens (`saas` for production, `saasstaging` for staging) to satisfy `paas.py` and `app_usage.py`.

```bash
export VDC_API=http://<lab-pc>:36100
export VDC_USER=<tenant-user>
export VDC_PASS='<password>'

python3 saas/deploy.py deploy saas ghcr.io/<owner>/cloudnotes-saas:latest \
  --replicas 2 --port 80 --smoke --e2e-isolation
```

## 5. CI/CD Application Pipeline

See [pipeline.yml](pipeline.yml) and [../.github/workflows/saas.yml](../.github/workflows/saas.yml):
1. `test`: `saas/lint.py` + `unittest` (stops pipeline on failure).
2. `build_and_push`: builds `saas/Dockerfile`, tags with commit SHA, pushes to GHCR.
3. `deploy_staging`: deploys `saasstaging` and runs multi-tenant isolation smoke test.
4. `deploy_production`: deploys `saas` (`--replicas 2`) with automatic rollback on smoke failure.
