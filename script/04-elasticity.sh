#!/usr/bin/env bash
# Demo Step 4: Rapid Elasticity — run on <campus-pc> using two terminals.
# Proves: Request-rate autoscaling scales replicas up (> 8 req/s) and container hosts follow automatically;
# when load stops (< 1 req/s), replicas scale back down and empty container hosts are deleted to free spoke RAM.
#
# Required env:
#   watch mode: VDC_API, PAAS_VDC_USER (paas tenant account, e.g. paasadmin), PAAS_VDC_PASS
#   load mode : SAAS_URL (with 'hey' installed on <campus-pc>)
# Usage:
#   Terminal 1: ./script/04-elasticity.sh watch
#   Terminal 2: ./script/04-elasticity.sh load   (press Ctrl+C whenever you want to stop load and trigger scale-down)
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

if [ "${1:-}" = "-h" ] || [ "${1:-}" = "--help" ]; then
  echo "Usage: $0 {watch|load}"
  exit 0
fi
if [ "$#" -gt 1 ]; then
  echo "Usage: $0 {watch|load}" >&2
  exit 1
fi

MODE="${1:-watch}"
step() { printf '\n==> %s\n' "$1"; }
info() { printf '    %s\n' "$1"; }
check_http_url() {
  case "$2" in
    http://*|https://*) ;;
    *) echo "Error: $1 must start with http:// or https:// (got '$2')." >&2; exit 1 ;;
  esac
}

case "$MODE" in
  watch)
    : "${VDC_API:?Set VDC_API (e.g. http://<lab-pc>:36100)}"
    : "${PAAS_VDC_USER:?Set PAAS_VDC_USER (paas tenant user, e.g. paasadmin — not provider admin)}"
    : "${PAAS_VDC_PASS:?Set PAAS_VDC_PASS (paas tenant password)}"
    check_http_url VDC_API "$VDC_API"
    echo "=== Demo Step 4 (Terminal 1): RPS Autoscaler & Auto-Heal Loop ==="
    step "Starting autoscaler for 'saas' (reads NGINX router request rate every 5 s)"
    info "Scale-up rule   : > 8 req/s (1 check) -> adds a replica (container service boots a new host VM on another spoke)."
    info "Scale-down rule : < 1 req/s (2 checks) -> removes extra replicas and deletes empty container-host VMs."
    info "Auto-heal (--heal): also replaces lost replicas automatically if a spoke laptop is pulled during the test."
    info "Replica bounds  : min=${MIN_REPLICAS:-2}, max=${MAX_REPLICAS:-3} | CSV log: ${SCALING_CSV:-/tmp/demo-scaling.csv}"
    info "Tip: keep Web Portal -> Containers / Container hosts open in the browser to watch hosts appear and disappear."
    exec env VDC_API="$VDC_API" VDC_USER="$PAAS_VDC_USER" VDC_PASS="$PAAS_VDC_PASS" \
      python3 paas/autoscaler.py saas \
      --min-replicas "${MIN_REPLICAS:-2}" \
      --max-replicas "${MAX_REPLICAS:-3}" \
      --scale-up-rps 8 --scale-down-rps 1 \
      --window 10 --interval 5 \
      --up-checks 1 --down-checks 2 \
      --cooldown-up 5 --cooldown-down 10 \
      --heal --csv "${SCALING_CSV:-/tmp/demo-scaling.csv}"
    ;;
  load)
    : "${SAAS_URL:?Set SAAS_URL (e.g. http://<lab-pc>:47003)}"
    check_http_url SAAS_URL "$SAAS_URL"
    TARGET="${SAAS_URL%/}/"
    echo "=== Demo Step 4 (Terminal 2): Campus HTTP Load Generator ==="
    step "Sending sustained campus HTTP traffic (~15-16 req/s = 4 workers x 4 req/s) to $TARGET"
    info "Watch Terminal 1 as RPS crosses 8 req/s: replicas scale up and a new container host boots on a free spoke."
    info "Press Ctrl+C once scale-up is shown — RPS will drop to 0 and Terminal 1 will scale replicas & hosts back down."
    if command -v hey >/dev/null 2>&1; then
      hey -z 24h -c 4 -q 4 "$TARGET" || true
    else
      info "('hey' not installed; using built-in Python 4-worker x 4 req/s fallback.)"
      python3 - "$TARGET" <<'PY' &
import signal, sys, threading, time, urllib.request

url = sys.argv[1]
stop = threading.Event()
stats = {"ok": 0, "err": 0}
lock = threading.Lock()

def on_sig(_sig, _frame):
    stop.set()

signal.signal(signal.SIGINT, on_sig)
signal.signal(signal.SIGTERM, on_sig)

def worker():
    interval = 0.25  # 4 req/s per worker -> 16 req/s across 4 workers
    while not stop.is_set():
        t0 = time.monotonic()
        try:
            with urllib.request.urlopen(url, timeout=5) as r:
                r.read()
                ok = r.status == 200
        except Exception:
            ok = False
        with lock:
            stats["ok" if ok else "err"] += 1
        wait = interval - (time.monotonic() - t0)
        if wait > 0:
            stop.wait(wait)

threads = [threading.Thread(target=worker, daemon=True) for _ in range(4)]
for t in threads:
    t.start()
while not stop.is_set():
    stop.wait(5)
    with lock:
        print(f"    sent ok={stats['ok']} err={stats['err']}", flush=True)
for t in threads:
    t.join(timeout=1)
print(f"    stopped: total ok={stats['ok']} err={stats['err']}", flush=True)
PY
      LOAD_PID=$!
      trap 'kill -TERM "$LOAD_PID" 2>/dev/null || true' INT TERM
      wait "$LOAD_PID" 2>/dev/null || true
      wait "$LOAD_PID" 2>/dev/null || true
      trap - INT TERM
    fi
    echo
    info "Load stopped. Watch Terminal 1 (and Portal -> Container hosts) as extra replicas and empty hosts are removed."
    ;;
  *)
    echo "Usage: $0 {watch|load}" >&2
    exit 1
    ;;
esac
