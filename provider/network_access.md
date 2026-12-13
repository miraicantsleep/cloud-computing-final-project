# Network and Access (Part 1 — Role 2)

Role 2 owns the edge gateway, `EDGE_ALLOW`, campus port forwarding, jump host, web consoles, and verification of external access from `<campus-pc>` (proving the **Broad Network Access** characteristic).

## 1. Three-Layer Network Architecture

1. **Underlay (`br-under`, `10.20.0.0/16`, MTU `1600`)**
   - Physical host bridges (`<hub-host>` through `<worker-5>`) linked over `enp6s19` on dedicated L2 switch `vmbr50` (no campus IP on `enp6s19`).
   - MTU `1600` ensures Geneve-encapsulated frames carry standard `1500`-byte tenant packets without fragmentation (`/carrier/underlay` reports `mtu-check: 1600-byte frames reach 10.20.0.2: ok`).

2. **Overlay SDN (`br-t<VNI>` + `gnv<VNI>`)**
   - Each tenant receives an isolated VNI and `/24` subnet (`10.<VNI>.20.0/24`), with the `hub` VM (`.1`) acting as gateway, NAT router, and DHCP/DNS server.
   - `table inet lab_fw` on `hub` drops all inter-tenant traffic (`ip saddr @tenants ip daddr @tenants drop`).

3. **Edge Gateway (`VDC-EDGE` & `VDC-EDGE-FWD` on `<lab-pc>`)**
   - Configured via `cluster.conf` and applied by `sudo ./cluster.sh edge up`:
     - `EDGE=yes`
     - `EDGE_ALLOW=<campus-subnet>` (restricts forwarded ports to campus hosts)
     - `GUEST_SSH_PASSWORD=no` (SSH to guests requires tenant public keys via `POST /tenant/keys`)
   - Forwarded ports on `<lab-pc>`:
     - `45022` → `hub:22` (staff SSH)
     - `45222` → `hub:45222` (tenant jump host `t-<tenant>`)
     - `45300-45399` → `hub:45300-45399` (direct `ttyd` web consoles)
     - `46000-46999` → `<guest>:22` (per-guest SSH port)
     - `47000-47999` → `<guest>:<port>` (tenant & container campus ports)
   - Provider control-plane HTTP endpoints on `<lab-pc>`:
     - `:36100` — Cloud API, `/docs`, and WebSocket console proxy (`/console/<id>/`)
     - `:8080` — `vdc-portal` started with `--public-api http://<lab-pc>:36100 --addon containers=http://127.0.0.1:8091`
     - `:8091` — `vdc-containers`

## 2. Verification Script

Run [verify_network_access.sh](verify_network_access.sh) from `<campus-pc>` using a test tenant account (non-destructive; cleans up its temporary resources afterward):

```bash
export VDC_API=http://<lab-pc>:36100
export VDC_USER=<test-tenant-admin>
export VDC_PASS='<password>'
./provider/verify_network_access.sh
```

## 3. Known Kit Finding: Jump Host (`45222`) to Spoke-Hosted Guests

During verification from `<campus-pc>`, direct guest SSH (`ssh -p 460xx`) worked for all guests, and cross-tenant isolation on the jump host (`t-<tenant>` → another tenant's subnet) was properly refused. However, `ssh -J t-<tenant>@<lab-pc>:45222` only succeeded for guests running locally on `hub`, and timed out for guests scheduled on a **spoke** (`hv201`, `hv202`):

- **Controlled test on `hub` (same tenant `testing-tenant`, VNI `102`, subnet `10.102.20.0/24`):**
  - `t-testing-tenant` → `cirros1` (`10.102.20.10`, hosted on `hub`): **succeeded**
  - `t-testing-tenant` → `cirros2` (`10.102.20.11`, hosted on `hv201`): **timed out**
  - `root` → `cirros2` (`10.102.20.11`, hosted on `hv201`): **succeeded**
- **Cause observed in `hub` (`table inet lab_fw`, `chain output`, hard-coded in `hubctl`):**
  `hubctl` restricts each `t-<tenant>` account using `meta skuid <uid> ct state new ip daddr <tenant-subnet> accept` followed by `meta skuid <uid> ct state new reject`, with no `cluster.conf` toggle. When a guest runs on a spoke, packets leave `br-t<VNI>` into `g<VNI>-<spoke>` and get encapsulated by the kernel Geneve driver (`udp/6081` to the spoke underlay IP) while preserving `skb->sk` (`skuid`). That outer Geneve packet hits `chain output` on `eth1`, does not match the tenant subnet or port `53`, and gets rejected before leaving `eth1` (`tcpdump -ni eth1 udp port 6081` captured `0` packets).
- **Compliance with Rule #1:** The kit (`hubctl`) was **not** patched. Per project rules, this finding (exact commands, outputs, and `logs/`) is documented to be reported to the lecturer. Direct guest SSH ports (`460xx`) do not traverse `hub` `output` with a tenant `skuid` and work normally across all spokes.
