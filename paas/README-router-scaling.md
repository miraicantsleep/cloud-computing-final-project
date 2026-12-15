# PaaS Router, Auto-Scaling, and Host-Loss Recovery

This module implements the NGINX reverse-proxy router, RPS-driven auto-scaler, and host-failure recovery on top of `vdc-containers` using only the Cloud API and Container Service API (`provider/vdc_client.py`).

## Components

- **`paas/router.py`**
  - Generates `/etc/nginx/nginx.conf` with:
    - Passive upstream failover (`max_fails=1 fail_timeout=5s`, `proxy_connect_timeout 2s`, `proxy_next_upstream error timeout invalid_header http_502 http_503 http_504`).
    - Dedicated `/_router_health` endpoint with `access_log off;` so health probes do not affect RPS or billing metrics.
    - Exact metering log format preserved (`paas $msec $status $paas_customer` with `X-Customer` mapping for `provider/meter/app_usage.py`).
  - `reload_router(vdc, app, upstreams)` and `ensure_router(vdc, app, upstreams)` update NGINX in place via `POST /addon/containers/{app}-router/exec` (`nginx -t` followed by `nginx -s reload`), keeping the campus port (`470xx`) and stdout logs intact during scaling and rolling updates.

- **`paas/paas.py`**
  - Default replica memory is `400 MB` (`PAAS_REPLICA_MEM_MB`, > half of a `1024 MB` `container-host` after `256 MB` reserve = `768 MB` usable). Because `vdc-containers` bin-packs onto container hosts while `vdc-cluster` spreads `ctr-*` VMs across spokes, each replica lands on its own container host and spoke.
  - `scale <app> <n> [--scale-down-hosts]`:
    - Scale up: starts new replicas, then reloads the router in place.
    - Scale down: reloads the router first to drain traffic, removes excess replicas, and optionally deletes empty container hosts.
  - `heal <app>`: inspects `GET /addon/containers?state=true` and `GET /addon/containers/hosts`, immediately removes dead upstreams from a live router, deletes dead containers and dead container hosts, recreates lost replicas on healthy nodes (with retry backoff while the hub marks a lost spoke `NotReady`), and reloads/recreates the router.

- **`paas/autoscaler.py`**
  - Polls `<app>-router` logs, computes trailing RPS from `paas <msec>` lines, and scales replicas with hysteresis (`--scale-up-rps`, `--scale-down-rps`), consecutive checks (`--up-checks`, `--down-checks`), and cooldowns (`--cooldown-up`, `--cooldown-down`).
  - Automatically deletes empty container hosts on scale-down (disable with `--keep-empty-hosts`), optionally runs `heal` (`--heal`), and writes `timestamp_utc,elapsed_s,rps,replicas,container_hosts,action` to `--csv`.

- **`paas/plot_scaling.py`**
  - Converts the autoscaler CSV into a two-panel SVG chart (`RPS` and `Replicas & Container Hosts`) with no external Python packages.

## Usage (from `<campus-pc>`)

```bash
export VDC_API=http://<lab-pc>:36100
export VDC_USER=<tenant-user>
export VDC_PASS='<password>'

# 1. Deploy app and verify campus URL
python3 paas/paas.py deploy demo --demo --replicas 1

# 2. Start autoscaler with CSV logging and auto-healing
python3 paas/autoscaler.py demo \
  --min-replicas 1 --max-replicas 3 \
  --scale-up-rps 8 --scale-down-rps 2 \
  --window 10 --interval 5 \
  --up-checks 2 --down-checks 3 \
  --cooldown-up 15 --cooldown-down 20 \
  --heal --csv evidence/scaling.csv

# 3. Generate load from another terminal on <campus-pc> (-r tolerates socket resets if router recreates)
ab -r -n 1200 -c 10 -H "X-Customer: custA" http://<lab-pc>:<campus-port>/

# 4. Plot SVG chart from CSV
python3 paas/plot_scaling.py evidence/scaling.csv -o evidence/scaling.svg

# 5. Manual host-loss recovery command (if running without --heal)
python3 paas/paas.py heal demo
```

## Known Kit Finding (`vdc-containers/host/vdc-host` line 24)

In `vdc-host`, `need()` is defined as `need() { [ $# -ge "$1" ] || die "$2"; }`. When `exec` calls `need $# 3 "exec NAME CMD..."`, `$#` inside `need()` is always `3`, so any `POST /addon/containers/{name}/exec` command with more than 1 token (such as `["sh", "-c", "..."]`) fails with `exit_code: 1` and `output: "vdc-host: 3"`.

Per Rule #1, `vdc-host` is **not** patched. `reload_router()` tries `/exec` first (so it activates automatically if the lecturer updates the kit), and `ensure_router()` falls back cleanly to deleting and recreating `<app>-router` on the same campus port.

## Integration Note for Deploy CLI (`nab` / `bas`)

When implementing rolling updates in `paas.py`, import `ensure_router` / `reload_router` from `router.py` so replacing replicas one at a time reloads `<app>-router` in place without changing its campus port.
