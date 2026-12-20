# Cloud Computing Final Project

> Configuration, platform code, multi-tenant web application, and verified evidence for a five-laptop cloud provider built on `vdc-cluster`.

## Overview

This repository contains the configuration, automation, application code, and evidence for a four-layer cloud built on five laptops with the `vdc-cluster` kit:

- **IaaS & CaaS Provider (`provider/`):** One fixed hub host (`<lab-pc>`) and four pullable worker laptops (`<laptop-2..5>`) connected over an isolated L2 underlay (MTU `1500`, Geneve overlay MTU `1450`). Customers sign in to the Web Portal (`:8080`) or Cloud API (`:36100`), launch VMs and containers, reach them from campus, and view metered invoices.
- **Platform as a Service (`paas/`):** Runs inside a regular `paas` tenant using only the Cloud and Container Service APIs. Provides a CLI/HTTP API (`deploy`, `scale`, `logs`, `env`, `heal`, `delete`, `list`), a per-app NGINX router, request-rate autoscaling with auto-healing, declarative IaC (`vdc.py` + Ansible), and an infrastructure CI/CD pipeline.
- **Multi-Tenant SaaS (`saas/`):** *Note App*, a stateless multi-tenant notes web application backed by Supabase PostgreSQL, deployed exclusively through the PaaS CLI via an application CI/CD pipeline. Service stays available and recovers automatically when a worker laptop is unplugged.

## Prerequisites & Setup

Each layer builds cleanly on the layer below it using only its public APIs. Run the provider steps on `<lab-pc>` (the fixed hub host), and all PaaS/SaaS steps from `<campus-pc>` (outside the cluster):

1. **Cluster & Provider (`<lab-pc>` and `<laptop-2..5>`):**
   - Apply the configuration changes in [provider/cluster.conf.changes](provider/cluster.conf.changes) to your `vdc-cluster` kit (do not patch kit binaries).
   - Install the custom placement policy so tenant guests spread across laptops first: `sudo ./cluster.sh sched install provider/scheduler/spreadok.sh`.
   - Install persistent CaaS (`vdc-containers`) and Web Portal (`vdc-portal`) systemd services: `sudo provider/catalog/install_catalog_services.sh <cloud2023-dir> http://<lab-pc>:36100`.
   - Sync VM flavors with [provider/pricing.json](provider/pricing.json) and verify catalog alignment: `python3 provider/catalog/manage_catalog.py sync-flavors && python3 provider/catalog/manage_catalog.py check`.
   - Install the continuous billing meter service (`vdc-meter`): `sudo provider/meter/install_meter.sh <cloud2023-dir>/vdc-portal`.
   - See [provider/runbook.md](provider/runbook.md) for adding/removing laptops, tenant onboarding, reboot checklists, and laptop-pull recovery.
2. **PaaS Control Plane & CI Runner (`<campus-pc>`):**
   - Provision `paasctrl` declaratively from an empty `paas` tenant (idempotent on rerun) with `./paas/iac/bootstrap.sh` — full instructions in [paas/README.md](paas/README.md).
   - Set up the self-hosted GitHub Actions runner outside the cluster with `./paas/runner/setup_runner.sh`.
3. **SaaS Deployment (`<campus-pc>` / CI):**
   - Deploy *Note App* strictly through the PaaS CLI via `saas/deploy.py` or `.github/workflows/saas.yml` — full API and deployment guide in [saas/README.md](saas/README.md).

## Usage & Testing

Run the full offline lint and unit test suite from the repository root (no live cluster required):

```bash
python3 saas/lint.py                                        # checks required SaaS files & blocks hardcoded credentials
python3 -m unittest discover -s provider -p "test_*.py" -v  # provider catalog & DC operations unit tests
python3 -m unittest discover -s paas -p "test_*.py" -v      # PaaS CLI, API, router, heal & autoscaler unit tests
python3 -m unittest discover -s saas -p "test_*.py" -v      # Note App auth, PostgreSQL/SQLite & isolation tests
```

Run live cluster checks or step-by-step demo scripts from `<campus-pc>`:

```bash
# Customer-only acceptance check (logs in via Portal as a regular customer and verifies VM/container/invoice)
PORTAL=http://<lab-pc>:8080 CUST_USER=<user> CUST_PASS='<pass>' \
  python3 provider/tests/acceptance_check.py --mask <lab-pc>

# PaaS CLI & HTTP API verification (exercises deploy, list, env, rolling update, logs, scale, and delete)
PAAS_URL=http://<lab-pc>:47001 PAAS_TOKEN='<token>' \
  python3 paas/tests/verify_paas_d3.py --mask-host

# Live demo helpers (see script/README.md for required env vars and Browser + Terminal walkthrough)
./script/00-preflight.sh
```

## Repository Layout

| Path | Contents |
|---|---|
| `provider/` | `cluster.conf.changes`, service catalog (`service_catalog.md`, `catalog.json`), pricing (`pricing.json`), placement policy (`placement.md`, `scheduler/`), metering (`meter/`), catalog/ops tools (`catalog/`, `ops/`), `runbook.md`, `team-log.md`, and `tests/` |
| `paas/` | PaaS CLI/API (`paas.py`, `server.py`), NGINX router & autoscaler (`router.py`, `autoscaler.py`, `plot_scaling.py`), declarative IaC (`iac/`), runner installer (`runner/`), `pipeline.yml`, `README.md`, and `tests/` |
| `saas/` | Multi-tenant *Note App* (`app.py`, `store.py`, `ui.html`, `Dockerfile`), PaaS deploy script (`deploy.py`), linter (`lint.py`), `pipeline.yml`, `README.md`, and `tests/` |
| `.github/workflows/` | Active GitHub Actions pipelines (`infra.yml`, `saas.yml`) matching `paas/pipeline.yml` and `saas/pipeline.yml` |
| `evidence/` | Verified physical-cluster evidence images (`screenshots/` and `graphs/d4-scaling-petruk.svg`) |
| `script/` | Minimal plain-English shell scripts and demo guide ([script/README.md](script/README.md)) |
| `report.pdf` | Final project report |

## Maintainers

| Name | Student ID | Part 1 Role | Part 2 Scope |
|---|---|---|---|
| Muhammad Nabil Afrizal Rahmadani | `5025231014` | DC Operations | PaaS IaC & CI/CD |
| Naswan Nashir Ramadhan | `5025231246` | Network & Access | PaaS Router & Autoscaling |
| Filbert Hainsly Martin | `5025231256` | Service Catalog | Multi-Tenant SaaS (*Note App*) |
| Nathanael Valen Susilo | `5025231099` | Metering & Billing | Metering for PaaS & SaaS |
| Basten Andika Salim | `5025231132` | Capacity & Placement | PaaS Deploy API/CLI |
