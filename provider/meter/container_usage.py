#!/usr/bin/env python3
"""Metric command for vdc_meter.py: each tenant's running containers.

    container_usage.py vcpu-hours        TENANT - VALUE   vCPUs the running containers reserve
    container_usage.py container-hours   TENANT - VALUE   number of running containers

Metered every round as a gauge per hour, these give container vCPU-hours (charged) and
container-hours (usage). A container counts only while its host confirms it is running, so the
containers of a host that stopped answering are not counted. See meter_api.py for the environment.
"""
import argparse
from collections import defaultdict

from meter_api import run, running_containers

VALUE = {"vcpu-hours": lambda c: c["cpus"], "container-hours": lambda c: 1}


def per_tenant(listing, mode):
    totals = defaultdict(float)
    for c in listing:
        totals[c["tenant"]] += VALUE[mode](c)
    return dict(sorted(totals.items()))


def main(argv=None):
    ap = argparse.ArgumentParser(description="container usage lines for vdc_meter.py")
    ap.add_argument("mode", choices=sorted(VALUE))
    mode = ap.parse_args(argv).mode
    for tenant, total in per_tenant(running_containers(), mode).items():
        print(tenant, "-", round(total, 4))


if __name__ == "__main__":
    run("container_usage", main)
