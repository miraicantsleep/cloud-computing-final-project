# Evidence: PaaS Router, Placement Spread, and Auto-Scaling (D4)

**Date:** 2026-12-13  
**Role:** PaaS Router and Scaling (`nas`)  
**Characteristics:** Rapid Elasticity & Resource Pooling (PaaS layer)  
**Test origin:** `<campus-pc>` calling `<lab-pc>:36100` and `<lab-pc>:8091` via `provider/vdc_client.py` only.  
*(Real campus IP addresses are masked per project rules.)*

## 1. Verified Capabilities

| Check | Result | Details |
| :--- | :---: | :--- |
| Deploy `--demo --replicas 1` | **PASS** | `demo` reached on `<lab-pc>:47000` (`HTTP 200`, `X-Customer: custA` logged as `paas <msec> 200 custA`) |
| Router health endpoint `/_router_health` | **PASS** | Returned `ok` (`HTTP 200`) with `access_log off` (zero extra lines in `paas` log) |
| Scale `1 -> 2` replica & host spread | **PASS** | `demo-1` on `ctr-paasveri-1` (`hv101`, `10.103.20.10`); `demo-2` on `ctr-paasveri-2` (`hv202`, `10.103.20.11`) |
| Campus port stability (`scale 1 -> 2`) | **PASS** | Address stayed `<lab-pc>:47000` before and after scaling |
| Manual `scale 2 -> 1 --scale-down-hosts` | **PASS** | Removed `demo-2` and deleted empty container host `ctr-paasveri-2` (`1` host left) |
| Autoscaler scale up (`ab` load, `20.0 RPS`) | **PASS** | `replicas: 1 -> 2`, `container_hosts: 1 -> 2` (`action=scale_up`) |
| Autoscaler scale down (idle `0.0 RPS`) | **PASS** | `replicas: 2 -> 1`, `container_hosts: 2 -> 1` (`action=scale_down`, empty host removed) |
| SVG chart generation (`plot_scaling.py`) | **PASS** | Rendered [d4-scaling-verify.svg](d4-scaling-verify.svg) (`8` data points) |

## 2. Live Autoscaler Time-Series Output (`<campus-pc>`)

```csv
timestamp_utc,elapsed_s,rps,replicas,container_hosts,action
2026-12-13T10:17:44Z,0.0,0.0,1,1,hold
2026-12-13T10:17:49Z,5.0,0.0,1,1,hold
2026-12-13T10:17:54Z,10.0,0.0,1,1,hold
2026-12-13T10:17:59Z,15.0,20.0,2,2,scale_up
2026-12-13T10:20:12Z,147.3,0.0,2,2,hold
2026-12-13T10:20:17Z,152.3,0.0,1,1,scale_down
2026-12-13T10:20:41Z,177.0,0.0,1,1,hold
2026-12-13T10:20:46Z,182.0,0.0,1,1,hold
```

Chart output: [d4-scaling-verify.svg](d4-scaling-verify.svg)

## 3. Known Kit Finding (`vdc-containers/host/vdc-host` line 24)

During live verification, `POST /addon/containers/demo-router/exec` with `["sh", "-c", "..."]` returned:

```json
{
    "exit_code": 1,
    "output": "vdc-host: 3"
}
```

- **Cause in kit:** `vdc-host` defines `need() { [ $# -ge "$1" ] || die "$2"; }`, where `$#` inside `need()` is always `3` while `exec` passes `need $# 3 "exec NAME CMD..."`. Any `exec` command with more than 1 token fails `[ 3 -ge "$1" ]` and exits with `vdc-host: 3`.
- **Compliance with Rule #1:** `vdc-host` was **not** patched. `ensure_router()` attempts in-place `nginx -s reload` via `/exec` first and cleanly falls back to recreating `<app>-router` on the same campus port; load tests use `ab -r` to tolerate brief socket resets on fallback recreation.
