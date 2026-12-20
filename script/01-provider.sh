#!/usr/bin/env bash
# Demo Step 1: Cloud Provider — run on <campus-pc> using provider admin credentials.
# Proves: Service catalog alignment, live tenant onboarding, on-demand self-service, and metering/billing.
#
# Required env: VDC_API, PROVIDER_USER, PROVIDER_PASS
# Optional env: VDC_PORTAL
# Usage: ./script/01-provider.sh [tenant-name] [admin-user] [admin-pass]
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

if [ "${1:-}" = "-h" ] || [ "${1:-}" = "--help" ]; then
  echo "Usage: $0 [tenant-name] [admin-user] [admin-pass]"
  echo "Required env: VDC_API, PROVIDER_USER, PROVIDER_PASS (optional: VDC_PORTAL)"
  exit 0
fi
if [ "$#" -gt 3 ] || [[ "${1:-}" == -* ]]; then
  echo "Usage: $0 [tenant-name] [admin-user] [admin-pass]" >&2
  exit 1
fi

: "${VDC_API:?Set VDC_API (e.g. http://<lab-pc>:36100)}"
: "${PROVIDER_USER:?Set PROVIDER_USER (provider admin account, e.g. admin)}"
: "${PROVIDER_PASS:?Set PROVIDER_PASS (provider admin password)}"

case "$VDC_API" in
  http://*|https://*) ;;
  *) echo "Error: VDC_API must start with http:// or https:// (got '$VDC_API')." >&2; exit 1 ;;
esac

PORTAL_URL="${VDC_PORTAL:-$(python3 -c 'import sys, urllib.parse; u=urllib.parse.urlsplit(sys.argv[1]); print(f"{u.scheme}://{u.hostname}:8080")' "$VDC_API")}"
case "$PORTAL_URL" in
  http://*|https://*) ;;
  *) echo "Error: VDC_PORTAL must start with http:// or https:// (got '$PORTAL_URL')." >&2; exit 1 ;;
esac
TENANT="${1:-demo$(date +%H%M)}"
CUST_USER="${2:-${TENANT}user}"
CUST_PASS="${3:-DemoPass123!}"

if [ "${#TENANT}" -gt 15 ] || [ "${#CUST_USER}" -gt 15 ]; then
  echo "Error: tenant ('$TENANT') and username ('$CUST_USER') must each be <= 15 characters." >&2
  exit 1
fi

step() { printf '\n==> %s\n' "$1"; }
info() { printf '    %s\n' "$1"; }

echo "=== Demo Step 1: Cloud Provider (Catalog, Live Tenant, Portal Self-Service & Billing) ==="

step "1. Verifying live flavors, OS images, container service, and portal match the catalog"
info "Checks that live API flavors/prices match provider/pricing.json and vdc-containers is attached to the portal."
VDC_USER="$PROVIDER_USER" VDC_PASS="$PROVIDER_PASS" VDC_PORTAL="$PORTAL_URL" \
  python3 provider/catalog/manage_catalog.py check

step "2. Creating a new customer tenant live ($TENANT, quota tier: standard)"
info "Allocates an isolated tenant VNI/subnet, applies the 'standard' quota tier, and creates customer user '$CUST_USER'."
VDC_USER="$PROVIDER_USER" VDC_PASS="$PROVIDER_PASS" \
  python3 provider/catalog/manage_catalog.py onboard "$TENANT" \
  --admin "$CUST_USER" \
  --password "$CUST_PASS" \
  --tier standard

step "3. Listing active flavors, OS images, and tenants"
info "Shows the newly onboarded tenant alongside existing tenants and published flavors."
VDC_USER="$PROVIDER_USER" VDC_PASS="$PROVIDER_PASS" \
  python3 provider/catalog/manage_catalog.py list

cat <<EOF

==> 4. Switch to the WEB BROWSER (customer self-service — no operator help from here on):
    Portal URL : ${PORTAL_URL%/}/
    Username   : $CUST_USER
    Password   : $CUST_PASS

    Walkthrough to show in the browser:
    1) Sign in as $CUST_USER (a regular customer account, not provider admin).
    2) Compute -> VM Instances -> Create: launch a 'small' Alpine VM and show its campus SSH port.
    3) Containers -> Run container: launch 'web' (image: nginx:alpine, port: 80, expose: ports).
       The container service automatically boots a dedicated 'ctr-$TENANT-1' container-host VM.
    4) Open the assigned campus URL (http://<lab-pc>:470xx/) in a new tab -> shows 'Welcome to nginx!'.
    5) Billing -> Pricing & Billing -> Invoices: show machine-type prices, add-on metrics, and live invoice.

==> 5. Switch to <lab-pc> terminal to show pooled cluster nodes and the meter report:
    sudo ./cluster.sh hubctl nodes
    python3 ~/cloud2023/vdc-portal/vdc_meter.py --config <repo>/provider/pricing.json --report --since $(date -u +%Y-%m-01)
EOF
