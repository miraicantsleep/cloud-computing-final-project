# Service Catalog Setup & Operations Guide (Part 1 — Role 3 `fib`)

This guide documents how Role 3 deploys, validates, and operates the Service Catalog, Web Portal, and Container Service on `<lab-pc>` without modifying the underlying `vdc-cluster` kit.

---

## 1. Architecture & Component Wiring

```text
<campus-pc> browser / CLI
   ├── :8080  vdc-portal (systemd: vdc-portal.service)
   │             ├── /auth, /tenant, /provider, /audit, /carrier  ──▶ Cloud API (127.0.0.1:36100)
   │             ├── /addon/containers/*                          ──▶ vdc-containers (127.0.0.1:8091)
   │             └── /addon/metrics, /addon/usage (--meter-config)──▶ provider/pricing.json + meter.db
   └── :36100 Cloud API / Swagger /docs / WebSocket consoles (cluster.sh cloud)
```

- **`--public-api http://<lab-pc>:36100`** on `vdc-portal` ensures browser links to `/docs` and WebSocket `ttyd` consoles resolve to `<lab-pc>` from campus PCs.
- **`vdc-containers`** runs with `--host-image alpine --host-flavor container-host --max-hosts 6 --state <kit>/vdc-containers/state` so CaaS hosts use the plain `alpine` image (per Phase 3 requirements) and the `$0.00/hr` `container-host` flavor defined in [pricing.json](pricing.json).

---

## 2. Initial Setup & Persistent Services (`<lab-pc>`)

1. **Ensure images are loaded in the hub (`alpine` with `min_mem <= 512 MB`):**
   ```bash
   sudo ./cluster.sh image add alpine \
     https://dl-cdn.alpinelinux.org/alpine/v3.22/releases/cloud/alpine-3.22.8-x86_64-bios-cloudinit-r0.qcow2 \
     --user alpine --mem 512
   sudo ./cluster.sh images
   ```

2. **Install & enable persistent systemd units for `vdc-containers` and `vdc-portal`:**
   ```bash
   sudo ./provider/install_catalog_services.sh /home/vdc/cloud2023 http://<lab-pc>:36100
   systemctl status vdc-containers vdc-portal --no-pager
   ```

3. **Sync machine types (flavors) and verify catalog state:**
   ```bash
   export VDC_API=http://<lab-pc>:36100
   export VDC_USER=admin
   export VDC_PASS='<provider-password>'
   python3 provider/manage_catalog.py sync-flavors
   python3 provider/manage_catalog.py check
   ```

4. **Idempotent tenant onboarding & password management:**
   ```bash
   # Onboard a customer with standard, pipeline, or dev quota tier
   python3 provider/manage_catalog.py onboard <tenant> --admin <user> --password '<pass>' --tier standard

   # Update an existing tenant's quota tier
   python3 provider/manage_catalog.py set-quota <tenant> --tier dev

   # Reset any user password (including admin) on <lab-pc>
   sudo /home/vdc/cloud2023/vdc-portal/vdc-passwd.sh -k /home/vdc/cloud2023/vdc-cluster <username>
   ```

---

## 3. Automated End-to-End Verification (from `<campus-pc>`)

Run the non-destructive self-service verification script from `<campus-pc>` (provisions a temporary tenant, exercises Portal/API endpoints, creates an Alpine VM and an `nginx:alpine` container through the Portal origin, tests campus port access + quota refusal + audit logging, then cleans up all temporary resources):

```bash
export VDC_API=http://<lab-pc>:36100
export VDC_USER=admin
export VDC_PASS='<provider-password>'
python3 provider/verify_service_catalog.py --mask-host
```

---

## 4. Phase 5 Acceptance Test Checklist (D2)

1. Provider (Role 3) runs `manage_catalog.py onboard` to create a fresh acceptance-test tenant and hands only [service_catalog.md](service_catalog.md), the Portal URL (`http://<lab-pc>:8080/`), and login credentials to the customer teammate.
2. Customer logs in on `<campus-pc>` **without provider help**, creates an `nginx:alpine` container with port `80` and `expose: ports` via the Portal UI.
3. Customer opens `http://<lab-pc>:<campus_port>/` from `<campus-pc>` and confirms `HTTP 200`.
4. Customer opens **Billing** in the Portal (backed by `vdc_meter.py` + `pricing.json`) and verifies usage and invoice line items match the catalog prices.
