#!/usr/bin/env python3
import argparse
import os
import sys
import urllib.parse

PROVIDER_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROVIDER_DIR)
from vdc_client import ApiError, Vdc


def empty_hosts(hosts):
    return [
        h for h in hosts
        if h.get("status") == "ready"
        and not h.get("containers")
        and not h.get("stacks")
    ]


def scale_down(vdc, tenant=None, dry_run=False):
    query = ("?" + urllib.parse.urlencode({"tenant": tenant})) if tenant else ""
    hosts = vdc.containers("GET", "/hosts" + query)
    targets = empty_hosts(hosts)
    results = []
    for h in targets:
        name = h["name"]
        if dry_run:
            results.append((name, "would delete"))
            continue
        try:
            job = vdc.containers("DELETE", "/hosts/" + urllib.parse.quote(name, safe=""))
            vdc.wait(job, "containers")
            results.append((name, "deleted"))
        except ApiError as e:
            if e.status == 409:
                results.append((name, f"skipped ({e.detail})"))
            else:
                raise
    return results


def main(argv=None):
    ap = argparse.ArgumentParser(description="Delete empty ready container hosts")
    ap.add_argument("--tenant", help="limit to one tenant (provider account only)")
    ap.add_argument("--dry-run", action="store_true", help="list empty hosts without deleting")
    args = ap.parse_args(argv)
    try:
        results = scale_down(Vdc.from_env(), tenant=args.tenant, dry_run=args.dry_run)
    except KeyError as e:
        return f"scale_down_hosts: missing {e.args[0]} (env VDC_API, VDC_USER, VDC_PASS)"
    except ApiError as e:
        return f"scale_down_hosts: API answered {e}"
    except (OSError, ValueError) as e:
        return f"scale_down_hosts: {e}"
    if not results:
        print("no empty container hosts")
    for name, action in results:
        print(f"{name}: {action}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
