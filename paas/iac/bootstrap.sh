#!/usr/bin/env bash
# Rebuild the PaaS from an empty tenant in one idempotent command.
#
# Required env:
#   VDC_API     e.g. http://<lab-pc>:36100
#   VDC_USER    PaaS tenant username
#   VDC_PASS    PaaS tenant password
#   PAAS_TOKEN  Bearer token for PaaS users/CI
# Optional env:
#   IAC_LAB     path to cloud2023/iac-lab (default: ../../../cloud2023/iac-lab)
#   PAAS_PORT   PaaS API port on paasctrl (default: 8095)
#   VDC_SSH_DIRECT=1  Ansible reaches the VMs on their tenant address, port 22 (the controller is the
#               main PC, which routes to the tenant subnets but cannot use its own campus port forwards)

set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
IAC_LAB="${IAC_LAB:-$(cd "$HERE/../../.." && pwd)/cloud2023/iac-lab}"

if [ ! -f "$IAC_LAB/vdc.py" ] || [ ! -f "$IAC_LAB/inventory.py" ]; then
  echo "bootstrap.sh: set IAC_LAB to the cloud2023/iac-lab directory (not found at $IAC_LAB)" >&2
  exit 1
fi

: "${VDC_API:?set VDC_API}"
: "${VDC_USER:?set VDC_USER}"
: "${VDC_PASS:?set VDC_PASS}"
: "${PAAS_TOKEN:?set PAAS_TOKEN}"

echo "==> 1/3 Provisioning PaaS VM declaratively (vdc.py apply)"
python3 "$IAC_LAB/vdc.py" apply -f "$HERE/tenant.yaml" -y

echo "==> 2/3 Generating Ansible inventory from GET /tenant/access"
IAC_LAB="$IAC_LAB" bash "$HERE/make_inventory.sh" "$HERE/hosts.yml"

echo "==> 3/3 Configuring PaaS server and campus port (ansible-playbook)"
ansible-playbook -i "$HERE/hosts.yml" "$HERE/site.yml" -e "paas_host=${PAAS_HOST:-paasctrl}"
