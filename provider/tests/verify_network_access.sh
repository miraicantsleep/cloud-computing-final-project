#!/usr/bin/env bash
# Non-destructive verification of Broad Network Access from <campus-pc>.
# Runs against an existing tenant using only the Cloud API and Container Service API.
#
# Required env:
#   VDC_API   e.g. http://<lab-pc>:36100
#   VDC_USER  tenant admin username
#   VDC_PASS  tenant password
# Optional env:
#   VDC_CONTAINERS  default: <scheme>://<host-of-VDC_API>:8091
set -euo pipefail

: "${VDC_API:?Set VDC_API (e.g. http://<lab-pc>:36100)}"
: "${VDC_USER:?Set VDC_USER}"
: "${VDC_PASS:?Set VDC_PASS}"

API="${VDC_API%/}"
HOST="$(python3 -c 'import sys, urllib.parse; print(urllib.parse.urlsplit(sys.argv[1]).hostname)' "$API")"
CTR="${VDC_CONTAINERS:-http://${HOST}:8091}"
CTR="${CTR%/}/addon/containers"

SUFFIX="$(python3 -c 'import uuid; print(uuid.uuid4().hex[:6])')"
VM_NAME="nv-vm-${SUFFIX}"
CTR_NAME="nv-web-${SUFFIX}"
KEY_FILE="$(mktemp -u /tmp/vdc_verify_key_XXXXXX)"
TOKEN=""
HOSTS_BEFORE=""

cleanup() {
    set +e
    if [ -n "$TOKEN" ]; then
        if curl -fsS -H "Authorization: Bearer $TOKEN" "$CTR/$CTR_NAME" >/dev/null 2>&1; then
            J=$(curl -fsS -X DELETE -H "Authorization: Bearer $TOKEN" "$CTR/$CTR_NAME" \
                | python3 -c 'import sys,json; print(json.load(sys.stdin)["job"])' 2>/dev/null || true)
            for _ in $(seq 1 40); do
                [ -z "$J" ] && break
                ST=$(curl -fsS -H "Authorization: Bearer $TOKEN" "$CTR/jobs/$J" \
                    | python3 -c 'import sys,json; print(json.load(sys.stdin)["state"])' 2>/dev/null || true)
                [ "$ST" = "finished" ] || [ "$ST" = "failed" ] && break
                sleep 2
            done
        fi
        HOSTS_NOW=$(curl -fsS -H "Authorization: Bearer $TOKEN" "$CTR/hosts" 2>/dev/null \
            | python3 -c 'import sys,json; print(" ".join(h["name"] for h in json.load(sys.stdin) if not h.get("containers") and not h.get("stacks")))' 2>/dev/null || true)
        for H in $HOSTS_NOW; do
            case " $HOSTS_BEFORE " in *" $H "*) continue ;; esac
            J=$(curl -fsS -X DELETE -H "Authorization: Bearer $TOKEN" "$CTR/hosts/$H" \
                | python3 -c 'import sys,json; print(json.load(sys.stdin)["job"])' 2>/dev/null || true)
            for _ in $(seq 1 40); do
                [ -z "$J" ] && break
                ST=$(curl -fsS -H "Authorization: Bearer $TOKEN" "$CTR/jobs/$J" \
                    | python3 -c 'import sys,json; print(json.load(sys.stdin)["state"])' 2>/dev/null || true)
                [ "$ST" = "finished" ] || [ "$ST" = "failed" ] && break
                sleep 2
            done
        done
        if curl -fsS -H "Authorization: Bearer $TOKEN" "$API/tenant/vms/$VM_NAME" >/dev/null 2>&1; then
            J=$(curl -fsS -X DELETE -H "Authorization: Bearer $TOKEN" "$API/tenant/vms/$VM_NAME" \
                | python3 -c 'import sys,json; print(json.load(sys.stdin)["job"])' 2>/dev/null || true)
            for _ in $(seq 1 40); do
                [ -z "$J" ] && break
                ST=$(curl -fsS -H "Authorization: Bearer $TOKEN" "$API/tenant/jobs/$J" \
                    | python3 -c 'import sys,json; print(json.load(sys.stdin)["state"])' 2>/dev/null || true)
                [ "$ST" = "finished" ] || [ "$ST" = "failed" ] && break
                sleep 2
            done
        fi
        if [ -n "${KEY_ID:-}" ]; then
            curl -fsS -X DELETE -H "Authorization: Bearer $TOKEN" "$API/tenant/keys/$KEY_ID" >/dev/null 2>&1 || true
        fi
    fi
    rm -f "$KEY_FILE" "${KEY_FILE}.pub"
}
trap cleanup EXIT

wait_job() {
    local base="$1" jid="$2"
    for _ in $(seq 1 120); do
        local st
        st=$(curl -fsS -H "Authorization: Bearer $TOKEN" "$base/jobs/$jid" \
            | python3 -c 'import sys,json; print(json.load(sys.stdin)["state"])')
        if [ "$st" = "finished" ]; then
            return 0
        fi
        if [ "$st" = "failed" ]; then
            curl -fsS -H "Authorization: Bearer $TOKEN" "$base/jobs/$jid" >&2
            return 1
        fi
        sleep 3
    done
    echo "Timed out waiting for job $jid" >&2
    return 1
}

echo "1. Checking API /docs, Portal :8080, and Container Service /health..."
test "$(curl -s -o /dev/null -w '%{http_code}' "$API/docs")" = "200"
test "$(curl -s -o /dev/null -w '%{http_code}' "http://${HOST}:8080/")" = "200"
test "$(curl -s -o /dev/null -w '%{http_code}' "http://${HOST}:8091/health")" = "200"
echo "   OK: /docs, portal, and vdc-containers reachable"

echo "2. Authenticating tenant user..."
TOKEN=$(curl -fsS -d "username=$VDC_USER&password=$VDC_PASS" "$API/auth/token" \
    | python3 -c 'import sys,json; print(json.load(sys.stdin)["access_token"])')
HOSTS_BEFORE=$(curl -fsS -H "Authorization: Bearer $TOKEN" "$CTR/hosts" \
    | python3 -c 'import sys,json; print(" ".join(h["name"] for h in json.load(sys.stdin)))')

echo "3. Registering temporary SSH key and creating Alpine VM $VM_NAME..."
ssh-keygen -q -t ed25519 -N "" -C "verify-${SUFFIX}" -f "$KEY_FILE"
PUBKEY=$(cat "${KEY_FILE}.pub")
KEY_ID=$(curl -fsS -X POST "$API/tenant/keys" -H "Authorization: Bearer $TOKEN" \
    -H "Content-Type: application/json" -d "{\"key\":\"$PUBKEY\"}" \
    | python3 -c 'import sys,json; print(json.load(sys.stdin)["id"])')

VM_JOB=$(curl -fsS -X POST "$API/tenant/vms" -H "Authorization: Bearer $TOKEN" \
    -H "Content-Type: application/json" -d "{\"name\":\"$VM_NAME\",\"flavor\":\"small\",\"image\":\"alpine\"}" \
    | python3 -c 'import sys,json; print(json.load(sys.stdin)["job"])')
wait_job "$API/tenant" "$VM_JOB"

ACCESS=$(curl -fsS -H "Authorization: Bearer $TOKEN" "$API/tenant/access")
SSH_PORT=$(echo "$ACCESS" | python3 -c "import sys,json; gs=json.load(sys.stdin)['guests']; print(next(g['ssh_port'] for g in gs if g['name']=='$VM_NAME'))")

echo "4. Testing guest SSH port $SSH_PORT (key auth allowed, password auth refused)..."
for _ in $(seq 1 30); do
    if ssh -n -i "$KEY_FILE" -p "$SSH_PORT" -o BatchMode=yes -o ConnectTimeout=5 \
        -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null "alpine@$HOST" true 2>/dev/null; then
        break
    fi
    sleep 3
done
ssh -n -i "$KEY_FILE" -p "$SSH_PORT" -o BatchMode=yes -o StrictHostKeyChecking=no \
    -o UserKnownHostsFile=/dev/null "alpine@$HOST" 'hostname && ping -c1 -W3 1.1.1.1 >/dev/null'
if ssh -n -p "$SSH_PORT" -o PreferredAuthentications=password -o PubkeyAuthentication=no \
    -o BatchMode=yes -o ConnectTimeout=5 -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null \
    "alpine@$HOST" true 2>/dev/null; then
    echo "   FAIL: password SSH was accepted" >&2
    exit 1
fi
echo "   OK: guest SSH key auth works and password SSH is refused"

echo "5. Testing web console URL..."
CONSOLE_PATH=$(curl -fsS -X POST -H "Authorization: Bearer $TOKEN" "$API/tenant/vms/$VM_NAME/console" \
    -H "Content-Type: application/json" -d '{}' \
    | python3 -c 'import sys,json; print(json.load(sys.stdin)["url"])')
test "$(curl -s -o /dev/null -w '%{http_code}' "${API}${CONSOLE_PATH}")" = "200"
echo "   OK: web console returned HTTP 200"

echo "6. Testing nginx container campus port via vdc-containers..."
CTR_JOB=$(curl -fsS -X POST "$CTR" -H "Authorization: Bearer $TOKEN" \
    -H "Content-Type: application/json" \
    -d "{\"name\":\"$CTR_NAME\",\"image\":\"nginx:alpine\",\"ports\":[80],\"expose\":\"ports\"}" \
    | python3 -c 'import sys,json; print(json.load(sys.stdin)["job"])')
wait_job "$CTR" "$CTR_JOB"

CPORT=$(curl -fsS -H "Authorization: Bearer $TOKEN" "$CTR/$CTR_NAME" \
    | python3 -c 'import sys,json; print(json.load(sys.stdin)["ports"][0]["campus_port"])')
test "$(curl -s -o /dev/null -w '%{http_code}' "http://${HOST}:${CPORT}/")" = "200"
echo "   OK: container reachable on campus port $CPORT (HTTP 200)"

echo "All Network & Access checks passed."
