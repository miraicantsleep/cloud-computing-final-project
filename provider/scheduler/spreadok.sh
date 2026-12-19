#!/bin/sh
# spreadok - placement policy for vdc-cluster: the kit's "spread" policy, never on the nodes in SKIP.
#
# Laptop 2 runs hv201, hv202, hv203. Guests boot on hv201, but on hv202 and hv203 they do not (100% CPU, no console
# output; boot tests of 2026-12-19, before and after a restart of that laptop). Until they do, new guests go elsewhere.
# Install:  sudo ./cluster.sh sched install <repo>/provider/scheduler/spreadok.sh
# Use:      PUT /provider/tenants/<tenant>/placement {"policy": "spreadok"}  (or hubctl tenant set T policy spreadok)
# Remove a node from SKIP once its laptop boots guests again.
SKIP="hv202 hv203"
here=$(dirname "$0")
# on the hub the kit's spread.sh sits next to this file; `sched install` first tests it from the kit folder
for spread in "$here/spread.sh" /etc/lab/scheduler.d/spread.sh ./hub/rootfs/etc/lab/scheduler.d/spread.sh ./scheduler/spread.sh; do
  [ -f "$spread" ] && break
done
pat=$(echo "$SKIP" | sed 's/ /|/g')
grep -vE "^NODE name=($pat) " | sh "$spread"
