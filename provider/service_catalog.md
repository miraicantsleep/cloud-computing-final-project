# Cloud Service Catalog

Self-service **IaaS (Virtual Machines)** and **CaaS (Containers)** on `vdc-cluster`. Customers order, scale, access, and monitor their own resources through the Web Portal or REST API without operator intervention (**On-demand self-service**).

---

## 1. Services Offered

| Service | Description | Isolation & Networking | Access Methods |
|---|---|---|---|
| **IaaS — Virtual Machines** | On-demand KVM guests (`cirros` or `alpine`) | Dedicated tenant VNI & `/24` subnet (`10.<vni>.20.0/24`), DHCP/DNS, internet NAT | SSH key-only (`<lab-pc>:46000–46999`), Web Console, booked campus ports (`47000–47999`), optional Cloudflare tunnels |
| **CaaS — Container Service** | Single Docker containers on managed Alpine container hosts (`ctr-<tenant>-N`) | Per-tenant container host VMs (max 6 hosts/tenant), OS reserve `256 MB` (`768 MB` schedulable per host) | `internal` (`<host-ip>:<host-port>`), `ports` (`<lab-pc>:47000–47999`), or `floating` |

---

## 2. Machine Types & Pricing

All prices are USD/hour (aligned with [pricing.json](pricing.json)):

| Machine Type | vCPU | RAM | Disk | Hourly Price (USD) | Intended Use |
|---|---:|---:|---:|---:|---|
| `tiny` | 1 | 256 MB | 2 GB | `$0.0026` | Lightweight `cirros` VMs and connectivity tests |
| `small` | 1 | 512 MB | 5 GB | `$0.0052` | General-purpose `alpine` VMs (`min_mem_mb=512`) |
| `medium` | 2 | 1024 MB | 10 GB | `$0.0104` | Larger workloads requiring 2 vCPU / 1 GB RAM |
| `container-host` | 2 | 1024 MB | 10 GB | `$0.00` | Managed CaaS host VMs (`ctr-<tenant>-N`); billed via container vCPU-hours only (no double charge) |

**Container & Network Add-on Rates:**
- **Containers:** `$0.04048 / vCPU-hour` (default reservation: `0.5 vCPU`, `256 MB RAM`)
- **Public Cloudflare Tunnels:** `$0.0225 / tunnel-hour`
- **Campus Ports (`47000–47999`):** Included within your tenant port quota

---

## 3. Operating System Images

| Image | Boot Type | Minimum RAM | Disk Size | Default User | Purpose |
|---|---|---:|---|---|---|
| `cirros` | `cirros` | 192 MB | 1G | `cirros` | Minimal test VM (compatible with `tiny`+) |
| `alpine` | `cloud-init` | 512 MB | 10G | `alpine` | Cloud-init Linux VM (`doas` root) & plain host image for `vdc-containers` |

---

## 4. Quota Tiers

| Quota Tier | Max VMs | Max vCPUs | Max RAM | Max Disk | Tunnels | Extra IPs | Campus Ports | Floating IPs |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `standard` *(default)* | 4 | 4 | 2048 MB | 40 GB | 2 | 2 | 5 | 1 |
| `pipeline` *(CI/CD)* | 4 | 6 | 4096 MB | 50 GB | 2 | 2 | 5 | 1 |
| `dev` *(PaaS / elasticity)* | 6 | 10 | 8192 MB | 100 GB | 2 | 4 | 10 | 2 |
| `paas` *(the PaaS tenant: controller + up to 6 container hosts)* | 8 | 14 | 8192 MB | 120 GB | 2 | 4 | 10 | 2 |

> With `container-host` (`2 vCPU`, `1024 MB RAM`), `standard` fits up to **2** container hosts, `pipeline` up to **3**, `dev` up to **4** container hosts, and `paas` the controller VM plus the service limit of **6** container hosts (`--max-hosts 6`).

---

## 5. Self-Service Endpoints & 4-Step Quick Start

- **Web Portal:** `http://<lab-pc>:8080/`
- **Cloud API & Swagger `/docs`:** `http://<lab-pc>:36100/docs`
- **Container Service API:** `http://<lab-pc>:8091/addon/containers` (also proxied via Portal at `/addon/containers`)

1. **Log in:** Open `http://<lab-pc>:8080/` with your tenant username and password (tenant admins can also create additional tenant members under **Members**).
2. **Order a VM or Container:**
   - **VM:** Add your SSH public key under **SSH Keys**, then open **VM Instances → Create** (`flavor: small`, `image: alpine`).
   - **Container:** Open **Containers → Run container**, enter name (e.g., `web`), image `nginx:alpine`, port `80`, and expose `ports`. The first container automatically provisions `ctr-<tenant>-1` (`alpine`, `container-host`).
3. **Connect from Campus:**
   - **VM SSH:** Copy the command from **Connect** (`ssh -p 460xx alpine@<lab-pc>`) or open the browser **Web Console**.
   - **Container HTTP:** Use the assigned `connect` address shown on the container row (`http://<lab-pc>:470xx/`).
4. **Track Usage & Invoices:** Open **Billing** in the Portal to inspect live usage, flavor prices, and monthly invoices.
