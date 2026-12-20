# Capacity and Placement Policy

This document defines the provider's scheduler policy, container-host limits, and scale-down procedure to support **rapid elasticity** across the cluster.

---

## 1. Scheduler Policy and Mode

| Setting | Value | Reason |
| --- | --- | --- |
| `SCHED_MODE` | `active` | Enforces the chosen policy on every VM/container-host placement (kit default `shadow` only logs). |
| `SCHED_DEFAULT` | `spreadok` | Ranks by fewest tenant guests per laptop, then per spoke, then most free RAM. Excludes `hv202`/`hv203` (do not boot guests). |

### Apply & Verify (on the hub host)
```bash
sudo ./cluster.sh sched list
sudo ./cluster.sh sched mode active
sudo ./cluster.sh sched log -n 20
```

*Why not `binpack` or `firstfit`?* Both concentrate VMs onto fewer spokes, which maximizes blast radius when a spoke laptop is unplugged during the demo.

---

## 2. Container-Host Limits

Container hosts are provisioned by `vdc_containers.py` using the zero-priced `container-host` flavor defined in `provider/pricing.json`:

- **Host flavor:** `container-host` (`2 vCPU`, `1024 MB RAM`, `10 GB disk`, `$0/hr`)
- **Host image:** `alpine`
- **Reserved RAM per host:** `256 MB` (`768 MB` usable for containers per host)
- **Scale-up:** Automatic — when a tenant's containers exceed the free RAM on existing hosts, `vdc_containers.py` boots a new `container-host` VM up to `--max-hosts`.

### Recommended Host Limit per Tenant
| Environment | Cluster Capacity | Max Hosts per Tenant | Reason |
| --- | --- | --- | --- |
| Single-laptop sandbox | `hub` + 2 local spokes (~4.4 GB free) | `2` | Allows testing multi-host scale-up without exhausting local RAM. |
| Full 5-laptop cluster | `hub` + spoke laptops (≥ 4 worker laptops) | `6` | Allows one tenant to spread container hosts across laptops with room for staging, production, and scaling. |

### Starting `vdc_containers.py`
```bash
python3 <kit>/vdc-containers/vdc_containers.py \
  --api http://127.0.0.1:36100 \
  --host-flavor container-host \
  --host-image alpine \
  --max-hosts 6
```
*(Use `--max-hosts 2` on a single-laptop sandbox.)*

---

## 3. Empty Container-Host Scale-Down Procedure

`vdc_containers.py` automatically creates container hosts on scale-up, **but does not automatically remove them** when containers are deleted. Empty container hosts still occupy spoke RAM (`1024 MB` each), so they must be reclaimed after scale-down.

### Option A: Automated Script (`provider/ops/scale_down_hosts.py`)
Works with either a **provider** account (checks all tenants, or one via `--tenant`) or a **tenant** account (checks only its own hosts):

1. **Preview empty hosts (no changes):**
   ```bash
   VDC_API=http://127.0.0.1:36100 VDC_USER=<user> VDC_PASS=<pass> \
     python3 provider/ops/scale_down_hosts.py --dry-run
   ```
2. **Delete empty ready hosts:**
   ```bash
   VDC_API=http://127.0.0.1:36100 VDC_USER=<user> VDC_PASS=<pass> \
     python3 provider/ops/scale_down_hosts.py
   ```
   - Calls `GET /addon/containers/hosts`, selects hosts with `status == "ready"` and empty `containers` and `stacks`.
   - Calls `DELETE /addon/containers/hosts/<name>` and waits for each delete job to finish.
   - If a container is scheduled onto the host mid-run (`409 Conflict`), that host is skipped safely.

### Option B: Manual (Web Portal)
1. Open the portal → **Containers** → **Container hosts**.
2. Identify hosts with `0` containers and `0` stacks in `ready` state.
3. Click **Delete** on each empty host and confirm spoke RAM is reclaimed via `sudo ./cluster.sh hubctl nodes`.
