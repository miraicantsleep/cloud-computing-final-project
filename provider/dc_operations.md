# DC Operations — Host-ID Plan, Capacity, and Resource Pooling (Part 1 — Role 1)

**Owner:** `nab` (Role 1 — DC Operations)  
**NIST Characteristic Proven:** **Resource Pooling**  
*(Real campus IP addresses, passwords, and tokens are masked per Rule 6.)*

---

## 1. Host-ID and Address Plan

Five cluster hosts form the physical/hypervisor pool behind a single shared underlay switch (`br-under`, `10.20.0.0/16`, MTU `1600`, static addressing). A sixth machine (`<campus-pc>`) stays outside the cluster to act as the external customer workstation, Ansible/IaC controller, load generator, and GitHub Actions self-hosted runner.

| Host | Role | Host ID | Underlay Bridge IP | Uplink NIC | Nodes Hosted | Node Underlay IP | Node MAC |
|---|---|---:|---|---|---|---|---|
| `<lab-pc>` (PC 1) | Main (fixed) | `1` | `10.20.1.1/16` | `enp6s19` | `hub` | `10.20.0.2` | `52:54:00:20:00:02` |
| `<lab-pc>` (PC 1) | Main (fixed) | `1` | `10.20.1.1/16` | `enp6s19` | `hv101` | `10.20.1.101` | `52:54:00:21:01:01` |
| `<laptop-2>` (PC 2) | Worker (pullable) | `2` | `10.20.2.1/16` | `enp6s19` | `hv201`, `hv202` | `10.20.2.101`, `10.20.2.102` | `52:54:00:21:02:01`, `:02` |
| `<laptop-3>` (PC 3) | Worker (pullable) | `3` | `10.20.3.1/16` | `enp6s19` | `hv301`, `hv302` | `10.20.3.101`, `10.20.3.102` | `52:54:00:21:03:01`, `:02` |
| `<laptop-4>` (PC 4) | Worker (pullable) | `4` | `10.20.4.1/16` | `enp6s19` | `hv401`, `hv402` | `10.20.4.101`, `10.20.4.102` | `52:54:00:21:04:01`, `:02` |
| `<laptop-5>` (PC 5) | Worker (pullable) | `5` | `10.20.5.1/16` | `enp6s19` | `hv501`, `hv502` | `10.20.5.101`, `10.20.5.102` | `52:54:00:21:05:01`, `:02` |
| `<campus-pc>` | External client / CI runner | — | None (outside cluster) | — | None | — | — |

### Address Allocation Rules
- **Underlay (`10.20.0.0/16`, MTU `1600`, `IP_MODE=static`):**
  - `10.20.0.2`: `hub` VM (control plane, DNS, DHCP, tenant gateway, NAT, Geneve hub).
  - `10.20.<ID>.1`: lab PC host bridge `br-under`.
  - `10.20.<ID>.<100+NN>`: spoke `hv<ID><NN>` (e.g., `hv302` = `10.20.3.102`).
  - `10.20.0.3–10.20.0.99`: reserved for optional bare-metal spokes.
- **Tenant Overlays (`CLOUD_VNI_MIN=100`, `CLOUD_VNI_MAX=254`, `TENANT_MTU=1500`):**
  - Each tenant gets an automatic VNI `100..254` and subnet `10.<vni>.20.0/24` (`.1` gateway on `hub`, `.2–.9` reserved, `.10+` allocated to guests via DHCP).
  - Current persistent tenants: `dev` (VNI `100`), `pipeline` (VNI `101`), `testing-tenant` (VNI `102`), `paas` (VNI `103`).

---

## 2. Pooled Spoke Capacity

Each node reserves `GUEST_HOST_RESERVE=512 MB` for its own Alpine kernel and hypervisor stack (libvirt + QEMU + `lab-agent`). Remaining memory is pooled cluster-wide and scheduled transparently across all 5 hosts using `SCHED_MODE=active` with `SCHED_DEFAULT=spread`.

| Host | Host Hardware (vCPU / RAM / Disk) | Nodes | Node Configured RAM | Node Reported Total RAM | Allocatable Guest RAM (Idle) |
|---|---|---|---|---:|---:|
| `<lab-pc>` (PC 1) | 6 vCPU / 10 GB / 80 GB | `hub`, `hv101` | 2048 MB + 4096 MB | 1977 + 3926 MB | 1465 + 3414 MB = **4879 MB** |
| `<laptop-2>` (PC 2) | 4 vCPU / 6 GB / 40 GB | `hv201`, `hv202` | 2048 MB × 2 | 1977 MB × 2 | 1465 × 2 = **2930 MB** |
| `<laptop-3>` (PC 3) | 4 vCPU / 6 GB / 40 GB | `hv301`, `hv302` | 2048 MB × 2 | 1977 MB × 2 | 1465 × 2 = **2930 MB** |
| `<laptop-4>` (PC 4) | 4 vCPU / 6 GB / 40 GB | `hv401`, `hv402` | 2048 MB × 2 | 1977 MB × 2 | 1465 × 2 = **2930 MB** |
| `<laptop-5>` (PC 5) | 4 vCPU / 6 GB / 40 GB | `hv501`, `hv502` | 2048 MB × 2 | 1977 MB × 2 | 1465 × 2 = **2930 MB** |
| **Total Cluster Pool** | **22 vCPU / 34 GB / 240 GB** | **10 nodes (1 hub + 9 spokes)** | **22,528 MB** | **21,719 MB** | **16,599 MB (~16.2 GiB)** |

### Capacity Sizing Rationale
- **Control plane isolation:** `<lab-pc>` runs `hub`, `hv101` (4096 MB), Cloud API (`:36100`), `vdc-containers` (`:8091`), `vdc-portal` (`:8080`), and `vdc-meter`. Worker laptops (`PC 2–5`) hold **zero** control-plane state and can be unplugged at any moment without taking down the control plane.
- **Container-host spread:** A `container-host` VM requires `1024 MB` RAM (`768 MB` usable after `256 MB` Docker host reserve). Every 2048 MB spoke (`1465 MB` free) fits one `1024 MB` `container-host` VM cleanly, while `spread` placement ensures multiple container hosts land on **different spokes and different laptops**.
- **Nested KVM:** Verified enabled on all 5 hosts (`/dev/kvm` present, `/sys/module/kvm_intel/parameters/nested = Y`, persisted via `/etc/modprobe.d/kvm-nested.conf`), so tenant guests run under hardware acceleration (`[kvm]`).

---

## 3. Configuration Changes (`cluster.conf`) and Autostart

Per Rule 1, `cluster.sh`, `hubctl`, and the Cloud API code are untouched. All provider-level configuration changes live in `cluster.conf` (sanitized diff in [cluster.conf.changes](cluster.conf.changes)):

| Setting | Kit Default | Production Value | Reason |
|---|---|---|---|
| `GUEST_SSH_PASSWORD` | `yes` | `no` | Enforce SSH key-only authentication on campus-exposed guest ports (`46000–46999`) |
| `EDGE_ALLOW` | `0.0.0.0/0` | `<campus-subnet>` | Restrict forwarded campus ports to campus/VPN ranges |
| `SPOKE_MEM` (main PC) | `2048` | `4096` | Give `hv101` headroom for `paasctrl` + container host alongside `hub` |
| `SCHED_MODE` | `shadow` | `active` | Let the placement plug-in decide guest placement |
| `SCHED_DEFAULT` | `spread` | `spread` | Distribute guests and `ctr-*` container hosts across distinct spokes/laptops |

### Reboot Persistence (`autostart`)
- `sudo ./cluster.sh autostart on` is enabled on **all 5 hosts** (`PC 1–5`), installing `/etc/systemd/system/vdc-cluster.service`.
- On host reboot, `PC 1` restores `br-under`, `hub`, `hv101`, `edge`, and the Cloud API in order; `PC 2–5` restore `br-under` and their spokes (`hv201..502`), which automatically rejoin `hub` regardless of boot order.
- Companion services on `<lab-pc>` (`vdc-containers.service`, `vdc-portal.service`, `vdc-meter.service`) are enabled via systemd.

---

## 4. How Resource Pooling Is Proven

1. **Multi-host hardware pool behind one API:** Ten nodes across 5 distinct Linux hosts expose a single `16.2 GiB` schedulable compute pool via `GET /provider/nodes` and `hubctl nodes`. Tenants request VMs (`flavor: tiny|small|medium`) or containers without knowing or choosing which physical laptop runs them.
2. **Location-independent networking:** Tenant subnets (`10.<vni>.20.0/24`) span all 9 spokes via L2 Geneve tunnels (`g<vni>-hv*`) over the `1600`-byte MTU underlay. A tenant guest on `hv101` (`<lab-pc>`) communicates seamlessly at L2/L3 with guests on `hv201`, `hv301`, `hv401`, and `hv501` (`<laptop-2>`..`<laptop-5>`).
3. **Reproducible verification:** Run [verify_dc_operations.py](verify_dc_operations.py) on `<lab-pc>` to verify 10/10 nodes Ready, 1600-byte underlay MTU, autostart status, and live test-guest placement across all 5 laptops simultaneously. See [../evidence/d1-dc-operations.md](../evidence/d1-dc-operations.md).

---

## 5. Trust Model & Single Points of Failure (Operational Notes)

- **Trust model:** Every worker laptop receives `vdc-host-bundle.tar`, which contains the cluster join token (`state/token`) and lab SSH key (`state/id_lab`), and root on a worker laptop can inspect bridged/Geneve traffic for guests running on its local spokes. A production provider would replace the shared join token with short-lived per-host mTLS bootstrap certificates, encrypt the underlay (IPsec/WireGuard between all hosts, not only remote ones), isolate management and tenant planes, and enforce host attestation / RBAC so individual host operators never hold cluster-wide credentials.
- **Single points of failure (SPOFs):**
  1. **`hub` VM** (control plane, IPAM/DHCP, tenant L3 gateway/NAT, Geneve hub) — highest priority to fix first via an active/passive `hub` pair with VRRP/keepalived and replicated SQLite/PostgreSQL state, or full-mesh EVPN/BGP-VXLAN so spoke-to-spoke traffic does not hair-pin through `hub`.
  2. **`<lab-pc>` (hub host)** — hosts `hub`, Cloud API, portal, containers service, meter, and edge NAT; mitigating requires moving control-plane services to a 3-node cluster with a virtual edge IP.
  3. **Underlay Ethernet switch** — mitigated with redundant dual-NIC LACP/MLAG switches or WireGuard overlay fallback (`--wg`).
