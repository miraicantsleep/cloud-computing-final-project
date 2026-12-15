# Evidence: Service Catalog & On-Demand Self-Service (D1 / D2)

**Date:** 2026-12-13  
**Role:** Service Catalog (`fib`)  
**Characteristic:** On-demand self-service (IaaS & CaaS)  
**Test origin:** `<campus-pc>` (outside `br-under` cluster, inside `<campus-subnet>`)  
*(Real campus IP addresses, passwords, and tokens are masked per project rules.)*

## Summary Matrix

| Check | Origin | Result | Details |
| :--- | :--- | :--- | :--- |
| D1 endpoints (`/docs`, Portal `:8080`, `/addon/addons`) | `<campus-pc>` | **PASS** | `/docs` `HTTP 200`, Portal `HTTP 200`, `addons=['containers']`, `/config.json` points to `http://<lab-pc>:36100` |
| Persistent systemd services (`vdc-containers`, `vdc-portal`) | `<lab-pc>` | **PASS** | Both `enabled` and `active (running)` with `--host-image alpine --host-flavor container-host --max-hosts 4` and `--meter-config` |
| Machine types (`flavors` vs `provider/pricing.json`) | `<campus-pc>` | **PASS** | `tiny` (`$0.0026/hr`), `small` (`$0.0052/hr`), `medium` (`$0.0104/hr`), `container-host` (`$0.00/hr`) |
| OS image catalog (`alpine`, `cirros`) | `<campus-pc>` | **PASS** | `alpine` (`cloud-init`, `min_mem=512 MB`) and `cirros` (`192 MB`) available |
| Provider onboarding & tenant catalog view via Portal | `<campus-pc>` | **PASS** | Onboarded temporary tenant `catva82b` (`standard` quota: `4 VM, 4 vCPU, 2048 MB RAM, 40 GB disk, 5 ports`); Portal `/tenant/flavors` (`4`) and `/tenant/images` (`2`) readable |
| Tenant member self-service | `<campus-pc>` | **PASS** | Tenant admin created member `catusra82b` via `POST /tenant/users` and authenticated via Portal |
| RBAC & cross-tenant isolation | `<campus-pc>` | **PASS** | Tenant calling `/provider/tenants` returned `403`; accessing another tenant's VM returned `404` |
| IaaS self-service via Portal (`alpine` VM) | `<campus-pc>` | **PASS** | Created `catvma82b` (`small` / `alpine`) via Portal; assigned campus SSH port `46002` |
| CaaS `nginx:alpine` via Portal (`expose: ports`) | `<campus-pc>` | **PASS** | Auto-provisioned `ctr-catva82b-1` (`container-host`, `alpine`), exposed `<lab-pc>:47000`, `HTTP 200` (`nginx/1.31.11`), request logged in container stdout |
| Quota enforcement & audit logging | `<campus-pc>` | **PASS** | Exceeding `2048 MB` / `4 vCPU` (`medium` VM while `512 MB` VM + `1024 MB` host active) denied (`5/4 vCPUs, 2560/2048 MB RAM`) with `audit_events=1` |
| Post-test cleanup | `<campus-pc>` | **PASS** | Temporary container, host VM, test VM, member user, and tenant removed; `cloud.db` and `containers.db` restored to clean baseline |

## Sanitized Command Outputs

### 1. Catalog Consistency Check (`provider/manage_catalog.py check` from `<campus-pc>`)
```text
$ VDC_API=http://<lab-pc>:36100 VDC_USER=admin VDC_PASS=<redacted> python3 provider/manage_catalog.py check
[PASS] flavors: 4 match pricing.json
[PASS] images: alpine, cirros
[PASS] vdc-containers: host_image=alpine host_flavor=container-host max_hosts=4 reserve_mb=256
[PASS] vdc-portal: public_api configured, addons=['containers']
```

### 2. End-to-End Self-Service Verification (`provider/verify_service_catalog.py --mask-host` from `<campus-pc>`)
```text
$ VDC_API=http://<lab-pc>:36100 VDC_USER=admin VDC_PASS=<redacted> python3 provider/verify_service_catalog.py --mask-host
[PASS] D1 endpoints (/docs, portal, addons): docs=200 portal=200 addons=['containers']
[PASS] Catalog (flavors, images, CaaS config): flavors=['container-host', 'medium', 'small', 'tiny'] images=['alpine', 'cirros'] caas=alpine/container-host/max=4
[PASS] Provider onboard: tenant=catva82b quota=4vm/4vcpu/2048MB
[PASS] Tenant catalog view via Portal: flavors=4 images=2
[PASS] Tenant member self-service: created and authenticated catusra82b
[PASS] Role & tenant isolation: provider_route=403 foreign_vm=404
[PASS] IaaS VM via Portal: catvma82b (small/alpine) ssh_port=46002
[PASS] CaaS nginx:alpine via Portal: host=ctr-catva82b-1 (container-host) connect=<lab-pc>:47000 http=200 server=nginx/1.31.11
[PASS] Quota enforcement & audit: denied (quota exceeded: vCPUs 5/4, RAM 2560/2048 MB); audit_events=1
All Service Catalog checks passed and temporary resources cleaned up.
```

### 3. Persistent Service Status on `<lab-pc>`
```text
$ systemctl --no-pager status vdc-containers.service vdc-portal.service
● vdc-containers.service - vdc-containers: container service add-on for vdc-cluster
     Loaded: loaded (/etc/systemd/system/vdc-containers.service; enabled; preset: enabled)
     Active: active (running)
   ExecStart=/usr/bin/python3 /home/vdc/cloud2023/vdc-containers/vdc_containers.py --api http://127.0.0.1:36100 --host-flavor container-host --host-image alpine --max-hosts 4 --state /home/vdc/cloud2023/vdc-containers/state

● vdc-portal.service - vdc-portal: web console for vdc-cluster
     Loaded: loaded (/etc/systemd/system/vdc-portal.service; enabled; preset: enabled)
     Active: active (running)
   ExecStart=/usr/bin/python3 /home/vdc/cloud2023/vdc-portal/portal.py --api http://127.0.0.1:36100 --public-api http://<lab-pc>:36100 --meter-config /home/vdc/cloud-computing-final-project/provider/pricing.json --addon containers=http://127.0.0.1:8091
```

### 4. Local Unit Tests
```text
$ python -m unittest discover -s provider -p "test_*.py" -v
Ran 5 tests in 0.006s

OK
```
