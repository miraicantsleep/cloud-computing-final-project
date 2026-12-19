# Evidence: CloudNotes SaaS Production Pipeline, Live Elasticity, 3-Level Metering, and Laptop Pull Rehearsal (D4 & D5)

**Date:** 2026-12-19  
**Role:** PaaS Router and Scaling (`nas`)  
**Characteristics:** Rapid Elasticity, Resource Pooling, Measured Service, and Resilience (PaaS & SaaS layers)  
**Test origin:** `<campus-pc>` (self-hosted GitHub Actions runner & load-test client) against `<lab-pc>` (`paas` tenant).  
*(Real campus IP addresses are masked per project rules.)*

---

## 1. D4: Application CI/CD Pipeline Reaching Production (`saas-pipeline`)

After freeing leftover test containers (`web`) so the `paas` tenant had headroom within `--max-hosts 4`, `saas-pipeline` (GitHub Actions run `50433889084`, commit `fc7ce39` on `main`) passed all four stages on the `[self-hosted, vdc]` runner:

| Job | Status | Duration |
| :--- | :---: | :---: |
| `test` (lint + unit & isolation tests) | **PASS** | 21s |
| `build_and_push` (GHCR `cloudnotes-saas:<sha>`) | **PASS** | 14s |
| `deploy_staging` (`saasstaging`, multi-tenant smoke test) | **PASS** | 38s |
| `deploy_production` (`saas`, 2 replicas + smoke test) | **PASS** | 2m10s |

Live production placement after deployment:
- `saas-1` → `ctr-paas-3` (`hv301`, `<pc-3>`)
- `saas-2` → `ctr-paas-2` (`hv202`, `<pc-2>`)
- `saas-router` → `ctr-paas-1` (`hv101`, `<lab-pc>:47002`)

---

## 2. D4: Live Auto-Scaling & Load Test on Production CloudNotes (`saas`)

Executed from `<campus-pc>` with `paas/autoscaler.py saas --min-replicas 1 --max-replicas 3 --scale-up-rps 8 --scale-down-rps 1 --window 10 --interval 5 --up-checks 1 --down-checks 2 --cooldown-up 5 --cooldown-down 10` and `ab -r` targeting `http://<lab-pc>:47002/health`:

```csv
timestamp_utc,elapsed_s,rps,replicas,container_hosts,action
2026-12-19T02:54:16Z,0.0,0.1,2,3,hold
2026-12-19T02:54:21Z,5.0,0.1,1,2,scale_down
2026-12-19T02:54:41Z,24.6,12.0,2,3,scale_up
2026-12-19T02:56:26Z,130.0,12.0,3,4,scale_up
2026-12-19T02:58:16Z,240.2,0.0,3,4,hold
2026-12-19T02:58:21Z,245.2,0.0,2,3,scale_down
2026-12-19T02:58:41Z,265.0,0.0,2,3,hold
2026-12-19T02:58:46Z,270.0,0.0,1,2,scale_down
```

- **Scale up:** Under `12.0 RPS`, replicas scaled `1 -> 2 -> 3` and container hosts scaled `2 -> 3 -> 4`.
- **Scale down:** After load stopped (`0.0 RPS`), replicas scaled `3 -> 2 -> 1` and empty container hosts were automatically removed (`4 -> 3 -> 2`).
- **Graph:** [d4-saas-scaling.svg](d4-saas-scaling.svg)

---

## 3. D4: Live 3-Level Metering Snapshot (`vdc_meter.py --report`)

Captured on `<lab-pc>` on `2026-12-19T02:59:43Z`:

| Level | Metric | Unit | Quantity | Cost (USD) |
| :--- | :--- | :--- | ---: | ---: |
| IaaS (Nodes / Contribution Ledger) | `vm-hours-by-node` | VM-hour | `633.3333` | `$0.00` (usage) |
| CaaS (Billed) | `container-vcpu-hours` | vCPU-hour | `265.1667` | `$10.7339` |
| CaaS (Usage) | `container-hours` | container-hour | `530.3333` | `$0.00` (usage) |
| PaaS | `paas-app-replica-hours` | replica-hour | `353.5` | `$0.00` (usage) |
| PaaS | `paas-app-requests` | request | `41.0` | `$0.00` (usage) |
| SaaS | `saas-customer-requests` | request | `41.0` | `$0.00` (usage) |

---

## 4. D5: Live Laptop Pull Rehearsal & Recovery (`hv202` Stopped)

With CloudNotes running 2 replicas (`saas-1` on `hv301`, `saas-2` on `hv202`) behind `saas-router` (`<lab-pc>:47002`):

1. **Simulated spoke pull (`t=0s`):** Stopped `hv202` on `<pc-2>` (`sudo ./cluster.sh stop hv202`).
2. **Immediate availability (NGINX passive failover):** `5/5` consecutive HTTP requests from `<campus-pc>` to `http://<lab-pc>:47002/health` returned **`HTTP 200`** via surviving replica `saas-1` (`hv301`).
3. **Hub failure detection:** `hubctl nodes` marked `hv202` as `NotReady` at **`t=31s`** (3 missed 10s polls).
4. **Automated PaaS recovery (`python3 paas/paas.py heal saas`):**
   ```text
   saas: repaired replicas=[2] recreated_router=False deleted_hosts=['ctr-paas-2']
   saas	replicas=2	router=running	address=<lab-pc>:47002
   ```
   - Deleted dead container `saas-2` and dead host `ctr-paas-2`.
   - Provisioned replacement `ctr-paas-2` on healthy spoke **`hv401`** (`<pc-4>`) and started `saas-2`.
   - Campus port stayed **`<lab-pc>:47002`** throughout.
   - **Total time from pull to full 2/2 replica restoration:** **`158 seconds` (~2 min 38 sec, well within the 5-minute demo requirement)**.
5. **Post-drill restore:** Started `hv202` back up on `<pc-2>` (`Ready` in `8s`); all `10/10` cluster nodes confirmed `Ready`.
