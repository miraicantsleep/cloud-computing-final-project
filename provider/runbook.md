# Provider Operations Runbook

Day-2 operational procedures for managing the five-laptop `vdc-cluster` data center. Any team member can follow this runbook step by step without prior context. Campus IP addresses and credentials are replaced with placeholders (`<lab-pc>`, `<campus-pc>`, `<laptop-N>`).

> **Operational note:** Never run two `sudo ./cluster.sh ...` commands concurrently on the same host. `cluster.sh` rebuilds `state/trace.d/` at startup; concurrent calls can race on symlinks and exit with code `127`.

---

## Quick Health Check

Run on `<lab-pc>` (host ID `1`) before any maintenance or demo session:

```bash
cd ~/cloud2023/vdc-cluster
sudo ./cluster.sh list                  # local hub + hv101 + cluster-wide node summary
sudo ./cluster.sh hubctl nodes          # expect all 13 nodes Status=Ready
sudo ./cluster.sh hubctl vms            # inspect running tenant VMs and their nodes
sudo ./cluster.sh edge status           # verify EDGE_ALLOW and forwarded ports
sudo ./cluster.sh cloud status          # redis, api, worker all running
systemctl is-active vdc-containers vdc-portal vdc-meter vdc-cluster
```

---

## Procedure 1: Add a Laptop (Join a New Worker Host)

### Prerequisites on the New Laptop
1. Linux host with root (`sudo`), VT-x/AMD-V enabled, and nested KVM active:
   ```bash
   cat /sys/module/kvm_intel/parameters/nested   # expect Y or 1 (or kvm_amd)
   ls -l /dev/kvm
   ```
2. Packages installed: `qemu-system-x86`, `qemu-utils`, `socat`, `wireguard-tools`, `iptables`, `iproute2`, `tcpdump`, `python3`.
3. Suspend on idle and lid-close disabled.
4. Pick the next unused `HOST_ID` (`2..254`, e.g. `6` → underlay `10.20.6.1`, spokes `hv601`, `hv602`).

### Path A: Same Underlay Switch (`<UPLINK_NIC>`)

1. **On `<lab-pc>`:** export the worker host bundle (contains spoke image, `cluster.conf`, join token, and lab key — transfer privately):
   ```bash
   cd ~/cloud2023/vdc-cluster
   sudo ./cluster.sh host export vdc-host-bundle.tar
   ```
2. **Copy `vdc-host-bundle.tar` to the new laptop**, unpack it, and verify the underlay NIC has **no IP address**:
   ```bash
   mkdir -p ~/vdc-cluster && tar xf vdc-host-bundle.tar -C ~/vdc-cluster
   cd ~/vdc-cluster
   ip addr show <UPLINK_NIC>     # must have no inet address; set unmanaged in NetworkManager if needed
   ```
3. **Initialize the host, bring up the underlay, and verify MTU `1500`:**
   ```bash
   sudo ./cluster.sh host init <HOST_ID> <UPLINK_NIC>
   sudo ./cluster.sh net-up
   sudo ./cluster.sh mtu-check   # expect: 1500-byte frames reach 10.20.0.2: ok
   ```
4. **Add spokes and enable autostart:**
   ```bash
   sudo ./cluster.sh spoke add 2         # creates hv<ID>01 and hv<ID>02 and waits for Ready
   sudo ./cluster.sh autostart on        # wait for command to complete before next cluster.sh call
   sudo ./cluster.sh autostart status
   ```
5. **Verify on `<lab-pc>`:**
   ```bash
   sudo ./cluster.sh hubctl nodes        # new spokes hv<ID>01, hv<ID>02 show Status=Ready
   ```
6. **Record the change** in [team-log.md](team-log.md).

### Path B: Remote Laptop on Another Subnet (WireGuard `--wg`)

1. **On `<lab-pc>`:** register the remote peer and export a per-host bundle:
   ```bash
   cd ~/cloud2023/vdc-cluster
   sudo ./cluster.sh host export vdc-host-pc<HOST_ID>.tar --remote <HOST_ID>
   ```
2. **On the remote laptop:**
   ```bash
   mkdir -p ~/vdc-cluster && tar xf vdc-host-pc<HOST_ID>.tar -C ~/vdc-cluster
   cd ~/vdc-cluster
   sudo ./cluster.sh host init <HOST_ID> --wg <lab-pc>
   sudo ./cluster.sh net-up
   sudo ./cluster.sh mtu-check
   sudo ./cluster.sh spoke add 2
   sudo ./cluster.sh autostart on
   ```
3. **Verify on `<lab-pc>`:** `sudo ./cluster.sh host remote list` shows a recent handshake and `hubctl nodes` shows the new spokes `Ready`.

---

## Procedure 2: Remove a Laptop Cleanly (Planned Maintenance)

1. **Identify all guests running on the target laptop's spokes** (example: `<laptop-5>` with `hv501`, `hv502`):
   ```bash
   # On <lab-pc>:
   sudo ./cluster.sh hubctl vms | grep -E 'GUEST|hv5'
   ```
2. **Drain or migrate workloads off those spokes:**
   - **PaaS apps:** scale/redeploy onto other hosts and reclaim empty container hosts:
     ```bash
     # From <campus-pc>:
     python3 paas/paas.py list
     python3 provider/ops/scale_down_hosts.py --dry-run
     ```
   - **IaaS VMs:** delete via the Cloud API (`DELETE /tenant/vms/<name>`) or `sudo ./cluster.sh hubctl vm del <name>` (`cluster.sh rm` refuses while a spoke still hosts guests).
3. **On the target worker laptop:** disable autostart, stop and remove spokes, and tear down `br-under`:
   ```bash
   cd ~/vdc-cluster
   sudo ./cluster.sh autostart off
   sudo ./cluster.sh stop all
   sudo ./cluster.sh rm hv501
   sudo ./cluster.sh rm hv502
   sudo ./cluster.sh net-down
   ```
4. **On `<lab-pc>`:** confirm the spokes are removed from `hubctl nodes` (clean up any stale entries or WireGuard peers):
   ```bash
   sudo ./cluster.sh hubctl nodes
   # If stale entries remain:
   sudo ./cluster.sh hubctl node del hv501
   sudo ./cluster.sh hubctl node del hv502
   # If joined via WireGuard (--wg):
   sudo ./cluster.sh host remote del 5
   ```
5. **Record the removal** in [team-log.md](team-log.md).

---

## Procedure 3: Onboard a New Tenant (Customer Self-Service Account)

Use `provider/catalog/manage_catalog.py` from `<campus-pc>` or `<lab-pc>` to assign a standardized quota tier (`standard`, `pipeline`, `dev`, or `paas` — see [service_catalog.md](service_catalog.md)):

1. **Export provider admin credentials:**
   ```bash
   export VDC_API=http://<lab-pc>:36100
   export VDC_USER=admin
   export VDC_PASS='<provider-admin-password>'
   ```
2. **Verify flavors and catalog are synced:**
   ```bash
   python3 provider/catalog/manage_catalog.py check
   ```
3. **Create the tenant and its initial tenant-admin account:**
   ```bash
   python3 provider/catalog/manage_catalog.py onboard <tenant-name> \
     --admin <tenant-admin-user> \
     --password '<initial-password>' \
     --tier standard     # standard | pipeline | dev | paas
   ```
   *(Calls `POST /provider/tenants`, applies the tier quota via `PUT /provider/tenants/<name>/quota`, and creates the `consumer` admin user via `POST /provider/users`.)*
4. **Confirm the tenant network and subnet on `<lab-pc>`:**
   ```bash
   sudo ./cluster.sh hubctl tenants | grep -E 'TENANT|<tenant-name>'
   ```
5. **Hand off to the customer (without touching their tenant):**
   - Portal URL: `http://<lab-pc>:8080/`
   - Cloud API `/docs`: `http://<lab-pc>:36100/docs`
   - Username, temporary password, and [service_catalog.md](service_catalog.md)
6. **Record the onboarding** in [team-log.md](team-log.md).

---

## Procedure 4: Recover After a Laptop Is Lost (Target < 5 Minutes)

> **Scenario:** A worker laptop (`<laptop-2..5>`) is suddenly unplugged (power lost or Ethernet cable pulled). `<lab-pc>` (the hub host) stays up, carrying the control plane (`hub`, Cloud API, Portal, Container Service, Meter) and `hv101` (`saas-router` on `:47003`). *Note App* replicas (`saas-1` on `<laptop-4>`, `saas-2` on `<laptop-5>`) are stateless and share Supabase PostgreSQL, so losing any single worker laptop causes **zero data loss** and **zero downtime** when the surviving replica continues serving traffic.

### Phase A — Detect the Failure

1. **Check node health on `<lab-pc>`** (spokes miss 3 × 10 s polls = ~30 s before `hub` marks them `NotReady`):
   ```bash
   sudo ./cluster.sh hubctl nodes
   ```
   Identify which laptop's spokes report `STATUS = NotReady`.
2. **Check affected guests:**
   ```bash
   sudo ./cluster.sh hubctl vms
   ```
   Verify whether a container host (`ctr-paas-*`), `paasctrl` (on `<laptop-3>`), or an IaaS tenant VM was on the lost laptop.

### Phase B — Restore Full Redundancy

Run from `<campus-pc>` (`petruk`) in the repository directory with `PAAS_URL` and `PAAS_TOKEN` set.

1. **If `paas/autoscaler.py saas --heal` is already running:**
   - The autoscaler automatically detects lost hosts, runs `heal`, drops dead upstreams from `saas-router`, removes dead container hosts, and restores `min_replicas` (2 replicas) on healthy spokes.
2. **If healing manually (or if `paasctrl` on `<laptop-3>` was on the lost laptop):**
   - When `paasctrl` is unreachable, switch `paas.py` to direct mode (`unset PAAS_URL`, set `VDC_API`, `VDC_USER`, `VDC_PASS`). Rebuild `paasctrl` afterwards via `paas-infra-pipeline` or `./paas/iac/bootstrap.sh`.
   - Run one command to heal all affected PaaS apps:
     ```bash
     python3 paas/paas.py heal saas
     ```
   - `heal` waits for any in-flight jobs, drops dead upstreams from live routers, removes containers on lost hosts plus failed error records, deletes the lost container hosts, and recreates missing replicas (and routers if needed) from the saved app spec (`/var/lib/vdc-paas/apps.json`) on the same campus port. If no free spoke can fit a new host, the app runs degraded on the surviving replica until capacity returns.
   - If `heal` reports nothing to do right after the pull, wait ~20 s for the container service to mark the lost host's containers `unknown` and run it once more. Never run two heals concurrently.
3. **Restore target replica count** if the app recovered in degraded mode:
   ```bash
   python3 paas/paas.py scale saas 2
   ```

### Phase C — Verify Service Recovery

1. **Confirm app status and live health from `<campus-pc>`:**
   ```bash
   python3 paas/paas.py list
   curl -fsS http://<lab-pc>:47003/health
   ```
2. **Verify multi-tenant isolation and zero data loss on *Note App*:**
   ```bash
   python3 saas/deploy.py smoke http://<lab-pc>:47003 --e2e-isolation
   ```
3. **Confirm all surviving container hosts are `ready` on healthy spokes:**
   ```bash
   sudo ./cluster.sh hubctl vms
   ```

### Phase D — Recover Plain IaaS Tenant VMs (If Needed)

- For declarative tenants managed by `vdc.py`: delete the unreachable VM (`DELETE /tenant/vms/<name>`) and re-run `vdc.py apply -f tenant.yaml -y`, `inventory.py`, and `ansible-playbook site.yml`.
- For unmanaged test VMs: `sudo ./cluster.sh hubctl vm del <name>` and recreate on a healthy spoke.

### Phase E — Rejoin the Laptop When Plugged Back In

1. **Reconnect the cable / power on the returning laptop** and run the one-command rejoin script in its `vdc-cluster` directory:
   ```bash
   cd ~/vdc-cluster && sudo bash <repo>/provider/ops/re_up.sh
   ```
   This flushes any IP from the underlay NIC, marks it unmanaged in NetworkManager, and runs `net-up`, `mtu-check`, and `boot` (and on `<lab-pc>`, also `edge up` and restarts `vdc-containers`, `vdc-portal`, and `vdc-meter`).
2. **Remove orphan guests on `<lab-pc>` immediately after the laptop rejoins:**
   ```bash
   cd ~/cloud2023/vdc-cluster
   sudo bash <repo>/provider/ops/reconcile_guests.sh            # dry run: list orphans
   sudo bash <repo>/provider/ops/reconcile_guests.sh --apply    # remove orphans and restart dnsmasq
   ```
   *(Removing orphans prevents duplicate MAC/IP collisions with replacement container hosts created while the laptop was offline.)*
3. **Run `python3 paas/paas.py heal saas` once more** if any host key mismatch occurs, removing stale entries from `vdc-containers/state/known_hosts` with `ssh-keygen -f vdc-containers/state/known_hosts -R <host-ip>`.
4. **Record the incident and recovery duration** in [team-log.md](team-log.md).

---

## Procedure 5: Shutdown, Reboot & Hub Start-Up Checklist

1. **Shut down worker laptops first (`<laptop-2..5>`):** `sudo ./cluster.sh shutdown`.
2. **Shut down `<lab-pc>` last:** `sudo ./cluster.sh shutdown`.
3. **Power on.** Hub services start automatically via systemd:

   | Component | Startup Mechanism |
   |---|---|
   | Underlay NIC (`enp3s0`, no IP) | `/etc/NetworkManager/conf.d/99-vdc-underlay.conf` (`unmanaged-devices=interface-name:enp3s0`); campus uplink over `wlan0` |
   | `br-under`, `hub`, `hv101`, edge, Cloud API | `./cluster.sh autostart on` → `vdc-cluster.service` (`./cluster.sh boot`) |
   | Web Portal (`:8080`) | `vdc-portal.service` (`--public-api http://<lab-pc>:36100`) |
   | Container Service (`:8091`) | `vdc-containers.service` (`--host-flavor container-host --host-image alpine --max-hosts 6`) |
   | Metering Loop (5-minute interval) | `vdc-meter.service` (`provider/pricing.json`) |

4. **Verify on `<lab-pc>`:**
   ```bash
   ip -br a | grep -E "enp3s0|br-under|wlan0"
   sudo ./cluster.sh hubctl nodes
   sudo ./cluster.sh edge status
   systemctl is-active vdc-cluster vdc-portal vdc-containers vdc-meter
   ```
   If `<lab-pc>` receives a new campus IP, update `--public-api` in `vdc-portal.service` (or re-run `provider/catalog/install_catalog_services.sh`), restart `cloud` + `edge`, and update the GitHub repository variables `VDC_API` and `PAAS_URL`.

---

## Procedure 6: CI/CD Runner on `<campus-pc>`

The GitHub Actions self-hosted runner (`petruk`, labels `self-hosted, Linux, X64, vdc`) runs on `<campus-pc>` outside the cluster as a systemd service installed via `paas/runner/setup_runner.sh` (Docker, Ansible + `community.general`, Python, and `iac-lab` at `/opt/cloud2023/iac-lab`). Because it connects strictly over `<lab-pc>`'s published campus ports, no special routing rules are required on `<lab-pc>`.

- **Repository variables:** `VDC_API` (`http://<lab-pc>:36100`), `PAAS_URL` (`http://<lab-pc>:47001`), `IAC_LAB` (`/opt/cloud2023/iac-lab`), `PAAS_VDC_API` (fixed internal API URL for `paasctrl`).
- **Repository secrets:** `VDC_USER`, `VDC_PASS`, `PAAS_TOKEN`, `SAAS_SECRET`, `SAAS_DATABASE_URL`, `VDC_SSH_KEY` (private half of `~/.ssh/vdc_paas_ed25519`, stored with LF line endings).
- **Verification:** `systemctl is-active 'actions.runner.*'` on `<campus-pc>`, runner shows **Online** under *Settings → Actions → Runners*, and `curl -fsS http://<lab-pc>:47001/health` returns `200`.

---

## Troubleshooting Quick Reference

| Symptom | Cause | Resolution |
|---|---|---|
| `state/trace.d/ip: No such file or directory` | Two `cluster.sh` commands ran concurrently on the same host | Wait for the first command to exit; if `vdc-cluster.service` failed, run `sudo systemctl start vdc-cluster.service` |
| `mtu-check` fails on worker | Underlay NIC acquired a DHCP IP or cable/switch link is down | Flush IP from `<UPLINK_NIC>`, confirm `UNDERLAY_MTU=1500`, and re-run `sudo ./cluster.sh net-up` |
| Spoke stays `NotReady` | Cable unplugged, `br-under` down, or `lab-agent` stopped | On worker: run `sudo bash <repo>/provider/ops/re_up.sh` or check `sudo ./cluster.sh ssh hv<ID>01 lab-agent status` |
| `ssh -p 460xx` warns host key changed | Campus SSH port was reused by a recreated VM | Run `ssh-keygen -R "[<lab-pc>]:460xx"` (for Ansible, remove `.vdc_known_hosts` before rerunning) |
| Jump host `:45222` times out to spoke guests | Known kit `lab_fw` `skuid` Geneve limitation (Rule 1: do not patch kit) | Use the direct per-guest SSH port `ssh -p 460xx <user>@<lab-pc>` from `GET /tenant/access` |
| `paas.py` router reload falls back to recreate | Known kit `vdc-host` `need()` arg-count limitation (Rule 1: do not patch kit) | Handled automatically by `paas/router.py` (`ensure_router()` recreates the router on the same campus port) |
| Cloud API stalls with SQLite lock | Concurrent API calls held a stale SQLite lock on `<lab-pc>` | On `<lab-pc>`: `sudo ./cluster.sh cloud stop && sudo ./cluster.sh cloud start` |
