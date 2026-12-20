#!/usr/bin/env python3
"""Make the cloud's machine types (flavors) match the "flavors" list in pricing.json.

Creates or changes each listed flavor through the provider API, leaving equal ones alone, and
names any flavor the cloud has that the file does not list (it is kept: VMs may use it).
Reads VDC_API, VDC_USER and VDC_PASS (a provider account).

    python3 provider/catalog/set_flavors.py [provider/pricing.json]
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PROVIDER_DIR = os.path.dirname(HERE)
sys.path.insert(0, PROVIDER_DIR)
from vdc_client import ApiError, Vdc

FIELDS = ("name", "vcpus", "mem_mb", "disk_gb", "price_per_hour")


def load_flavors(path):
    with open(path) as f:
        flavors = json.load(f)["flavors"]
    return [{k: fl[k] for k in FIELDS} for fl in flavors]


def set_flavors(vdc, wanted):
    """[(name, 'created' | 'changed' | 'unchanged' | 'not in the file')]"""
    have = {f["name"]: {k: f.get(k) for k in FIELDS} for f in vdc.api("GET", "/provider/flavors")}
    out = []
    for flavor in wanted:
        old = have.pop(flavor["name"], None)
        if old == flavor:
            out.append((flavor["name"], "unchanged"))
            continue
        vdc.api("PUT", f"/provider/flavors/{flavor['name']}", flavor)
        out.append((flavor["name"], "created" if old is None else "changed"))
    return out + [(name, "not in the file") for name in sorted(have)]


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    path = argv[0] if argv else os.path.join(PROVIDER_DIR, "pricing.json")
    try:
        wanted = load_flavors(path)
    except (OSError, ValueError, KeyError, TypeError) as e:
        return f"set_flavors: {path}: no flavors list with {', '.join(FIELDS)} ({e})"
    try:
        result = set_flavors(Vdc.from_env(), wanted)
    except KeyError as e:
        return f"set_flavors: missing {e.args[0]} (env VDC_API, VDC_USER, VDC_PASS, or a field in the API reply)"
    except ApiError as e:
        return f"set_flavors: the API answered {e}"
    except ValueError as e:
        return f"set_flavors: unexpected reply from the API ({e})"
    except OSError as e:
        return f"set_flavors: the API does not answer ({getattr(e, 'reason', e)})"
    for name, what in result:
        print(f"{name}: {what}")


if __name__ == "__main__":
    sys.exit(main())
