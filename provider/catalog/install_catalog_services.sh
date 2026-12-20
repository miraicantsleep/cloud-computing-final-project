#!/usr/bin/env bash
# Install and start persistent systemd services for vdc-containers (:8091) and vdc-portal (:8080).
# Usage: sudo provider/catalog/install_catalog_services.sh <cloud2023-dir> <public-api-url> [pricing-json]
set -eu

kit=$(realpath "${1:?usage: sudo $0 CLOUD2023_DIR PUBLIC_API_URL [PRICING_JSON]}")
public_api=${2:?usage: sudo $0 CLOUD2023_DIR PUBLIC_API_URL [PRICING_JSON]}
here=$(dirname "$(realpath "$0")")
pricing=${3:-$(dirname "$here")/pricing.json}
pricing=$(realpath "$pricing")

containers_py="$kit/vdc-containers/vdc_containers.py"
portal_py="$kit/vdc-portal/portal.py"

[ -f "$containers_py" ] || { echo "missing $containers_py" >&2; exit 1; }
[ -f "$portal_py" ] || { echo "missing $portal_py" >&2; exit 1; }
[ -f "$pricing" ] || { echo "missing $pricing" >&2; exit 1; }
[ -n "${SUDO_USER:-}" ] || { echo "run with sudo from the account that owns the kit" >&2; exit 1; }

cat > /etc/systemd/system/vdc-containers.service <<UNIT
[Unit]
Description=vdc-containers: container service add-on for vdc-cluster
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=$SUDO_USER
WorkingDirectory=$kit/vdc-containers
ExecStart=/usr/bin/python3 $containers_py --api http://127.0.0.1:36100 --host-flavor container-host --host-image alpine --max-hosts 6 --state $kit/vdc-containers/state
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
UNIT

cat > /etc/systemd/system/vdc-portal.service <<UNIT
[Unit]
Description=vdc-portal: web console for vdc-cluster
After=network-online.target vdc-containers.service
Wants=network-online.target vdc-containers.service

[Service]
Type=simple
User=$SUDO_USER
WorkingDirectory=$kit/vdc-portal
ExecStart=/usr/bin/python3 $portal_py --api http://127.0.0.1:36100 --public-api $public_api --meter-config $pricing --addon containers=http://127.0.0.1:8091
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
UNIT

systemctl daemon-reload
systemctl enable --now vdc-containers.service vdc-portal.service

for _ in $(seq 1 15); do
    if curl -fsS http://127.0.0.1:8091/health >/dev/null 2>&1 && curl -fsS http://127.0.0.1:8080/addon/addons >/dev/null 2>&1; then
        systemctl --no-pager is-active vdc-containers.service vdc-portal.service
        exit 0
    fi
    sleep 1
done

systemctl --no-pager status vdc-containers.service vdc-portal.service || true
exit 1
