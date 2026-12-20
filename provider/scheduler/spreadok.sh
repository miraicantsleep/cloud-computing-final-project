#!/bin/sh
# spreadok - placement policy for vdc-cluster: spread a tenant's guests over LAPTOPS first.
#
# The kit's "spread" spreads over nodes (spokes) and weighs the PC only lightly, so a laptop with
# several empty spokes collects all of a tenant's guests: on 2026-12-20 both SaaS replicas, the
# router and both store copies ended up on laptop 4, so pulling that one laptop would have taken
# everything. This policy ranks by:
#   1. fewest guests of the tenant on the same PC (laptop)    -> a pulled laptop takes as little as possible
#   2. fewest guests of the tenant on the node
#   3. most RAM left after the guest
# It never places on the nodes in SKIP: hv202 and hv203 (laptop 2) do not boot guests (boot tests of
# 2026-12-19, before and after a restart of that laptop). Remove a node from SKIP once it does.
#
# Install:  sudo ./cluster.sh sched install <repo>/provider/scheduler/spreadok.sh
# Default:  SCHED_DEFAULT=spreadok in cluster.conf, then ./cluster.sh sched mode active
# Built from the kit's scheduler/template.sh (same input, output and plumbing).
exec awk -v skip="${SKIP:-hv202 hv203}" '
function v(i, k, d) {            # number of node i, or d when unknown ("-" or missing)
  if (!((i, k) in N) || N[i, k] == "-" || N[i, k] == "") return d
  return N[i, k] + 0
}
function policy_filter(i,   free) {
  if ((" " skip " ") ~ (" " N[i, "name"] " ")) return "in SKIP: guests do not boot on this node"
  free = v(i, "mem_total", 0) - v(i, "reserve", 512) - v(i, "booked_mem", 0)
  if (free < R["mem"] + 0) return sprintf("booked RAM: %d MB free, needs %d", free, R["mem"])
  return ""
}
function policy_score(i,   free) {
  free = v(i, "mem_total", 0) - v(i, "reserve", 512) - v(i, "booked_mem", 0) - R["mem"]
  # whole-laptop spread dominates; node spread and free RAM only break ties
  P[i] = 1000 - 100 * v(i, "host_tenant_guests", 0) - 10 * v(i, "tenant_guests", 0) + 5 * free / (v(i, "mem_total", 1) + 1)
  D[i] = sprintf(" pc=%s pc_tenant_guests=%d node_tenant_guests=%d free_after=%dMB", N[i, "host"],
                 v(i, "host_tenant_guests", 0), v(i, "tenant_guests", 0), free)
}
function kv(prefix, i,   j, p) {
  for (j = 2; j <= NF; j++) {
    p = index($j, "=")
    if (p > 1) { if (prefix == "R") R[substr($j, 1, p - 1)] = substr($j, p + 1)
                 else N[i, substr($j, 1, p - 1)] = substr($j, p + 1) }
  }
}
/^#/ || NF == 0 { next }
$1 == "REQUEST" { kv("R"); next }
$1 == "NODE"    { n++; kv("N", n); next }
END {
  m = 0; nskip = 0
  for (i = 1; i <= n; i++) {
    if (N[i, "safe"] != "1") { skip_l[++nskip] = N[i, "name"] " kit: " N[i, "why"]; continue }
    r = policy_filter(i)
    if (r != "") { skip_l[++nskip] = N[i, "name"] " " r; continue }
    policy_score(i); ok[++m] = i
  }
  for (a1 = 2; a1 <= m; a1++) {           # best first; ties: name
    t = ok[a1]
    for (b = a1 - 1; b >= 1; b--) {
      o = ok[b]
      if (P[o] > P[t] || (P[o] == P[t] && N[o, "name"] <= N[t, "name"])) break
      ok[b + 1] = o
    }
    ok[b + 1] = t
  }
  if (m > 0) print "CHOICE", N[ok[1], "name"]
  else print "NONE no node fits " R["name"] " (" R["mem"] " MB)"
  for (k = 1; k <= m; k++) printf "RANK %s %.1f%s\n", N[ok[k], "name"], P[ok[k]], D[ok[k]]
  for (k = 1; k <= nskip; k++) print "SKIP", skip_l[k]
  exit (m > 0 ? 0 : 2)
}'
