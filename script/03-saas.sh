#!/usr/bin/env bash
# Demo Step 3: Multi-Tenant SaaS — run on <campus-pc> against Note App's public campus URL.
# Proves: Stateless replicas behind the router share Supabase PostgreSQL, and customer data is isolated (404 across tenants).
#
# Required env: SAAS_URL (e.g. http://<lab-pc>:47003)
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

if [ "${1:-}" = "-h" ] || [ "${1:-}" = "--help" ]; then
  echo "Usage: $0"
  echo "Required env: SAAS_URL (e.g. http://<lab-pc>:47003)"
  exit 0
fi
if [ "$#" -gt 0 ]; then
  echo "Usage: $0 (takes no positional arguments)" >&2
  exit 1
fi

: "${SAAS_URL:?Set SAAS_URL (Note App campus URL, e.g. http://<lab-pc>:47003)}"
case "$SAAS_URL" in
  http://*|https://*) ;;
  *) echo "Error: SAAS_URL must start with http:// or https:// (got '$SAAS_URL')." >&2; exit 1 ;;
esac
URL="${SAAS_URL%/}"
step() { printf '\n==> %s\n' "$1"; }
info() { printf '    %s\n' "$1"; }

echo "=== Demo Step 3: Multi-Tenant SaaS (Note App Replica Balancing & Tenant Isolation) ==="

step "1. Checking Note App /health across 4 consecutive requests"
info "Notice the 'replica' ID alternating across replicas while 'store=shared' and 'db=postgres' stay consistent."
for i in 1 2 3 4; do
  curl -fsS --connect-timeout 5 --max-time 10 "$URL/health"
  echo
done

step "2. Running automated two-customer isolation smoke test"
info "Signs up two temporary customers, creates a private note for Customer A, and proves Customer B gets HTTP 404 when reading it."
python3 saas/deploy.py smoke "$URL" --e2e-isolation

cat <<EOF

==> 3. Switch to the WEB BROWSER (two windows side by side — normal + Incognito):
    URL: $URL/

    Walkthrough to show in the browser:
    1) Window A (normal): Sign up as Customer A and create a private note.
    2) Window B (Incognito): Sign up as Customer B — confirm Customer A's note is completely invisible.
    3) Create a note as Customer B, then refresh both windows to show each customer sees only their own data
       even as requests are load-balanced across replicas.
EOF
