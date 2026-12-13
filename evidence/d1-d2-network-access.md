# Evidence: Network and Access Verification (D1 / D2)

**Date:** 2026-12-13  
**Role:** Network and Access (`nas`)  
**Characteristic:** Broad Network Access (IaaS & CaaS)  
**Test origin:** `<campus-pc>` (outside the `br-under` cluster, inside `<campus-subnet>`) and `<outside-vpn-client>` (outside `<campus-subnet>`).  
*(Real campus/external IP addresses are masked per project rules.)*

## Summary Matrix

| Check | Origin | Result | Details |
| :--- | :--- | :--- | :--- |
| Cloud API `/docs` (`:36100`) | `<campus-pc>` | **PASS** | `HTTP 200` |
| Web Portal (`:8080`) | `<campus-pc>` | **PASS** | `HTTP 200`, configured with `--public-api http://<lab-pc>:36100` |
| Container Service `/health` (`:8091`) | `<campus-pc>` | **PASS** | `{"ok": true}` |
| Underlay 1600-byte MTU (`/carrier/underlay`) | `<lab-pc>` | **PASS** | `10/10` nodes `Ready` (`hub`, `hv101`, `hv201..202`, `hv301..302`, `hv401..402`, `hv501..502`); `mtu-check: 1600-byte frames reach 10.20.0.2: ok` |
| Guest SSH port (`46002`, key auth) | `<campus-pc>` | **PASS** | Reached `nv-vm1` (`10.103.20.10`, hosted on `hv202`); internet `1.1.1.1` reachable |
| Guest SSH password rejection (`GUEST_SSH_PASSWORD=no`) | `<campus-pc>` | **PASS** | `Permission denied (publickey,keyboard-interactive)` (`rc=255`) |
| Cross-tenant isolation (guest → other tenant) | Inside `nv-vm1` | **PASS** | `ping 10.102.20.10` blocked by `hub` `lab_fw` |
| Cross-tenant isolation (jump host `45222` → other tenant) | `<campus-pc>` | **PASS** | `channel 0: open failed: connect failed: Connection refused` |
| Web Console (`POST /tenant/vms/nv-vm1/console`) | `<campus-pc>` | **PASS** | `http://<lab-pc>:36100/console/<id>/` returned `HTTP 200`; direct `ttyd` `:45300` responded (`401` requiring `direct_login`) |
| Container `nginx:alpine` campus port (`47000`) | `<campus-pc>` | **PASS** | `http://<lab-pc>:47000/` returned `HTTP 200 OK` |
| `EDGE_ALLOW=<campus-subnet>` enforcement | `<outside-vpn-client>` | **PASS** | TCP connections to `:45022`, `:45222`, `:46000`, `:47000` timed out / dropped |
| Jump host (`45222`) → guest on spoke (`hv202`) | `<campus-pc>` | **KIT BUG** | Timed out (`0` Geneve UDP/6081 packets left `hub` `eth1` due to `meta skuid` rule in `lab_fw` `output` chain; documented for lecturer without patching kit) |

## Sanitized Command Outputs

### 1. Edge Status While Test VM and Container Were Active
```text
campus NIC  eth0 (<lab-pc>)       allowed from <campus-subnet>
hub ssh     ssh -p 45022 root@<lab-pc>
jump host   ssh -J t-<tenant>@<lab-pc>:45222 <user>@<guest>
consoles    <lab-pc>:45300-45399 -> 10.20.0.2 (hubctl consoles)
guest ssh   nv-vm1         ssh -p 46002 <user>@<lab-pc>   -> 10.103.20.10:22
guest ssh   ctr-netverif-1 ssh -p 46003 <user>@<lab-pc>   -> 10.103.20.11:22
tenant port netverify      <lab-pc>:47000/tcp   -> 10.103.20.11:20000
routes      10.100.20.0/24 10.101.20.0/24 10.102.20.0/24 10.103.20.0/24
```

### 2. Guest SSH, Internet & Cross-Tenant Isolation (from `<campus-pc>`)
```text
$ ssh -p 46002 alpine@<lab-pc> 'hostname && ping -c1 1.1.1.1 && ping -c1 10.102.20.10'
hostname: nv-vm1
internet_ping: OK
cross_tenant_ping: BLOCKED

$ ssh -p 46002 -o PreferredAuthentications=password -o PubkeyAuthentication=no alpine@<lab-pc> true
alpine@<lab-pc>: Permission denied (publickey,keyboard-interactive).
```

### 3. Container Service (`nginx:alpine` on Campus Port `47000`)
```text
$ curl -s -i http://<lab-pc>:47000/ | head -n 6
HTTP/1.1 200 OK
Server: nginx/1.31.11
Content-Type: text/html
```

### 4. `EDGE_ALLOW` Enforcement (Outside `<campus-subnet>`)
```text
outside -> :45022 BLOCKED_BY_EDGE_ALLOW
outside -> :45222 BLOCKED_BY_EDGE_ALLOW
outside -> :46000 BLOCKED_BY_EDGE_ALLOW
outside -> :47000 BLOCKED_BY_EDGE_ALLOW
```

### 5. Kit Bug Evidence (Jump Host `45222`: Local `hub` Guest vs Spoke Guest)
```text
# Controlled A/B test on <hub> (Linux 6.18.67-0-virt, same tenant testing-tenant 10.102.20.0/24):
root# su -s /bin/sh t-testing-tenant -c "nc -zv -w 2 10.102.20.10 22"   # cirros1 on hub
Connection to 10.102.20.10 22 port [tcp/ssh] succeeded!

root# nc -zv -w 2 10.102.20.11 22                                        # cirros2 on hv201
Connection to 10.102.20.11 22 port [tcp/ssh] succeeded!

root# su -s /bin/sh t-testing-tenant -c "nc -zv -w 2 10.102.20.11 22"   # cirros2 on hv201
nc: connect to 10.102.20.11 port 22 (tcp) timed out: Operation in progress

# On br-t103 (nv-vm1 on hv202), tcpdump -ni br-t103 shows SYN leaving br-t103, while
# tcpdump -ni eth1 udp port 6081 captures 0 packets because the Geneve-encapsulated packet
# retains skb->sk (tenant skuid) and hits `meta skuid <uid> ct state new reject` in lab_fw output.
```

### 6. Full Cluster Underlay & Nodes Ready (10/10 Nodes)
```text
NAME     IP             MAC               STATUS    GUESTS RAM FREE/TOTAL
hub      10.20.0.2      52:54:00:20:00:02 Ready     1      1209/1977 MB
hv101    10.20.1.101    52:54:00:21:01:01 Ready     0      3414/3926 MB
hv201    10.20.2.101    52:54:00:21:02:01 Ready     1      1209/1977 MB
hv202    10.20.2.102    52:54:00:21:02:02 Ready     0      1465/1977 MB
hv301    10.20.3.101    52:54:00:21:03:01 Ready     0      1465/1977 MB
hv302    10.20.3.102    52:54:00:21:03:02 Ready     0      1465/1977 MB
hv401    10.20.4.101    52:54:00:21:04:01 Ready     0      1465/1977 MB
hv402    10.20.4.102    52:54:00:21:04:02 Ready     0      1465/1977 MB
hv501    10.20.5.101    52:54:00:21:05:01 Ready     0      1465/1977 MB
hv502    10.20.5.102    52:54:00:21:05:02 Ready     0      1465/1977 MB
```
