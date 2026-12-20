#!/usr/bin/env bash
# re_up.sh - bring this PC back into the vdc cluster after a reboot, power cut or cable pull.
#
#   cd <vdc-cluster folder> && sudo bash re_up.sh        (or: sudo bash re_up.sh /path/to/vdc-cluster)
#
# Works on the hub host (HOST_ROLE=main) and on every worker. It reads the underlay NIC from host.conf,
# makes sure that NIC has no IP address (DHCP or NetworkManager may have put one back), then runs the
# kit's own steps: net-up, mtu-check, boot. On the hub it also brings the edge up and restarts the portal
# and the container service. Running it twice is harmless: boot leaves what already runs alone.
set -uo pipefail

KIT="${1:-$PWD}"
cd "$KIT" 2>/dev/null || { echo "no such folder: $KIT" >&2; exit 1; }
[ -x ./cluster.sh ] && [ -f host.conf ] || { echo "run this in the vdc-cluster folder (cluster.sh + host.conf)" >&2; exit 1; }
[ "$(id -u)" -eq 0 ] || { echo "run as root: sudo bash $0" >&2; exit 1; }

# shellcheck disable=SC1091
. ./host.conf
NIC="${UPLINK_NIC:-}"
echo "== host ${HOST_ID:-?} (${HOST_ROLE:-?}), underlay NIC ${NIC:-<none>}"

if [ -n "$NIC" ] && ip link show "$NIC" >/dev/null 2>&1; then
  # keep NetworkManager away from the underlay NIC, now and after the next reboot
  if command -v nmcli >/dev/null && systemctl is-active -q NetworkManager; then
    conf=/etc/NetworkManager/conf.d/99-vdc-underlay.conf
    grep -qs "interface-name:$NIC" "$conf" || printf '[keyfile]\nunmanaged-devices=interface-name:%s\n' "$NIC" > "$conf"
    nmcli general reload 2>/dev/null || true
    nmcli dev set "$NIC" managed no 2>/dev/null || true
  fi
  if ip -4 addr show dev "$NIC" | grep -q "inet "; then
    echo "   removing $(ip -4 -br addr show dev "$NIC" | awk '{print $3}') from $NIC (the underlay NIC must have no IP)"
    ip addr flush dev "$NIC"
  fi
  ip link set "$NIC" up
else
  echo "   warning: underlay NIC '$NIC' not found" >&2
fi

echo "== net-up";    ./cluster.sh net-up    || exit 1
echo "== mtu-check"; ./cluster.sh mtu-check || { echo "   underlay not reachable: check the cable/switch and that every PC is untagged" >&2; exit 1; }
echo "== boot";      ./cluster.sh boot

if [ "${HOST_ROLE:-}" = main ]; then
  echo "== edge";    ./cluster.sh edge up
  for u in vdc-containers vdc-portal vdc-meter; do
    systemctl list-unit-files "$u.service" >/dev/null 2>&1 && systemctl restart "$u" 2>/dev/null && echo "   $u restarted"
  done
  ./cluster.sh hubctl nodes
fi
echo "== done"
