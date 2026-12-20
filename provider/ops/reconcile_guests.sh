#!/usr/bin/env bash
# reconcile_guests.sh - remove orphan guests that a node still runs after the hub forgot them.
#
#   cd <vdc-cluster folder> && sudo bash reconcile_guests.sh            (dry run: only report)
#   cd <vdc-cluster folder> && sudo bash reconcile_guests.sh --apply    (remove the orphans)
#
# Why: `hubctl vm del` removes a guest from the registry even when its node is unreachable
# ("warning: <node> unreachable, removing from registry"). When a laptop is pulled and the PaaS heals,
# the container service deletes the lost container hosts, so their VMs stay defined and RUNNING on the
# pulled laptop's spokes. When the laptop comes back they come up with the same name, MAC and address
# as the replacements the hub has since built, and the overlay sees duplicate addresses ("No route to
# host", failed SSH and docker runs). They also use RAM the hub thinks is free.
#
# This script asks every Ready node for its guests (`lab-guest list`, the kit's own tool) and compares
# them with the registry (`hubctl vms`). A guest that the registry does not place on that node is an
# orphan; --apply removes it with the kit's own `lab-guest del NAME` on that node. Nothing in the kit
# changes. Run it on the hub host after a pulled laptop rejoins (runbook Procedure 4, Phase E), or leave
#   sudo bash reconcile_guests.sh --watch
# running: it waits for nodes that go NotReady and reconciles as soon as they are Ready again.
set -uo pipefail

APPLY=0
[ "${1:-}" = "--apply" ] && APPLY=1
if [ "${1:-}" = "--watch" ]; then
  [ -x ./cluster.sh ] && [ "$(id -u)" -eq 0 ] || { echo "run as root in the vdc-cluster folder" >&2; exit 1; }
  echo "watching nodes every 5 s; reconciling when a NotReady node is Ready again (Ctrl-C to stop)"
  away=""
  while sleep 5; do
    now=$(./cluster.sh hubctl nodes </dev/null | awk 'NR > 1 && $4 != "Ready" {print $1}' | xargs)
    for n in $away; do
      case " $now " in *" $n "*) ;; *) echo "$(date -u +%T) $n is back"; back=1 ;; esac
    done
    if [ -n "${back:-}" ]; then bash "$0" --apply; back=""; fi
    [ "$now" = "$away" ] || { [ -n "$now" ] && echo "$(date -u +%T) not ready: $now"; }
    away=$now
  done
fi
[ -x ./cluster.sh ] || { echo "run this in the vdc-cluster folder (next to cluster.sh)" >&2; exit 1; }
[ "$(id -u)" -eq 0 ] || { echo "run as root: sudo bash $0 ${1:-}" >&2; exit 1; }

hubctl() { ./cluster.sh hubctl "$@" </dev/null; }

# registry: "guest node" for every guest the hub knows
registry=$(hubctl vms | awk 'NR > 1 && NF >= 3 {print $1, $3}')
nodes=$(hubctl nodes | awk 'NR > 1 && $4 == "Ready" && $1 != "hub" {print $1}')

found=0 removed=0
for node in $nodes; do
  listing=$(timeout --foreground 30 ./cluster.sh hubctl exec "$node" lab-guest list </dev/null 2>/dev/null) || {
    echo "$node: unreachable, skipped" >&2; continue; }
  while read -r guest tenant state; do
    [ -n "$guest" ] || continue
    owner=$(awk -v g="$guest" '$1 == g {print $2}' <<<"$registry")
    [ "$owner" = "$node" ] && continue
    found=$((found + 1))
    why="not in the registry"
    [ -n "$owner" ] && why="the registry places $guest on $owner"
    if [ $APPLY -eq 1 ]; then
      if timeout --foreground 60 ./cluster.sh hubctl exec "$node" lab-guest del "$guest" </dev/null >/dev/null 2>&1; then
        removed=$((removed + 1)); echo "$node: removed orphan $guest (tenant $tenant, was $state; $why)"
      else
        echo "$node: FAILED to remove orphan $guest ($why)" >&2
      fi
    else
      echo "$node: orphan $guest (tenant $tenant, $state; $why)"
    fi
  done <<<"$listing"
done

if [ $APPLY -eq 1 ] && [ $removed -gt 0 ]; then
  # An orphan that came back with a replacement's address made the replacement's dhcpcd see an address
  # conflict and DECLINE its lease; dnsmasq then refuses that address for 10 minutes ("not using
  # configured address ... because it was previously declined", drill 6: the new host had no address
  # from 11:14 to 11:24). A restart forgets the declines; the hosts get their addresses at the next
  # DHCPDISCOVER (about a minute). The kit restarts dnsmasq the same way (hubctl guest_dhcp).
  hub=$(hubctl nodes | awk '$1 == "hub" {print $2}')
  if ssh -n -i state/id_lab -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR \
       -o ConnectTimeout=5 "root@${hub:-10.20.0.2}" 'rc-service dnsmasq restart' >/dev/null 2>&1; then
    echo "hub: dnsmasq restarted (forgets addresses declined during the conflict)"
  else
    echo "hub: could not restart dnsmasq; declined addresses come back by themselves after 10 minutes" >&2
  fi
fi

if [ $APPLY -eq 1 ]; then
  echo "orphans found: $found, removed: $removed"
else
  echo "orphans found: $found (dry run; add --apply to remove them)"
fi
[ $APPLY -eq 0 ] || [ $found -eq $removed ]
