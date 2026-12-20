#!/usr/bin/env bash
# Demo Step 5: Laptop Pull Survival & Recovery — run on <campus-pc> while the lecturer unplugs a spoke laptop.
# Proves: Because saas-router runs on <lab-pc> (hv101) and stateless replicas are split across worker laptops
# sharing Supabase PostgreSQL, pulling any worker laptop causes zero data loss and either continuous HTTP 200
# or automated/runbook recovery well under 5 minutes.
#
# Usage:
#   Terminal A (run continuously during steps 3-4):
#     SAAS_URL=http://<lab-pc>:47003 ./script/05-laptop-pull.sh probe
#   Terminal B (only if healing manually without autoscaler --heal):
#     PAAS_URL=... PAAS_TOKEN=... SAAS_URL=... ./script/05-laptop-pull.sh heal
#   If paasctrl (<laptop-3>) was on the pulled laptop, use direct mode:
#     VDC_API=... PAAS_VDC_USER=paasadmin PAAS_VDC_PASS=... SAAS_URL=... ./script/05-laptop-pull.sh heal --direct
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

if [ "${1:-}" = "-h" ] || [ "${1:-}" = "--help" ]; then
  echo "Usage: $0 {probe|heal [--direct]}"
  exit 0
fi

MODE="${1:-probe}"
DIRECT="${2:-}"
step() { printf '\n==> %s\n' "$1"; }
info() { printf '    %s\n' "$1"; }
check_http_url() {
  case "$2" in
    http://*|https://*) ;;
    *) echo "Error: $1 must start with http:// or https:// (got '$2')." >&2; exit 1 ;;
  esac
}

case "$MODE" in
  probe)
    if [ "$#" -gt 1 ]; then
      echo "Usage: $0 probe (takes no extra arguments)" >&2
      exit 1
    fi
    : "${SAAS_URL:?Set SAAS_URL (e.g. http://<lab-pc>:47003)}"
    check_http_url SAAS_URL "$SAAS_URL"
    URL="${SAAS_URL%/}/health"
    echo "=== Demo Step 5 (Monitor): Continuous Live Health Probe ==="
    step "Probing Note App every 2 seconds ($URL) — press Ctrl+C to stop"
    info "Leave this visible while a spoke laptop is unplugged; each line shows UTC time, HTTP status, and serving replica."
    info "Also refresh Note App in the browser to confirm existing notes remain intact."
    while true; do
      ts="$(date -u +%H:%M:%SZ)"
      if out="$(curl -fsS --connect-timeout 3 -m 5 "$URL" 2>&1)"; then
        printf '[%s] OK   %s\n' "$ts" "$out"
      else
        printf '[%s] FAIL %s\n' "$ts" "$out"
      fi
      sleep 2
    done
    ;;
  heal)
    if [ "$#" -gt 2 ] || { [ -n "$DIRECT" ] && [ "$DIRECT" != "--direct" ]; }; then
      echo "Usage: $0 heal [--direct]" >&2
      exit 1
    fi
    : "${SAAS_URL:?Set SAAS_URL (e.g. http://<lab-pc>:47003)}"
    check_http_url SAAS_URL "$SAAS_URL"
    echo "=== Demo Step 5 (Recovery): Manual PaaS Heal & Verification ==="
    step "1. Triggering PaaS heal for 'saas'"
    info "Drops dead upstreams from the router, deletes containers/hosts on the lost spoke, and recreates missing replicas on healthy laptops."
    if [ "$DIRECT" = "--direct" ]; then
      : "${VDC_API:?Set VDC_API}"
      : "${PAAS_VDC_USER:?Set PAAS_VDC_USER (paas tenant user, e.g. paasadmin)}"
      : "${PAAS_VDC_PASS:?Set PAAS_VDC_PASS}"
      check_http_url VDC_API "$VDC_API"
      info "Direct mode: bypassing paasctrl (in case <laptop-3> was pulled) and calling the Cloud/Container API as $PAAS_VDC_USER."
      env -u PAAS_URL -u PAAS_TOKEN VDC_API="$VDC_API" VDC_USER="$PAAS_VDC_USER" VDC_PASS="$PAAS_VDC_PASS" \
        python3 paas/paas.py heal saas
      step "2. Verifying app placement and campus address (direct mode)"
      env -u PAAS_URL -u PAAS_TOKEN VDC_API="$VDC_API" VDC_USER="$PAAS_VDC_USER" VDC_PASS="$PAAS_VDC_PASS" \
        python3 paas/paas.py list
    else
      : "${PAAS_URL:?Set PAAS_URL (or pass --direct if paasctrl was on the pulled laptop)}"
      : "${PAAS_TOKEN:?Set PAAS_TOKEN}"
      check_http_url PAAS_URL "$PAAS_URL"
      python3 paas/paas.py heal saas
      step "2. Verifying app placement and campus address"
      info "Confirms the app kept its original campus port and replicas are running on healthy hosts."
      python3 paas/paas.py list
    fi

    step "3. Verifying live health and multi-tenant data isolation after recovery"
    info "Confirms database connectivity, multi-tenant 404 isolation, and zero data loss."
    python3 saas/deploy.py smoke "${SAAS_URL%/}" --e2e-isolation

    cat <<'EOF'

==> 4. After the pulled laptop is plugged back in (Runbook Procedure 4, Phase E):
    1) On the returning laptop (rejoins underlay and restarts its spokes):
       cd ~/vdc-cluster && sudo bash <repo>/provider/ops/re_up.sh
    2) On <lab-pc> (removes stale orphan VMs so they do not conflict with replacements):
       cd ~/cloud2023/vdc-cluster && sudo bash <repo>/provider/ops/reconcile_guests.sh --apply
EOF
    ;;
  *)
    echo "Usage: $0 {probe|heal [--direct]}" >&2
    exit 1
    ;;
esac
