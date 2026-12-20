#!/usr/bin/env python3
"""Verification script for Role 1 (DC Operations & Resource Pooling).

Checks the cluster's node inventory, host-ID coverage, pooled RAM capacity, and (optionally)
runs a live multi-host placement smoke check through the Cloud API from <campus-pc> or <lab-pc>.

Required env:
    VDC_API     e.g. http://<lab-pc>:36100
    VDC_USER    provider username (e.g. admin)
    VDC_PASS    provider password
"""
import argparse
import os
import re
import sys
import urllib.parse
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
PROVIDER_DIR = os.path.dirname(HERE)
sys.path.insert(0, PROVIDER_DIR)

from vdc_client import ApiError, Vdc  # noqa: E402

SPOKE_RE = re.compile(r"^hv(\d+)(\d{2})$")


def host_id_for_node(name):
    """Map a vdc-cluster node name to its physical/host ID (hub and hv1xx -> 1, hvNxx -> N)."""
    if name == "hub":
        return 1
    m = SPOKE_RE.match(name)
    if m:
        return int(m.group(1))
    return None


def summarize_pool(nodes, expected_hosts=(1, 2, 3, 4, 5)):
    """Compute host coverage, readiness, and pooled memory metrics from /provider/nodes."""
    ready = []
    not_ready = []
    by_host = {}
    total_mem_mb = 0
    free_mem_mb = 0
    guests = 0

    for n in nodes:
        name = n["name"]
        status = n.get("status", "unknown")
        hid = host_id_for_node(name)
        if hid is not None:
            by_host.setdefault(hid, []).append(name)
        if status == "Ready":
            ready.append(name)
        else:
            not_ready.append((name, status))
        total_mem_mb += int(n.get("mem_total_mb") or n.get("ram_total_mb") or 0)
        free_mem_mb += int(n.get("mem_free_mb") or n.get("ram_free_mb") or 0)
        guests += int(n.get("guests") or 0)

    missing_hosts = [h for h in expected_hosts if h not in by_host]
    return {
        "total_nodes": len(nodes),
        "ready_nodes": sorted(ready),
        "not_ready": not_ready,
        "by_host": {h: sorted(v) for h, v in sorted(by_host.items())},
        "missing_hosts": missing_hosts,
        "total_mem_mb": total_mem_mb,
        "free_mem_mb": free_mem_mb,
        "guests": guests,
    }


def mask_text(text, host, mask_host):
    if not mask_host or not host:
        return text
    return text.replace(host, "<lab-pc>")


def _cleanup_spread_tenant(vdc, tvdc, tname, vm_names):
    client = tvdc or vdc
    for vm in vm_names:
        try:
            client.wait(client.api("DELETE", f"/tenant/vms/{vm}"), "api")
        except ApiError:
            pass
    for user in vdc.api("GET", "/provider/users"):
        if user.get("tenant") == tname:
            try:
                vdc.api("DELETE", f"/provider/users/{user['username']}")
            except ApiError:
                pass
    try:
        vdc.api("DELETE", f"/provider/tenants/{tname}")
    except ApiError:
        pass


def check_cluster(vdc, expected_hosts=(1, 2, 3, 4, 5), spread_test=False, mask_host=False):
    api_host = urllib.parse.urlsplit(vdc.bases["api"]).hostname
    nodes = vdc.api("GET", "/provider/nodes")
    summary = summarize_pool(nodes, expected_hosts=expected_hosts)

    if summary["not_ready"]:
        raise AssertionError(f"nodes not Ready: {summary['not_ready']}")
    if summary["missing_hosts"]:
        raise AssertionError(f"missing host IDs: {summary['missing_hosts']}")

    host_counts = ", ".join(f"PC{h}:{len(v)}" for h, v in summary["by_host"].items())
    print(
        f"[PASS] Nodes Ready: {len(summary['ready_nodes'])}/{summary['total_nodes']} "
        f"across {len(summary['by_host'])} hosts ({host_counts})"
    )
    print(
        f"[PASS] Pooled capacity: free={summary['free_mem_mb']} MB / "
        f"total={summary['total_mem_mb']} MB (active guests={summary['guests']})"
    )

    if not spread_test:
        return summary

    # Create a temporary tenant and boot 3 tiny cirros VMs to confirm spread across distinct hosts.
    suffix = uuid.uuid4().hex[:4]
    tname, uname, upass = f"dcpool{suffix}", f"dcusr{suffix}", f"DcPool_{suffix}!"
    vm_names = [f"dcvm{suffix}{i}" for i in (1, 2, 3)]
    created_tenant = False
    tvdc = None
    try:
        vdc.api(
            "POST",
            "/provider/tenants",
            {"name": tname, "admin_username": uname, "admin_password": upass},
        )
        created_tenant = True
        tvdc = Vdc(vdc.bases["api"], vdc.bases["containers"], uname, upass)
        for vm in vm_names:
            job = tvdc.api("POST", "/tenant/vms", {"name": vm, "flavor": "tiny", "image": "cirros"})
            tvdc.wait(job, "api")

        all_vms = {v["name"]: v for v in vdc.api("GET", "/provider/vms")}
        placed = {vm: all_vms[vm]["node"] for vm in vm_names if vm in all_vms}
        hosts_used = {host_id_for_node(node) for node in placed.values()}
        if len(set(placed.values())) < 3:
            raise AssertionError(f"expected 3 distinct nodes from spread scheduler, got {placed}")
        msg = (
            f"[PASS] Resource pooling spread test: placed {placed} "
            f"across {len(hosts_used)} distinct host(s)"
        )
        print(mask_text(msg, api_host, mask_host))
    finally:
        if created_tenant:
            _cleanup_spread_tenant(vdc, tvdc, tname, vm_names)
    return summary


def main(argv=None):
    ap = argparse.ArgumentParser(description="Verify Role 1 DC Operations and Resource Pooling")
    ap.add_argument("--hosts", default="1,2,3,4,5", help="comma-separated expected host IDs (default 1,2,3,4,5)")
    ap.add_argument("--spread-test", action="store_true", help="boot 3 temporary cirros VMs and confirm multi-node spread")
    ap.add_argument("--mask-host", action="store_true", help="mask campus host address as <lab-pc>")
    args = ap.parse_args(argv)
    expected = tuple(int(x.strip()) for x in args.hosts.split(",") if x.strip())
    try:
        check_cluster(Vdc.from_env(), expected_hosts=expected, spread_test=args.spread_test, mask_host=args.mask_host)
    except (KeyError, ApiError, AssertionError, OSError) as e:
        print(f"verify_dc_operations: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
