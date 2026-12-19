#!/usr/bin/env bash
# Write paas/iac/hosts.yml from GET /tenant/access (the kit's iac-lab/inventory.py).
# VDC_SSH_DIRECT=1: Ansible reaches the VMs on their tenant address, port 22, instead of their campus
# SSH port. Use it when the controller is the main PC (it routes to the tenant subnets but its own
# campus port forwards do not apply to it) or a VM of the same tenant.
# PAAS_SSH_KEY: private key Ansible logs in with (default ~/.ssh/vdc_paas_ed25519, the key listed in
# tenant.yaml). It must have no passphrase: Ansible and CI run without an SSH agent.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
: "${IAC_LAB:?set IAC_LAB to the cloud2023/iac-lab directory}"
OUT="${1:-$HERE/hosts.yml}"
python3 "$IAC_LAB/inventory.py" "$OUT"
rm -f .vdc_known_hosts "$HERE/.vdc_known_hosts"
KEY="${PAAS_SSH_KEY:-$HOME/.ssh/vdc_paas_ed25519}"
[ -r "$KEY" ] || { echo "missing $KEY (create it: ssh-keygen -t ed25519 -N '' -f $KEY)" >&2; exit 1; }
python3 - "$OUT" "$KEY" <<'PY'
import sys, yaml
path, key = sys.argv[1], sys.argv[2]
inv = yaml.safe_load(open(path))
inv["all"].setdefault("vars", {})["ansible_ssh_private_key_file"] = key
yaml.safe_dump(inv, open(path, "w"), sort_keys=False)
PY
if [ "${VDC_SSH_DIRECT:-}" = 1 ]; then
  python3 - "$OUT" <<'PY'
import sys, yaml
path = sys.argv[1]
inv = yaml.safe_load(open(path))
for group in inv["all"]["children"].values():
    for h in group["hosts"].values():
        h["ansible_host"], h["ansible_port"] = h["private_ip"], 22
yaml.safe_dump(inv, open(path, "w"), sort_keys=False)
print(f"{path}: direct SSH to the tenant addresses")
PY
fi
