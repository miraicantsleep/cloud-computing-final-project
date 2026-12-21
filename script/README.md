# Live Demo Scripts & Guide

Minimal shell helpers for the live demonstration run from `<campus-pc>` (`petruk`, outside the cluster). Every script prints a plain-English explanation of what it is running, what to expect, and when to switch to the Web Browser.

---

## 1. Before You Start (Terminals & Browser Tabs)

The demonstration uses **two machines** and **both the Web Browser and Terminal**:

- **On `<lab-pc>` (hub host — never unplugged):** keep 1 terminal open inside `~/cloud2023/vdc-cluster` to show `sudo ./cluster.sh hubctl nodes`, `sudo ./cluster.sh hubctl vms`, and `vdc_meter.py --report`.
- **On `<campus-pc>` (demo client outside the cluster):**
  - Open **4 browser tabs** beforehand:
    1. **Cloud API `/docs`:** `http://<lab-pc>:36100/docs`
    2. **Web Portal:** `http://<lab-pc>:8080/`
    3. **Note App (SaaS):** `http://<lab-pc>:47003/` (plus an **Incognito** window for Customer B)
    4. **GitHub Actions:** repository **Actions** tab
  - Open **2 terminal tabs** inside the repository root (Terminal 1 for main commands / autoscaler `watch`, Terminal 2 for load generation / health `probe`).

---

## 2. Environment Variables (`<campus-pc>`)

Export these once per terminal tab. Provider admin credentials (`PROVIDER_*`) are intentionally kept separate from the `paas` tenant account (`PAAS_VDC_*`) so PaaS/SaaS steps always authenticate strictly as a regular tenant:

| Variable | Purpose | Example |
|---|---|---|
| `VDC_API` | Cloud API endpoint published by `<lab-pc>` | `http://<lab-pc>:36100` |
| `VDC_PORTAL` | Self-service Web Portal URL | `http://<lab-pc>:8080` |
| `PAAS_URL` | PaaS HTTP API campus URL (`paasctrl`) | `http://<lab-pc>:47001` |
| `SAAS_URL` | Production *Note App* campus URL (`saas-router`) | `http://<lab-pc>:47003` |
| `PAAS_TOKEN` | Bearer token for authenticating to `PAAS_URL` | `<paas-bearer-token>` |
| `PROVIDER_USER` / `PROVIDER_PASS` | Cloud provider admin (used **only** by `01-provider.sh` and optional preflight catalog check) | `admin` / `<password>` |
| `PAAS_VDC_USER` / `PAAS_VDC_PASS` | Regular `paas` tenant account (used by `04-elasticity.sh watch` and `05-laptop-pull.sh heal --direct`) | `paasadmin` / `<password>` |

```bash
export VDC_API="http://<lab-pc>:36100"
export VDC_PORTAL="http://<lab-pc>:8080"
export PAAS_URL="http://<lab-pc>:47001"
export SAAS_URL="http://<lab-pc>:47003"
export PAAS_TOKEN="<paas-bearer-token>"

export PROVIDER_USER="admin"
export PROVIDER_PASS="<provider-admin-password>"

export PAAS_VDC_USER="paasadmin"
export PAAS_VDC_PASS="<paas-tenant-password>"
```

Run [00-preflight.sh](00-preflight.sh) before the session begins to confirm every layer answers from campus:

```bash
./script/00-preflight.sh
```

---

## 3. Step-by-Step Demo Flow (Browser + Terminal)

| Step | Presenter(s) | Terminal Commands | Web Browser Walkthrough | What It Proves |
|---|---|---|---|---|
| **1. Cloud Provider** | Nabil, Naswan, Filbert, Nathan | `<lab-pc>`: `sudo ./cluster.sh hubctl nodes` & `vdc_meter.py --report`<br>`<campus-pc>`: `./script/01-provider.sh` | Open `/docs` and Web Portal (`:8080`) as the newly created customer → launch a **VM** and **`nginx:alpine` container** → open its campus URL → show **Billing → Pricing & Invoices** | Resource pooling across 5 laptops, broad campus access, on-demand self-service, and measured billing |
| **2. PaaS & CI/CD** | Basten, Nabil | `<campus-pc>`: `./script/02-paas.sh` (pauses before deleting the test app); then push a 1-line edit in `saas/ui.html` to `main` | Open the fresh demo app's campus URL in browser → watch `saas-pipeline` run in GitHub Actions → refresh *Note App* (`:47003`) to show the updated commit version | Self-service PaaS CLI/router, automated test → build → staging isolation → rolling production deploy |
| **3. Multi-Tenant SaaS** | Filbert | `<campus-pc>`: `./script/03-saas.sh` (checks replica alternation and runs automated `404` isolation smoke test) | Open *Note App* (`:47003`) in **2 windows** (normal + Incognito): Customer A & Customer B sign up simultaneously and create private notes | Shared stateless replicas with strict per-customer database isolation (`404` across tenants) |
| **4. Rapid Elasticity** | Naswan, Basten | Terminal 1: `./script/04-elasticity.sh watch`<br>Terminal 2: `./script/04-elasticity.sh load` (press `Ctrl+C` to stop) | Refresh Portal → **Containers / Container hosts** to watch new replicas and container-host VMs boot (`> 8 req/s`) and get removed when traffic drops (`< 1 req/s`) | Automatic two-way elasticity across both PaaS replicas and IaaS container-host VMs |
| **5. Laptop Pull** | Whole Team (Nabil leads runbook) | Terminal A: `./script/05-laptop-pull.sh probe`<br>Terminal B (only if healing manually): `./script/05-laptop-pull.sh heal` | Keep refreshing *Note App* (`:47003`) while the lecturer unplugs a worker laptop (`<laptop-2..5>`) to show continuous service and intact notes | High availability and runbook/auto-heal recovery after hardware loss |

---

## 4. Laptop-Pull Contingency Matrix

`<lab-pc>` (hub + `hv101` carrying `saas-router`) stays fixed. For any worker laptop the lecturer picks on the spot:

| Pulled Laptop | Workloads Hosted | Expected User Impact | Recovery Action |
|---|---|---|---|
| `<laptop-2>` (`hv201`–`203`) | `d1test` container host | **Zero downtime** on *Note App* | Show `hubctl nodes` marking `hv201`–`203` `NotReady`; no SaaS action needed |
| `<laptop-3>` (`hv303`–`304`) | `paasctrl` (PaaS API VM) | **Zero downtime** on *Note App* (both replicas and router keep serving) | Keep `05-laptop-pull.sh probe` running; use `./script/05-laptop-pull.sh heal --direct` if manual heal is needed, and rebuild `paasctrl` via `paas-infra-pipeline` or `./paas/iac/bootstrap.sh` |
| `<laptop-4>` (`hv401`–`404`) | `saas-1` replica | **Zero downtime** (`saas-router` fails over immediately to `saas-2` on `<laptop-5>`) | `autoscaler.py --heal` (or `./script/05-laptop-pull.sh heal`) replaces `saas-1` on a healthy spoke |
| `<laptop-5>` (`hv501`–`502`) | `saas-2` replica | **Zero downtime** (`saas-router` fails over immediately to `saas-1` on `<laptop-4>`) | `autoscaler.py --heal` (or `./script/05-laptop-pull.sh heal`) replaces `saas-2` on a healthy spoke |

Once the pulled laptop is plugged back in, rejoin it cleanly by following [provider/runbook.md](../provider/runbook.md#phase-e--rejoin-the-laptop-when-plugged-back-in) (`re_up.sh` on the returning laptop, then `reconcile_guests.sh --apply` on `<lab-pc>`).
