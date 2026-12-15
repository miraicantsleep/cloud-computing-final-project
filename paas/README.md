# PaaS Usage Guide

How to deploy the PaaS server, use the CLI / HTTP API, and run the infrastructure pipeline.

---

## 1. Set Up the PaaS Server (IaC)

Run this from the campus PC (`vdc-campus`) or controller machine to provision the `paasctrl` VM, start the `vdc-paas` service, and book its campus port:

```bash
# One-time: install the required Ansible collection
ansible-galaxy collection install -r paas/iac/requirements.yml

export VDC_API=http://<lab-pc>:36100
export VDC_USER=<paas-tenant-user>
export VDC_PASS='<password>'
export PAAS_TOKEN='<paas-bearer-token>'
export IAC_LAB=/path/to/cloud2023/iac-lab

# Build (or rebuild) from an empty tenant:
./paas/iac/bootstrap.sh
```

Running `./paas/iac/bootstrap.sh` a second time makes no changes (`changed=0`). At the end of the run, Ansible prints the PaaS API campus address (`http://<lab-pc>:470xx`).

Or run each step manually:
```bash
python3 "$IAC_LAB/vdc.py" plan  -f paas/iac/tenant.yaml
python3 "$IAC_LAB/vdc.py" apply -f paas/iac/tenant.yaml -y
python3 "$IAC_LAB/inventory.py" paas/iac/hosts.yml
ansible-playbook -i paas/iac/hosts.yml paas/iac/site.yml
```

To run the server manually without Ansible:
```bash
VDC_API=http://<lab-pc>:36100 VDC_USER=<user> VDC_PASS='<pass>' PAAS_TOKEN='<token>' \
  python3 paas/server.py --bind 0.0.0.0 --port 8095
```

---

## 2. Use the CLI (`paas/paas.py`)

Point the CLI at the PaaS server:
```bash
export PAAS_URL=http://<lab-pc>:470xx
export PAAS_TOKEN='<paas-bearer-token>'
```

*(If `PAAS_URL` is not set, `paas.py` falls back to `VDC_API`, `VDC_USER`, and `VDC_PASS`.)*

### Commands

```bash
# Deploy a new app (or rolling-update an existing app without downtime)
python3 paas/paas.py deploy myapp nginx:alpine --replicas 2 --port 80
python3 paas/paas.py deploy myapp nginx:alpine --replicas 2 --port 80 --env MODE=prod --env DEBUG=0
python3 paas/paas.py deploy demo --demo --replicas 2

# List apps and their campus URLs
python3 paas/paas.py list

# Scale replicas up or down
python3 paas/paas.py scale myapp 3
python3 paas/paas.py scale myapp 1 --scale-down-hosts

# View logs
python3 paas/paas.py logs myapp --tail 50
python3 paas/paas.py logs myapp --replica 1
python3 paas/paas.py logs myapp --router

# View or update environment variables (triggers a rolling update)
python3 paas/paas.py env myapp
python3 paas/paas.py env myapp LOG_LEVEL=debug --unset DEBUG

# Replace dead replicas/router after a host failure
python3 paas/paas.py heal myapp

# Delete an app
python3 paas/paas.py delete myapp
```

App names must be lowercase letters and digits only, starting with a letter, max 24 characters (no hyphens).

---

## 3. Use the HTTP API (`curl`)

All endpoints except `GET /health` require `Authorization: Bearer <PAAS_TOKEN>` (when `PAAS_TOKEN` is set).

| Method & Path | Body / Query | Action |
|---|---|---|
| `GET /health` | — | Health check |
| `GET /apps` | — | List apps and campus URLs |
| `POST /apps/<app>/deploy` | `{"image": "...", "replicas": 2, "port": 80, "env": {}}` | Deploy or rolling-update |
| `POST /apps/<app>/scale` | `{"replicas": 3, "scale_down_hosts": false}` | Scale replicas |
| `GET /apps/<app>/logs` | `?tail=100[&replica=1 \| &router=1]` | Fetch logs |
| `GET /apps/<app>/env` | — | Show env vars |
| `POST /apps/<app>/env` | `{"set": {"K": "V"}, "unset": ["OLD"]}` | Update/unset env vars |
| `POST /apps/<app>/heal` | `{}` | Recover after host loss |
| `DELETE /apps/<app>` | — | Delete app |

Example:
```bash
curl -X POST "$PAAS_URL/apps/myapp/deploy" \
  -H "Authorization: Bearer $PAAS_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"image": "nginx:alpine", "replicas": 2, "port": 80}'
```

---

## 4. Self-Hosted Runner & CI/CD Pipelines

Both pipelines run on a self-hosted GitHub Actions runner (`[self-hosted, vdc]`) on `<campus-pc>` (outside the cluster, so pulling a spoke laptop never interrupts CI/CD).

### Runner Setup (`<campus-pc>`)
```bash
# Requires Docker, ansible-core, python3-yaml, python3-requests, curl, and cloud2023/iac-lab
REPO_URL=https://github.com/<owner>/<repo> \
RUNNER_TOKEN=<short-lived-token> \
IAC_LAB_SRC=/path/to/cloud2023/iac-lab \
  ./paas/runner/setup_runner.sh
```

### Repository Secrets & Variables
Use a dedicated tenant account (`paas-ci` in tenant `paas`) for CI/CD so pipelines authenticate cleanly on every run:
* **Secrets:** `VDC_USER`, `VDC_PASS`, `PAAS_TOKEN`, `VDC_SSH_KEY`
* **Variables:** `VDC_API` (`http://<lab-pc>:36100`), `IAC_LAB` (`/opt/cloud2023/iac-lab`), `PAAS_URL` (`http://<lab-pc>:470xx`)

### Infrastructure Pipeline
Workflow: [../.github/workflows/infra.yml](../.github/workflows/infra.yml) (mirrored in [pipeline.yml](pipeline.yml)).
* **Pull Request:** runs unit tests, `ansible-playbook --syntax-check`, `vdc.py plan`, and `ansible-playbook site.yml --check --diff`, posting sanitized output directly to the PR comment and job summary (via `paas/iac/post_plan.py`).
* **Push to `main` (or `workflow_dispatch`):** runs `vdc.py apply`, `ansible-playbook site.yml`, and enforces idempotence (`vdc.py plan` shows no pending changes and a second Ansible run reports `changed=0`).

### Application Pipeline (SaaS)
Workflow: [../.github/workflows/saas.yml](../.github/workflows/saas.yml) — runs lint/unit tests, builds and pushes `ghcr.io/<owner>/cloudnotes-saas:<sha>`, deploys to `saasstaging` with multi-tenant isolation smoke tests, and rolls out `saas` with automatic rollback on smoke failure.

For auto-scaling and load testing, see [README-router-scaling.md](README-router-scaling.md).
