# Evidence: Multi-Tenant SaaS Application (`CloudNotes`) (D4)

**Date:** 2026-12-15  
**Role:** Part 2 — SaaS Application (`fib`)  
**Application:** `CloudNotes` (multi-tenant Notes SaaS, `saas/`)  
**Test environments:** Local unit tests (`python -m unittest`), plus live Docker multi-replica + NGINX router verification on `<campus-pc>`  
*(Real campus IP addresses and secrets are masked per project rules.)*

## Summary Matrix

| Check | Origin | Result | Details |
| :--- | :--- | :--- | :--- |
| Static lint (`saas/lint.py`) | Local & `<campus-pc>` | **PASS** | All Python files compile cleanly; no IP leaks or hardcoded keys |
| Unit & multi-replica tests (`saas/test_saas.py`) | Local & `<campus-pc>` | **PASS** | `7/7` tests `OK` (`/health`, UI, signup/login validation, CRUD, `X-Customer`, `404` isolation, shared store failover, `deploy.py` smoke) |
| Docker image build (`saas/Dockerfile`) | `<campus-pc>` | **PASS** | Built `cloudnotes-saas:verify` on `python:3.12-alpine` (`PORT=80`, `HEALTHCHECK` configured) |
| Smoke & isolation check via NGINX router (`saas/deploy.py smoke --e2e-isolation`) | `<campus-pc>` | **PASS** | `/health` `200`, `/` UI `200`, two temporary customers isolated (`404 verified`) |
| Multi-customer CRUD & replica distribution | `<campus-pc>` | **PASS** | `custalpha` and `custbeta` balanced across `['saas-1', 'saas-2']` (`X-Replica`) |
| Replica-loss failover (`docker stop saas-verify-1`) | `<campus-pc>` | **PASS** | `HTTP 200` on `saas-2`, zero data loss, cross-tenant `404` isolation intact |
| Metering log compatibility (`provider/meter/app_usage.py`) | `<campus-pc>` | **PASS** | `app_usage.count_new()` parsed `{'-': 2, 'custalpha': 14, 'custbeta': 10, 'smokea1fac28': 3, 'smokeb1fac28': 3}` from NGINX `paas` stdout logs |
| Application CI/CD pipeline (`.github/workflows/saas.yml`, `saas/pipeline.yml`) | Repo | **READY** | 4-job workflow (`test` → `build_and_push` → `deploy_staging` `saasstaging` → `deploy_production` `saas` with rollback) |

## Sanitized Outputs

### 1. Local Lint & Unit Tests
```text
$ python saas/lint.py
saas lint: OK

$ python -m unittest discover -s saas -p "test_*.py" -v
test_deploy_smoke_and_name_validation (test_saas.SaaSTests.test_deploy_smoke_and_name_validation) ... ok
test_health_and_ui (test_saas.SaaSTests.test_health_and_ui) ... ok
test_lint_passes (test_saas.SaaSTests.test_lint_passes) ... ok
test_multi_replica_shared_store_and_failover (test_saas.SaaSTests.test_multi_replica_shared_store_and_failover) ... ok
test_multi_tenant_isolation (test_saas.SaaSTests.test_multi_tenant_isolation) ... ok
test_notes_crud_and_x_customer (test_saas.SaaSTests.test_notes_crud_and_x_customer) ... ok
test_signup_login_and_validation (test_saas.SaaSTests.test_signup_login_and_validation) ... ok

Ran 7 tests in 6.428s

OK
```

### 2. Live Docker Multi-Replica, Failover & `app_usage.py` Metering Verification (`<campus-pc>`)
```text
1. Running lint & unit tests on vdc-campus...
saas lint: OK
unittest: OK
2. Building Docker image cloudnotes-saas:verify...
3. Starting store, 2 app replicas, and PaaS-style NGINX router...
4. Running deploy.py smoke --e2e-isolation through NGINX router...
smoke: {"health": {"status": "ok", "app": "cloudnotes", "version": "v1-verify", "replica": "saas-1"}, "ui": 200, "isolation": "404 verified", "customers": ["smokea1fac28", "smokeb1fac28"]}
5. Multi-customer CRUD & multi-replica distribution test...
replicas_observed_before_pull: ['saas-1', 'saas-2']
6. Simulating replica loss (docker stop saas-verify-1)...
failover_after_stop_saas-verify-1: HTTP 200 zero data loss, isolation 404 intact on saas-2
7. Parsing NGINX router logs with provider/meter/app_usage.py...
app_usage_counts: {'-': 2, 'custalpha': 14, 'custbeta': 10, 'smokea1fac28': 3, 'smokeb1fac28': 3} newest_msec: 1797312113.244
cleanup: complete
```

## Team Integration Remaining for Full D4 Pipeline Run
- Register the GitHub Actions self-hosted runner (`[self-hosted, vdc]`) on `<campus-pc>` and configure repository secrets (`VDC_USER`, `VDC_PASS`) and variable (`VDC_API=http://<lab-pc>:36100`).
- Merge the PaaS CLI / router updates (`paas-router-scaling` + deploy/rolling-update/env CLI) into `main` so pushes to `main` automatically build, push to GHCR, deploy to `saasstaging` and `saas`, and record live D4 pipeline runs (one passing commit and one stopped by a failing test).
