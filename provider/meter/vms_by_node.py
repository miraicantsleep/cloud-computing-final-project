#!/usr/bin/env python3
"""Metric command for vdc_meter.py: running VMs per tenant and the node that hosts them.

Prints `TENANT NODE COUNT`, so `vdc_meter.py --report` gives VM-hours both per tenant and per
node; adding up the nodes of each laptop shows how many VM-hours each laptop hosted.
See meter_api.py for the environment.
"""
from collections import Counter

from meter_api import cloud_api, run


def by_node(vms):
    return Counter((v["tenant"], v.get("node") or "-") for v in vms
                   if v.get("status") in ("active", "error") and v.get("state") == "running")


def main():
    for (tenant, node), n in sorted(by_node(cloud_api("/provider/vms?state=true")).items()):
        print(tenant, node, n)


if __name__ == "__main__":
    run("vms_by_node", main)
