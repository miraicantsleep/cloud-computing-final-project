#!/usr/bin/env python3
"""Idempotently ensure a campus port is booked for a VM via GET/POST /tenant/ports.

Used by paas/iac/site.yml (supports --check for Ansible check mode).
Outputs one JSON object: {"changed": bool, "campus_port": int|None, "connect": str|None}.
"""
import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "provider"))
from vdc_client import ApiError, Vdc  # noqa: E402


def ensure_port(vdc, target, port, protocol="tcp", check=False):
    existing = vdc.api("GET", "/tenant/ports") or []
    for p in existing:
        if (
            p.get("target") == target
            and int(p.get("port", -1)) == int(port)
            and p.get("protocol", "tcp") == protocol
        ):
            return {
                "changed": False,
                "campus_port": p.get("campus_port"),
                "connect": p.get("connect"),
            }
    if check:
        return {"changed": True, "campus_port": None, "connect": None}
    created = vdc.api("POST", "/tenant/ports", {"target": target, "port": int(port), "protocol": protocol})
    return {
        "changed": True,
        "campus_port": created.get("campus_port"),
        "connect": created.get("connect"),
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description="Idempotently book a tenant campus port")
    ap.add_argument("--target", required=True, help="VM name (e.g. paasctrl)")
    ap.add_argument("--port", type=int, required=True, help="Guest port (e.g. 8095)")
    ap.add_argument("--protocol", default="tcp", choices=("tcp", "udp"))
    ap.add_argument("--check", action="store_true", help="Dry-run: report whether booking is needed")
    args = ap.parse_args(argv)
    try:
        res = ensure_port(Vdc.from_env(), args.target, args.port, args.protocol, check=args.check)
    except (KeyError, ApiError, OSError) as e:
        print(f"ensure_port: {e}", file=sys.stderr)
        return 1
    print(json.dumps(res))
    return 0


if __name__ == "__main__":
    sys.exit(main())
