#!/usr/bin/env bash
# Pre-demo health check — run on <campus-pc> (outside the cluster) before the session starts.
# Confirms every layer (IaaS/CaaS API, Web Portal, PaaS API, and Note App SaaS) is reachable from campus.
#
# Required env: VDC_API, PAAS_URL, PAAS_TOKEN, SAAS_URL
# Optional env: VDC_PORTAL, PROVIDER_USER, PROVIDER_PASS (also verifies catalog flavors & images)
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

if [ "${1:-}" = "-h" ] || [ "${1:-}" = "--help" ]; then
  echo "Usage: $0"
  echo "Required env: VDC_API, PAAS_URL, PAAS_TOKEN, SAAS_URL"
  echo "Optional env: VDC_PORTAL, PROVIDER_USER, PROVIDER_PASS"
  exit 0
fi
if [ "$#" -gt 0 ]; then
  echo "Usage: $0 (takes no positional arguments)" >&2
  exit 1
fi

: "${VDC_API:?Set VDC_API (Cloud API URL on the hub host, e.g. http://<lab-pc>:36100)}"
: "${PAAS_URL:?Set PAAS_URL (PaaS API campus URL, e.g. http://<lab-pc>:47001)}"
: "${PAAS_TOKEN:?Set PAAS_TOKEN (Bearer token for the PaaS API)}"
: "${SAAS_URL:?Set SAAS_URL (Note App campus URL, e.g. http://<lab-pc>:47003)}"

check_http_url() {
  case "$2" in
    http://*|https://*) ;;
    *) echo "Error: $1 must start with http:// or https:// (got '$2')." >&2; exit 1 ;;
  esac
}
check_http_url VDC_API "$VDC_API"
check_http_url PAAS_URL "$PAAS_URL"
check_http_url SAAS_URL "$SAAS_URL"

PORTAL_URL="${VDC_PORTAL:-$(python3 -c 'import sys, urllib.parse; u=urllib.parse.urlsplit(sys.argv[1]); print(f"{u.scheme}://{u.hostname}:8080")' "$VDC_API")}"
check_http_url VDC_PORTAL "$PORTAL_URL"
CURL_OPTS=(--connect-timeout 5 --max-time 15)
step() { printf '\n==> %s\n' "$1"; }
info() { printf '    %s\n' "$1"; }

echo "=== Pre-Demo Health Check (running from campus PC outside the cluster) ==="

step "1. Checking Cloud API documentation endpoint (/docs)"
info "Confirms the campus edge gateway forwards Cloud API traffic from <campus-pc> to <lab-pc>:36100."
curl -fsS "${CURL_OPTS[@]}" -o /dev/null -w "    Result: Cloud API /docs -> HTTP %{http_code} (expected 200)\n" "${VDC_API%/}/docs"

step "2. Checking Web Portal availability ($PORTAL_URL)"
info "Confirms customers can open the self-service web console from campus."
curl -fsS "${CURL_OPTS[@]}" -o /dev/null -w "    Result: Web Portal -> HTTP %{http_code} (expected 200)\n" "${PORTAL_URL%/}/"

step "3. Checking PaaS API health and currently deployed apps"
info "Confirms paasctrl is responding on its campus port and lists running apps (expect 'saas' with 2 replicas)."
curl -fsS "${CURL_OPTS[@]}" "${PAAS_URL%/}/health"; echo
python3 paas/paas.py list

step "4. Checking live Note App (SaaS) health"
info "Confirms the production NGINX router forwards to a healthy Note App replica connected to PostgreSQL."
curl -fsS "${CURL_OPTS[@]}" "${SAAS_URL%/}/health"; echo

if [ -n "${PROVIDER_USER:-}" ] && [ -n "${PROVIDER_PASS:-}" ]; then
  step "5. Checking provider service catalog consistency"
  info "Confirms live VM flavors, OS images, container service, and portal match provider/catalog.json & pricing.json."
  VDC_USER="$PROVIDER_USER" VDC_PASS="$PROVIDER_PASS" VDC_PORTAL="$PORTAL_URL" \
    python3 provider/catalog/manage_catalog.py check
else
  step "5. Skipping provider catalog check (set PROVIDER_USER and PROVIDER_PASS to include it)"
fi

cat <<EOF

=== Preflight Passed ===
Pre-open these browser tabs on <campus-pc> before starting:
  1. Cloud API /docs : ${VDC_API%/}/docs
  2. Web Portal      : ${PORTAL_URL%/}/
  3. Note App (SaaS) : ${SAAS_URL%/}/   (plus an Incognito window for a second customer)
  4. GitHub Actions  : repository Actions tab

On <lab-pc>, keep a terminal open ready to run:
  sudo ./cluster.sh hubctl nodes
EOF
