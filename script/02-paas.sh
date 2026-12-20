#!/usr/bin/env bash
# Demo Step 2: PaaS — run on <campus-pc> using PaaS credentials (calls the PaaS API only).
# Proves: Deploying a fresh app with the PaaS CLI gets an NGINX router and campus URL automatically,
# exposes router metering logs, and cleans up cleanly.
#
# Required env: PAAS_URL, PAAS_TOKEN
# Usage: ./script/02-paas.sh [app-name] [--keep]
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

APP="demoapp"
APP_SET=0
KEEP=0
for arg in "$@"; do
  case "$arg" in
    -h|--help)
      echo "Usage: $0 [app-name] [--keep]"
      echo "Required env: PAAS_URL, PAAS_TOKEN"
      exit 0
      ;;
    --keep) KEEP=1 ;;
    -*) echo "Unknown flag: $arg (usage: $0 [app-name] [--keep])" >&2; exit 1 ;;
    *)
      if [ "$APP_SET" -eq 1 ]; then
        echo "Unexpected extra argument: $arg (usage: $0 [app-name] [--keep])" >&2
        exit 1
      fi
      APP="$arg"
      APP_SET=1
      ;;
  esac
done

: "${PAAS_URL:?Set PAAS_URL (e.g. http://<lab-pc>:47001)}"
: "${PAAS_TOKEN:?Set PAAS_TOKEN (Bearer token for the PaaS API)}"
case "$PAAS_URL" in
  http://*|https://*) ;;
  *) echo "Error: PAAS_URL must start with http:// or https:// (got '$PAAS_URL')." >&2; exit 1 ;;
esac

step() { printf '\n==> %s\n' "$1"; }
info() { printf '    %s\n' "$1"; }

echo "=== Demo Step 2: PaaS (Fresh CLI Deploy, Campus URL, Router Logs & CI/CD) ==="

step "1. Deploying a fresh 1-replica web app ('$APP') through the PaaS CLI"
info "Calls POST /apps/$APP/deploy on the PaaS API -> starts replica container, NGINX router, and books a campus port."
python3 paas/paas.py deploy "$APP" nginx:alpine --replicas 1 --port 80 --env DEMO_STAGE=live

step "2. Listing PaaS apps to confirm the assigned campus URL"
info "Reads GET /apps from the PaaS API and extracts the public campus port for '$APP'."
LIST_OUT="$(python3 paas/paas.py list)"
printf '%s\n' "$LIST_OUT"
ADDR="$(printf '%s\n' "$LIST_OUT" | awk -F'\t' -v a="$APP" '$1 == a { for (i=2;i<=NF;i++) if ($i ~ /^address=/) { sub(/^address=/, "", $i); print $i } }')"
if [ -z "$ADDR" ] || [ "$ADDR" = "-" ]; then
  echo "Error: could not resolve campus address for '$APP'." >&2
  exit 1
fi
case "$ADDR" in
  http://*|https://*) APP_URL="${ADDR%/}" ;;
  *) APP_URL="http://${ADDR%/}" ;;
esac

step "3. Reaching the newly deployed app from campus ($APP_URL/)"
info "Waits up to 30 s for HTTP 200 through the app's NGINX router from outside the cluster."
HEADERS=""
for attempt in $(seq 1 15); do
  if HEADERS="$(curl -fsS -I --connect-timeout 5 --max-time 10 "$APP_URL/" 2>/dev/null)"; then
    break
  fi
  [ "$attempt" -lt 15 ] && sleep 2
done
if [ -z "$HEADERS" ]; then
  echo "Error: $APP_URL/ did not return HTTP 200 within 30 s." >&2
  exit 1
fi
printf '%s\n' "$HEADERS" | sed -n '1,5p'

step "4. Viewing recent NGINX router logs"
info "Shows the structured metering format ('paas <msec> <status> <customer>') consumed by vdc-meter."
python3 paas/paas.py logs "$APP" --router --tail 5

echo
echo "==> WEB BROWSER check: open $APP_URL/ now to show the running app live."
if [ "$KEEP" -eq 0 ]; then
  if [ -t 0 ]; then
    read -r -p "    Press Enter after showing it in the browser to delete '$APP' and release its port... "
  fi
  step "5. Cleaning up the temporary demo app ('$APP')"
  info "Removes the replica container, NGINX router, and releases the booked campus port."
  python3 paas/paas.py delete "$APP"
else
  info "Keeping '$APP' running (--keep). Remove later with: python3 paas/paas.py delete $APP"
fi

cat <<'EOF'

==> 6. Next live step (CI/CD pipeline):
    Make a small visible 1-line edit in saas/ui.html (for example, update the subtitle/footer text),
    then commit and push to main to trigger saas-pipeline automatically:
      1) test              -> runs saas/lint.py and unit/isolation tests
      2) build_and_push    -> builds Docker image tagged with commit SHA and pushes to GHCR
      3) deploy_staging    -> deploys to saasstaging (Supabase staging schema) + 404 isolation smoke test
      4) deploy_production -> rolling update of production 'saas' (2 replicas) with automatic rollback on error

    Watch progress in the GitHub Actions browser tab (or run: gh run watch),
    then refresh Note App in the browser to confirm the new version string is live.
EOF
