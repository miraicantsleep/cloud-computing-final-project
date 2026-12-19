# Provider Operations Runbook (Part 1 — Role 1)

**Owner:** `nab` (Role 1 — DC Operations)  
**Scope:** Day-2 procedures for operating the 5-host `vdc-cluster` data center. Any team member can follow this runbook step by step without prior context.  
*(All real campus addresses and credentials are replaced with placeholders per Rule 6.)*

> **Important operational note:** Never run two `sudo ./cluster.sh ...` commands concurrently on the same host. `cluster.sh` rebuilds `state/trace.d/` at startup; concurrent invocations can race on symlinks and exit with code 127.

---

## Quick Health Check (Run Before Any Maintenance)

On `<lab-pc>` (main PC, host ID `1`):

```bash
cd ~/cloud2023/vdc-cluster
sudo ./cluster.sh list                  # local hub + hv101 + cluster-wide node summary
sudo ./cluster.sh hubctl nodes          # expect all 10 nodes Status=Ready
sudo ./cluster.sh hubctl vms            # inspect running tenant VMs and their nodes
sudo ./cluster.sh edge status           # verify EDGE_ALLOW and forwarded ports
sudo ./cluster.sh cloud status          # redis, api, worker, meter all running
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
3. Suspend on idle/lid-close disabled.
4. Pick the next unused `HOST_ID` (`2..254`, e.g., `6` → underlay `10.20.6.1`, spokes `hv601`, `hv602`).

### Path A: Same Underlay Switch (`UPLINK_NIC`, e.g. `enp6s19`)

1. **On `<lab-pc>` (main PC):** export the host bundle (contains spoke image, `cluster.conf`, join token, and lab key — transfer privately):
   ```bash
   cd ~/cloud2023/vdc-cluster
   sudo ./cluster.sh host export vdc-host-bundle.tar
   ```
2. **Copy `vdc-host-bundle.tar` to the new laptop**, unpack it, and verify the uplink NIC has **no IP address**:
   ```bash
   mkdir -p ~/vdc-cluster && tar xf vdc-host-bundle.tar -C ~/vdc-cluster
   cd ~/vdc-cluster
   ip addr show <UPLINK_NIC>     # must have no inet address; disconnect from NetworkManager if needed
   ```
3. **Initialize the host, bring up the underlay, and verify 1600-byte MTU:**
   ```bash
   sudo ./cluster.sh host init <HOST_ID> <UPLINK_NIC>
   sudo ./cluster.sh net-up
   sudo ./cluster.sh mtu-check   # expect: 1600-byte frames reach 10.20.0.2: ok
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
6. **Record the change** in `provider/team-log.md`.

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

## Procedure 2: Remove a Laptop Cleanly (Planned Maintenance / Decommission)

1. **Identify all guests running on the target laptop's spokes** (example: `<laptop-5>` with `hv501`, `hv502`):
   ```bash
   # On <lab-pc>:
   sudo ./cluster.sh hubctl vms | grep -E 'GUEST|hv5'
   ```
2. **Migrate or drain workloads off those spokes:**
   - **PaaS apps:** scale or redeploy / heal onto other hosts, or delete temporary container hosts after draining containers:
     ```bash
     # From <campus-pc> (with PAAS_URL/PAAS_TOKEN or VDC_API/VDC_USER/VDC_PASS):
     python3 paas/paas.py list
     python3 provider/scale_down_hosts.py --dry-run
     ```
   - **IaaS VMs:** delete via the Cloud API (`DELETE /tenant/vms/<name>`) or `sudo ./cluster.sh hubctl vm del <name>` (`cluster.sh rm` refuses while a spoke still hosts guests).
3. **On the target worker laptop:** turn off autostart, stop and remove its spokes, and tear down `br-under`:
   ```bash
   cd ~/vdc-cluster
   sudo ./cluster.sh autostart off
   sudo ./cluster.sh stop all
   sudo ./cluster.sh rm hv501
   sudo ./cluster.sh rm hv502
   sudo ./cluster.sh net-down
   ```
4. **On `<lab-pc>`:** confirm the spokes are removed from `hubctl nodes` (if any stale entry remains, delete it explicitly; for a WireGuard remote host, also revoke its peer):
   ```bash
   sudo ./cluster.sh hubctl nodes
   # If stale entry still appears:
   sudo ./cluster.sh hubctl node del hv501
   sudo ./cluster.sh hubctl node del hv502
   # If joined via WireGuard (--wg):
   sudo ./cluster.sh host remote del 5
   ```
5. **Record the removal** in `provider/team-log.md`.

---

## Procedure 3: Onboard a New Tenant (Customer Self-Service Account)

Use `provider/manage_catalog.py` from `<campus-pc>` (or `<lab-pc>`) so the tenant gets a standardized quota tier (`standard`, `pipeline`, or `dev` — see [service_catalog.md](service_catalog.md)):

1. **Export provider admin credentials:**
   ```bash
   export VDC_API=http://<lab-pc>:36100
   export VDC_USER=admin
   export VDC_PASS='<provider-admin-password>'
   ```
2. **Verify flavors and catalog are synced:**
   ```bash
   python3 provider/manage_catalog.py check
   ```
3. **Create the tenant and its initial tenant-admin account:**
   ```bash
   python3 provider/manage_catalog.py onboard <tenant-name> \
     --admin <tenant-admin-user> \
     --password '<initial-password>' \
     --tier standard     # or pipeline / dev
   ```
   *(This calls `POST /provider/tenants`, sets the tier quota via `PUT /provider/tenants/<name>/quota`, and creates the `consumer` admin user via `POST /provider/users`.)*
4. **Confirm the tenant network and subnet on `<lab-pc>`:**
   ```bash
   sudo ./cluster.sh hubctl tenants | grep -E 'TENANT|<tenant-name>'
   ```
5. **Hand off to the customer (without touching their tenant):**
   - Portal URL: `http://<lab-pc>:8080/`
   - Cloud API `/docs`: `http://<lab-pc>:36100/docs`
   - Username & temporary password (plus `provider/service_catalog.md`)
6. **Record the onboarding** in `provider/team-log.md`.

---

## Procedure 4: Recover After a Laptop Is Lost (Unplugged Mid-Demo — Target < 5 Minutes)

> **Scenario:** A worker laptop (`<laptop-2>`..`<laptop-5>`) is suddenly unplugged (power lost or Ethernet cable pulled). `<lab-pc>` (the hub host) stays up. Control-plane services (`hub`, Cloud API, Portal, Container Service, Meter) remain available.

### Phase A — Detect the Failure (~0:00 to 0:40)

1. **Check node health on `<lab-pc>`** (spokes miss 3 × 10s polls = ~30s before `hub` marks them `NotReady`):
   ```bash
   sudo ./cluster.sh hubctl nodes
   ```
   Look for `STATUS = NotReady` on the lost laptop's spokes (e.g., `hv201`, `hv202`).
2. **Identify affected guests on those spokes:**
   ```bash
   sudo ./cluster.sh hubctl vms
   ```
   Note which VMs belong to IaaS tenants, which are `ctr-<tenant>-*` container hosts, and whether `paasctrl` was affected.

### Phase B — Restore PaaS & SaaS Availability (~0:40 to 2:30)

1. **If `paasctrl` (PaaS API VM) was on the lost spoke:** rebuild it declaratively from `<campus-pc>` using IaC (or call `paas.py` in direct mode with `VDC_API`/`VDC_USER`/`VDC_PASS` while `paasctrl` rebuilds):
   ```bash
   # On <campus-pc>:
   export VDC_API=http://<lab-pc>:36100
   export VDC_USER=<paas-user>
   export VDC_PASS='<paas-password>'
   export PAAS_TOKEN='<paas-token>'
   export IAC_LAB=/opt/cloud2023/iac-lab
   # Remove unreachable paasctrl record from Cloud API so vdc.py recreates it on a healthy spoke:
   python3 -c 'import sys; sys.path.insert(0,"provider"); from vdc_client import Vdc; v=Vdc.from_env(); v.wait(v.api("DELETE","/tenant/vms/paasctrl"),"api")'
   ./paas/iac/bootstrap.sh
   ```
2. **Heal every affected PaaS application** (e.g. `saas` and any demo app) from `<campus-pc>`:
   ```bash
   python3 paas/paas.py heal saas
   ```
   **What `paas.py heal` does automatically (using only the Container Service API):**
   - Queries `GET /addon/containers?state=true` and `GET /addon/containers/hosts`.
   - Immediately removes dead upstreams from any surviving `<app>-router` so traffic stops hitting the dead host.
   - Deletes dead container records and removes dead/empty `ctr-*` container hosts (`DELETE /addon/containers/hosts/<name>`).
   - Recreates lost replicas on healthy spokes (because `hub` excludes `NotReady` spokes from `spread` placement; retries automatically if `hub` is still transitioning the spoke to `NotReady`).
   - Reloads (or recreates on the same campus port) `<app>-router`.
3. **If `vdc-containers` still marks a lost host `ready` before the spoke times out**, wait ~30s until `hubctl nodes` shows `NotReady`, then re-run `python3 paas/paas.py heal <app>`.
   - If a dead `ctr-*` VM record blocks tenant quota in the Cloud API after the spoke is `NotReady`, clean up the orphaned VM record via the Cloud API (`DELETE /tenant/vms/<ctr-name>`) or as provider (`sudo ./cluster.sh hubctl vm del <ctr-name>`), then re-run `paas.py heal <app>`.

### Phase C — Verify Service Recovery (~2:30 to 3:30)

1. **Check app status and campus URL from `<campus-pc>`:**
   ```bash
   python3 paas/paas.py list
   curl -fsS http://<lab-pc>:<campus-port>/health
   ```
2. **Verify multi-tenant isolation & zero data loss on `saas`:**
   ```bash
   python3 saas/deploy.py smoke http://<lab-pc>:<campus-port> --e2e-isolation
   ```
3. **Confirm all surviving container hosts are `ready` on healthy spokes:**
   ```bash
   sudo ./cluster.sh hubctl vms
   ```

### Phase D — Recover Any Plain IaaS Tenant VMs (If Needed)

- For declarative tenants managed by `vdc.py`: delete the unreachable VM record (`DELETE /tenant/vms/<name>`) and re-run `python3 vdc.py apply -f tenant.yaml -y` followed by `inventory.py` and `ansible-playbook site.yml`.
- For unmanaged test VMs: `sudo ./cluster.sh hubctl vm del <name>` and recreate on a healthy spoke.

### Phase E — Re-Join the Laptop When Plugged Back In

1. **If only the cable was unplugged (laptop stayed powered on):** reconnect the cable. Within 10–20 seconds `lab-agent` polls `hub` and both spokes return to `STATUS = Ready` in `hubctl nodes`.
2. **If the laptop lost power:** power it on. With `autostart on`, `vdc-cluster.service` automatically brings up `br-under`, starts `hv<ID>01..02`, and rejoins `hub`.
   - If `autostart` was off, run on the returning laptop:
     ```bash
     cd ~/vdc-cluster
     sudo ./cluster.sh boot
     sudo ./cluster.sh mtu-check
     ```
3. **Clean up any orphaned libvirt domains on the returning spoke (critical if the laptop only lost its network cable rather than power):** if a replacement VM was already created on a surviving spoke while this laptop was unreachable, the old libvirt domain may still be running locally on the returning spoke and could cause an IP conflict on the tenant subnet. Inspect and remove any stale domain not assigned to that spoke in `hubctl vms`:
   ```bash
   # On <lab-pc>: compare hubctl vms against local virsh domains on the returning spoke
   sudo ./cluster.sh hubctl vms
   sudo ./cluster.sh hubctl exec hv<ID>01 virsh list --all
   # For any orphaned domain <vm> no longer assigned to hv<ID>01:
   sudo ./cluster.sh hubctl exec hv<ID>01 sh -c 'virsh destroy <vm> 2>/dev/null || true; virsh undefine <vm> 2>/dev/null || true; rm -f /var/lib/libvirt/images/<vm>.qcow2 /var/lib/libvirt/images/<vm>-seed.iso'
   ```
4. **Record the incident, recovery duration, and outcome** in `provider/team-log.md`.

---

## Procedure 5: Clean Cluster Shutdown & Reboot

1. **Shut down worker laptops first** (`PC 2..5`):
   ```bash
   cd ~/vdc-cluster
   sudo ./cluster.sh shutdown
   ```
2. **Shut down `<lab-pc>` (PC 1) last:**
   ```bash
   cd ~/cloud2023/vdc-cluster
   sudo ./cluster.sh shutdown
   ```
3. **Bring the cluster back up** (either automatically via `autostart on` at boot, or manually):
   - `<lab-pc>`: `sudo ./cluster.sh boot`
   - `PC 2..5`: `sudo ./cluster.sh boot`
   - Confirm: `sudo ./cluster.sh hubctl nodes` shows `10/10` `Ready`, `sudo ./cluster.sh edge status` lists all ports, and `systemctl is-active vdc-containers vdc-portal vdc-meter` returns `active`.

---

## Procedure 6: CI Runner and Local Edge on the Hub Host

The GitHub Actions runner `lab-pc-runner` (labels `self-hosted, vdc`) runs on `<lab-pc>` as the hub
host's user, in `~/actions-runner`, as the systemd service
`actions.runner.<owner>-<repo>.lab-pc-runner`. Docker, Ansible (`community.general`) and Python are
already on that PC. Repository variables: `VDC_API=http://<lab-pc>:36100`,
`PAAS_URL=http://<lab-pc>:<paas campus port>`, `IAC_LAB=<kit>/iac-lab`; secrets: `VDC_USER`,
`VDC_PASS`, `PAAS_TOKEN`, `SAAS_SECRET`, `VDC_SSH_KEY` (the private half of
`~/.ssh/vdc_paas_ed25519`, the dedicated IaC key without passphrase — never a personal key).

The edge's campus ports are DNAT rules in `PREROUTING`, so they only apply to traffic that arrives
from the campus network, not to programs on `<lab-pc>` itself. One rule lets the runner use the same
campus addresses as any outside client (the kit is not changed; `edge sync` keeps refilling the
chain):

```bash
sudo iptables -t nat -C OUTPUT -d <lab-pc>/32 -p tcp -m comment --comment vdc-local-edge -j VDC-EDGE 2>/dev/null \
  || sudo iptables -t nat -I OUTPUT -d <lab-pc>/32 -p tcp -m comment --comment vdc-local-edge -j VDC-EDGE
```

Run it again after a reboot of `<lab-pc>` (after `./cluster.sh edge up`). Before `edge down`, remove
it (`iptables -t nat -D OUTPUT ...` with the same arguments), otherwise the kit cannot delete the
now-referenced `VDC-EDGE` chain.

Check: `systemctl is-active actions.runner.*lab-pc-runner*`, the runner shows *online* under
Settings → Actions → Runners, and `curl http://<lab-pc>:<paas campus port>/health` from `<lab-pc>`
answers `200`.

## Troubleshooting Quick Reference

| Symptom | Cause | Fix |
|---|---|---|
| `state/trace.d/ip: No such file or directory` | Two `cluster.sh` commands ran at once on the same host | Wait for the first command to exit; if `vdc-cluster.service` failed, run `sudo systemctl start vdc-cluster.service` |
| `mtu-check` fails on worker | Underlay switch drops >1500B frames or `enp6s19` has an IP | Remove IP from uplink NIC, verify switch MTU `1600`, re-run `sudo ./cluster.sh net-up` |
| Spoke stays `NotReady` | Cable unplugged, `br-under` down, or `lab-agent` stopped | On worker: `sudo ./cluster.sh list`, `sudo ./cluster.sh mtu-check`, `sudo ./cluster.sh ssh hv<ID>01 lab-agent status` |
| `ssh -p 460xx` warns host key changed | Port reused by a recreated VM | `ssh-keygen -R "[<lab-pc>]:460xx"` (Ansible uses `.vdc_known_hosts`; remove stale file before rerun) |
| Jump host `45222` times out to spoke guests | Known kit `lab_fw` `skuid` Geneve bug (Rule 1: do not patch kit) | Use direct per-guest SSH port `ssh -p 460xx <user>@<lab-pc>` from `GET /tenant/access` |
| `paas.py` router reload falls back to recreate | Known kit `vdc-host` `need()` arg-count bug (Rule 1: do not patch kit) | Handled automatically by `paas/router.py` (`ensure_router()` recreates router on same campus port) |
