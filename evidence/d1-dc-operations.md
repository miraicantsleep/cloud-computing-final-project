# Evidence: DC Operations & Resource Pooling (D1)

**Date:** 2026-12-15  
**Role:** DC Operations (`nab`)  
**Characteristic:** **Resource Pooling** (IaaS / Hypervisor Layer)  
**Test origin:** `<lab-pc>` (host 1) and `<laptop-2>`..`<laptop-5>` (hosts 2–5).  
*(Real campus IP addresses, passwords, and tokens are masked per Rule 6.)*

---

## 1. Summary Matrix

| Check | Scope | Result | Details |
|---|---|---|---|
| Cluster membership (`hubctl nodes`) | `<lab-pc>` + `<laptop-2..5>` | **PASS** | `10/10` nodes `Ready` (`hub`, `hv101`, `hv201..202`, `hv301..302`, `hv401..402`, `hv501..502`) |
| Underlay 1600-byte MTU (`cluster.sh mtu-check`) | All 5 hosts (`PC 1–5`) | **PASS** | `1600-byte frames reach 10.20.0.2: ok` on every host |
| Reboot persistence (`cluster.sh autostart on`) | All 5 hosts (`PC 1–5`) | **PASS** | `vdc-cluster.service` enabled and `active` on all 5 hosts |
| Hardware virtualization (nested KVM) | All 5 hosts (`PC 1–5`) | **PASS** | `/dev/kvm` present, `nested=Y`; all tenant guests launch with `[kvm]` |
| Test guest on **every** laptop (Phase 1 exit check) | `hv101`, `hv201`, `hv301`, `hv401`, `hv501` | **PASS** | 5 CirrOS guests (`dc-pc1`..`dc-pc5`) placed on all 5 laptops in tenant `dcverify` (`10.199.20.0/24`) |
| Cross-laptop Geneve overlay reachability | `hub` → all 5 guests | **PASS** | `ping` succeeded to `10.199.20.10`..`10.199.20.14` across 9 Geneve tunnels (`g199-hv*`) |
| Post-test cleanup | `<lab-pc>` | **PASS** | All 5 test guests and temporary tenant `dcverify` removed cleanly |

---

## 2. Host-ID and Address Plan

See [../provider/dc_operations.md](../provider/dc_operations.md) for the complete capacity table and configuration diff ([../provider/cluster.conf.changes](../provider/cluster.conf.changes)).

| Host | Role | Host ID | Underlay IP | Uplink NIC | Nodes |
|---|---|---:|---|---|---|
| `<lab-pc>` | Main | `1` | `10.20.1.1` | `enp6s19` | `hub` (`10.20.0.2`), `hv101` (`10.20.1.101`) |
| `<laptop-2>` | Worker | `2` | `10.20.2.1` | `enp6s19` | `hv201` (`10.20.2.101`), `hv202` (`10.20.2.102`) |
| `<laptop-3>` | Worker | `3` | `10.20.3.1` | `enp6s19` | `hv301` (`10.20.3.101`), `hv302` (`10.20.3.102`) |
| `<laptop-4>` | Worker | `4` | `10.20.4.1` | `enp6s19` | `hv401` (`10.20.4.101`), `hv402` (`10.20.4.102`) |
| `<laptop-5>` | Worker | `5` | `10.20.5.1` | `enp6s19` | `hv501` (`10.20.5.101`), `hv502` (`10.20.5.102`) |

---

## 3. Sanitized Live Outputs

### 3.1 Autostart & 1600-Byte MTU Across All 5 Hosts
```text
<lab-pc>   (host 1): vdc-cluster.service=active | mtu-check: 1600-byte frames reach 10.20.0.2: ok
<laptop-2> (host 2): vdc-cluster.service=active | mtu-check: 1600-byte frames reach 10.20.0.2: ok
<laptop-3> (host 3): vdc-cluster.service=active | mtu-check: 1600-byte frames reach 10.20.0.2: ok
<laptop-4> (host 4): vdc-cluster.service=active | mtu-check: 1600-byte frames reach 10.20.0.2: ok
<laptop-5> (host 5): vdc-cluster.service=active | mtu-check: 1600-byte frames reach 10.20.0.2: ok
```

### 3.2 Test Guest Running on Every Laptop (Phase 1 Resource Pooling Verification)
```text
$ sudo ./cluster.sh hubctl tenant add dcverify 199 10.199.20.0/24
tenant dcverify: VNI 199, subnet 10.199.20.0/24, gateway 10.199.20.1, internet on, jump account t-dcverify, 9 spoke tunnel(s)

$ sudo ./cluster.sh hubctl vm add dcverify dc-pc1 hv101 --mem 256
guest dc-pc1 (tenant dcverify, cirros, 10.199.20.10/24) started on hv101 [kvm]
$ sudo ./cluster.sh hubctl vm add dcverify dc-pc2 hv201 --mem 256
guest dc-pc2 (tenant dcverify, cirros, 10.199.20.11/24) started on hv201 [kvm]
$ sudo ./cluster.sh hubctl vm add dcverify dc-pc3 hv301 --mem 256
guest dc-pc3 (tenant dcverify, cirros, 10.199.20.12/24) started on hv301 [kvm]
$ sudo ./cluster.sh hubctl vm add dcverify dc-pc4 hv401 --mem 256
guest dc-pc4 (tenant dcverify, cirros, 10.199.20.13/24) started on hv401 [kvm]
$ sudo ./cluster.sh hubctl vm add dcverify dc-pc5 hv501 --mem 256
guest dc-pc5 (tenant dcverify, cirros, 10.199.20.14/24) started on hv501 [kvm]

ping 10.199.20.10 from hub: OK
ping 10.199.20.11 from hub: OK
ping 10.199.20.12 from hub: OK
ping 10.199.20.13 from hub: OK
ping 10.199.20.14 from hub: OK
```

### 3.3 `hubctl vms` and `hubctl nodes` While Guests Ran on All 5 Laptops
```text
GUEST          TENANT         NODE     IMAGE      ADDRESS          RAM    STATE
cirros1        testing-tenant hub      cirros     10.102.20.10     256    running
cirros2        testing-tenant hv201    cirros     10.102.20.11     256    running
paasctrl       paas           hv101    alpine     10.103.20.10     512    running
ctr-paas-1     paas           hv101    alpine     10.103.20.11     1024   running
ctr-paas-2     paas           hv202    alpine     10.103.20.12     1024   running
dc-pc1         dcverify       hv101    cirros     10.199.20.10     256    running
dc-pc2         dcverify       hv201    cirros     10.199.20.11     256    running
dc-pc3         dcverify       hv301    cirros     10.199.20.12     256    running
dc-pc4         dcverify       hv401    cirros     10.199.20.13     256    running
dc-pc5         dcverify       hv501    cirros     10.199.20.14     256    running

NAME     IP             MAC               STATUS    GUESTS RAM FREE/TOTAL
hub      10.20.0.2      52:54:00:20:00:02 Ready     1      1209/1977 MB
hv101    10.20.1.101    52:54:00:21:01:01 Ready     3      1622/3926 MB
hv201    10.20.2.101    52:54:00:21:02:01 Ready     2      953/1977 MB
hv501    10.20.5.101    52:54:00:21:05:01 Ready     1      1209/1977 MB
hv301    10.20.3.101    52:54:00:21:03:01 Ready     1      1209/1977 MB
hv401    10.20.4.101    52:54:00:21:04:01 Ready     1      1209/1977 MB
hv302    10.20.3.102    52:54:00:21:03:02 Ready     0      1465/1977 MB
hv202    10.20.2.102    52:54:00:21:02:02 Ready     1      441/1977 MB
hv402    10.20.4.102    52:54:00:21:04:02 Ready     0      1465/1977 MB
hv502    10.20.5.102    52:54:00:21:05:02 Ready     0      1465/1977 MB

TENANT           VNI    SUBNET             GATEWAY         INTERNET GUESTS HUB-TUNNELS
dcverify         199    10.199.20.0/24     10.199.20.1     on       5      g199-hv101 g199-hv201 g199-hv202 g199-hv301 g199-hv302 g199-hv401 g199-hv402 g199-hv501 g199-hv502
```

### 3.4 Provider API Verification (`provider/verify_dc_operations.py` from `<campus-pc>`)
```text
$ VDC_API=http://<lab-pc>:36100 VDC_USER=admin VDC_PASS=<redacted> \
    python3 provider/verify_dc_operations.py --spread-test --mask-host
[PASS] Nodes Ready: 10/10 across 5 hosts (PC1:2, PC2:2, PC3:2, PC4:2, PC5:2)
[PASS] Pooled capacity: free=13527 MB / total=21719 MB (active guests=5)
[PASS] Resource pooling spread test: placed {'dcvmc83f1': 'hv301', 'dcvmc83f2': 'hv401', 'dcvmc83f3': 'hv501'} across 3 distinct host(s)
```

### 3.5 Local Unit Tests
```text
$ python -m unittest discover -s provider -p "test_*.py" -v
Ran 9 tests in 0.019s

OK
```
