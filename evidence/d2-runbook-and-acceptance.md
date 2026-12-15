# Evidence: D2 Customer Acceptance Test & Laptop-Pull Recovery Drill

**Date:** 2026-12-15  
**Role:** DC Operations (`nab`)  
**Scope:** Deliverable D2 (Phase 5 Acceptance Test + Provider Runbook validation) and D5 rehearsal (survive a worker laptop pull within 5 minutes).  
*(Real campus IP addresses, passwords, and tokens are masked per Rule 6.)*

---

## 1. D2 Customer Acceptance Test (Phase 5)

Executed from `<campus-pc>` (outside the cluster). The provider performed **only** Runbook Procedure 3 (`manage_catalog.py onboard`); the customer performed every remaining step exclusively through the Web Portal / API without provider help.

| Step | Actor | Result | Details |
|---|---|---|---|
| 1. Onboard new customer | Provider (`admin`) | **PASS** | `manage_catalog.py onboard acc33fa --admin cust33fa --tier standard` → `acc33fa: created (tier=standard)` |
| 2. Portal login & catalog inspection | Customer (`cust33fa`) | **PASS** | Read `flavors=['tiny', 'small', 'medium', 'container-host']` and `images=['cirros', 'alpine']` |
| 3. Self-service container launch | Customer (`cust33fa`) | **PASS** | Launched `web33fa` (`nginx:alpine`, `expose: ports`); auto-provisioned `ctr-acc33fa-1` on `hv301` (`connect=<lab-pc>:47002`) |
| 4. Reach app from campus | Customer (`<campus-pc>`) | **PASS** | `GET http://<lab-pc>:47002/` → `HTTP 200` (`Welcome to nginx!`) |
| 5. Read usage & billing via Portal | Customer (`cust33fa`) | **PASS** | `/tenant/usage` (`HTTP 200`, `ctr-acc33fa-1`, `container-host` `$0.00/hr`) and `/addon/usage` (`HTTP 200`, `vm-hours-by-node` on `hv301`) |
| 6. Cleanup | Customer + Provider | **PASS** | Container, container host, and temporary tenant removed cleanly |

### Sanitized Acceptance Test Output
```text
[1] Provider onboard (Runbook Proc 3): acc33fa: created (tier=standard)
[2] Customer Portal login: tenant=acc33fa flavors=['tiny', 'small', 'medium', 'container-host'] images=['cirros', 'alpine']
[3] Customer launched container web33fa on host=ctr-acc33fa-1 state=running connect=<lab-pc>:47002
[4] Campus HTTP reachability: GET http://<lab-pc>:47002/ -> HTTP 200 (Welcome to nginx!)
[5] Portal /tenant/usage -> HTTP 200: {"lines":[{"tenant":"acc33fa","vm":"ctr-acc33fa-1","flavor":"container-host","vm_hours":0.08,"vcpu_hours":0.17,"ram_gb_hours":0.08,"cost":0.0}],"total_cost":0.0}
[5] Portal /addon/usage -> HTTP 200: {"lines":[{"metric":"vm-hours-by-node","label":"VM-hours per node (usage)","unit":"VM-hour","tenant":"acc33fa","vm":"hv301","quantity":0.0833,"cost":0.0}], ...}
[PASS] D2 customer acceptance test completed without provider touching customer tenant.
```

---

## 2. Controlled Laptop-Pull & Recovery Drill (Runbook Procedure 4)

To validate [../provider/runbook.md](../provider/runbook.md) Procedure 4 against the **< 5 minute** recovery SLA, a 2-replica PaaS application (`drill`) was deployed into temporary tenant `dcdemo` (`dev` tier). Under `SCHED_DEFAULT=spread`, its two container hosts landed on two separate worker laptops:
- `ctr-dcdemo-1` (`drill-1`, `drill-router`, campus URL `http://<lab-pc>:47002/`) → `hv301` (`<laptop-3>`)
- `ctr-dcdemo-2` (`drill-2`) → `hv401` (`<laptop-4>`)

`<laptop-4>`'s underlay Ethernet link (`enp6s19`) was then disconnected (`sudo ip link set enp6s19 down`), simulating an unplanned cable pull mid-demo.

### Recovery Timeline (Total: 195.3 s = 3 min 15 s < 5 min SLA)

| Elapsed | Event / Action | Result |
|---:|---|---|
| `0.0 s` | Disconnected `<laptop-4>` underlay (`enp6s19 down`) | `hv401` (hosting `ctr-dcdemo-2`) and `hv402` isolated from switch |
| `0.3–6.9 s` | Sent 6 HTTP requests to `http://<lab-pc>:47002/` from `<campus-pc>` | **6/6 `HTTP 200`** — zero user-visible outage via NGINX passive failover (`max_fails=1 fail_timeout=5s`) |
| `29.2 s` | `hubctl nodes` marked `hv401` and `hv402` as `NotReady` | Failure detected automatically after 3 × 10s missed polls |
| `29.2 s` | Executed Runbook Procedure 4: `python3 paas/paas.py heal drill` | Dropped dead upstream, deleted dead host `ctr-dcdemo-2`, provisioned replacement `ctr-dcdemo-2` on healthy spoke `hv501` (`<laptop-5>`), recreated `drill-2`, and updated router |
| `193.4 s` | `paas.py heal drill` exited `0` | `repaired replicas=[2] recreated_router=False deleted_hosts=['ctr-dcdemo-2']` |
| `195.3 s` | Post-heal check: `paas.py list`, `hubctl vms`, 4× HTTP probes | **4/4 `HTTP 200`** on unchanged URL `<lab-pc>:47002`; 2/2 replicas healthy across `<laptop-3>` (`hv301`) and `<laptop-5>` (`hv501`) |
| `195.3 s` | Reconnected `<laptop-4>` (`enp6s19 up`) | `hv401` and `hv402` automatically rejoined as `Ready` (`10/10` Ready) |
| Post-rejoin | Runbook Phase E orphan check on `hv401` (`virsh list --all`) | Detected and removed orphaned local libvirt domain `ctr-dcdemo-2` left running on `<laptop-4>` during cable-only disconnect, preventing subnet IP conflict |

### Sanitized Drill Output
```text
=== [t=0s] PULLING <laptop-4> (enp6s19 DOWN) ===
=== [t=0.3s] CHECKING SERVICE DURING FAILURE (from <campus-pc>) ===
req_1:HTTP_200
req_2:HTTP_200
req_3:HTTP_200
req_4:HTTP_200
req_5:HTTP_200
req_6:HTTP_200
=== [t=29.2s] DETECTED hv401 & hv402 NotReady ===
hv301    10.20.3.101    52:54:00:21:03:01 Ready     1      441/1977 MB
hv401    10.20.4.101    52:54:00:21:04:01 NotReady  1      441/1977 MB
hv402    10.20.4.102    52:54:00:21:04:02 NotReady  0      1465/1977 MB
hv501    10.20.5.101    52:54:00:21:05:01 Ready     0      1465/1977 MB
=== [t=29.2s] RUNNING paas.py heal drill ===
drill: repaired replicas=[2] recreated_router=False deleted_hosts=['ctr-dcdemo-2']
heal_rc=0
=== [t=193.4s] POST-HEAL CHECK ===
drill   replicas=2      router=running  address=<lab-pc>:47002
post_req_1:HTTP_200
post_req_2:HTTP_200
post_req_3:HTTP_200
post_req_4:HTTP_200
ctr-dcdemo-1   dcdemo       hv301    alpine     10.104.20.10     1024   running
ctr-dcdemo-2   dcdemo       hv501    alpine     10.104.20.11     1024   running
=== [t=195.3s] RECOVERY COMPLETE (3m 15s < 5m SLA) ===
```

### Operational Lesson Captured in Runbook
During a **cable-only** disconnect (laptop stays powered on), the isolated spoke keeps its local QEMU/libvirt guest running while `hub` removes the guest record and `paas.py heal` replaces it on a healthy spoke (receiving the same tenant IP `.11`). When the cable is reconnected, the returning spoke rejoins cleanly, so Runbook Procedure 4 Phase E explicitly checks `hubctl exec hv<ID>01 virsh list --all` and destroys/undefines any orphaned domain before returning the spoke to normal service.
