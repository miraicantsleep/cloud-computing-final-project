#!/usr/bin/env python3
"""Deploy, smoke-test, and roll back CloudNotes SaaS strictly through the PaaS CLI.

Rule 2 compliance: this script invokes only the PaaS CLI (`paas/paas.py`) and the SaaS HTTP
endpoint; it never touches `hubctl`, `docker`, Cloud API, or `vdc-containers` directly.

    python3 saas/deploy.py deploy APP IMAGE [--replicas N] [--port 80] [--recreate-on-exists] [--smoke] [--e2e-isolation]
    python3 saas/deploy.py smoke URL [--e2e-isolation] [--timeout 60]
    python3 saas/deploy.py rollback APP PREV_IMAGE [--replicas N] [--port 80]
"""
import argparse
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_PAAS_CLI = os.path.abspath(os.path.join(HERE, "..", "paas", "paas.py"))
APP_NAME_RE = re.compile(r"^[a-z][a-z0-9]{0,23}$")


class DeployError(Exception):
    pass


def validate_app_name(app):
    if not APP_NAME_RE.match(app):
        raise DeployError(
            f"invalid PaaS app name {app!r}: lowercase letters and digits only, "
            "starting with a letter, no hyphens, max 24 chars"
        )


def run_paas(paas_cli, args, check=True):
    if not os.path.isfile(paas_cli):
        raise DeployError(f"PaaS CLI not found at {paas_cli}")
    proc = subprocess.run([sys.executable, paas_cli, *args], text=True, capture_output=True)
    if check and proc.returncode != 0:
        raise DeployError((proc.stderr or proc.stdout).strip() or f"paas exited with {proc.returncode}")
    return proc


def parse_campus_url(list_output, app):
    for line in list_output.splitlines():
        cols = line.split("\t")
        if cols and cols[0] == app:
            for col in cols[1:]:
                if col.startswith("address="):
                    addr = col.split("=", 1)[1].strip()
                    if addr and addr != "-":
                        return addr if addr.startswith("http") else f"http://{addr}"
    raise DeployError(f"could not resolve campus URL for {app!r} from paas list")


def http_req(url, method="GET", body=None, token=None, timeout=10):
    data = None if body is None else json.dumps(body).encode("utf-8")
    headers = {}
    if data is not None:
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            ctype = r.headers.get("Content-Type", "")
            parsed = json.loads(raw) if "application/json" in ctype else raw.decode(errors="replace")
            return r.status, dict(r.headers), parsed
    except urllib.error.HTTPError as e:
        with e:
            raw = e.read().decode(errors="replace")
        try:
            parsed = json.loads(raw)
        except ValueError:
            parsed = raw
        return e.code, dict(e.headers), parsed


def smoke_test(base_url, e2e_isolation=False, timeout=60):
    base = base_url.rstrip("/")
    deadline = time.time() + timeout
    last_err = None
    while time.time() < deadline:
        try:
            st, _, payload = http_req(f"{base}/health", timeout=5)
            if st == 200 and isinstance(payload, dict) and payload.get("status") == "ok":
                break
            last_err = f"/health -> {st} {payload}"
        except (urllib.error.URLError, OSError) as e:
            last_err = str(e)
        time.sleep(2)
    else:
        raise DeployError(f"smoke test timed out waiting for {base}/health: {last_err}")

    st_ui, _, ui_body = http_req(f"{base}/", timeout=10)
    if st_ui != 200 or "CloudNotes" not in str(ui_body):
        raise DeployError(f"smoke UI check failed: status={st_ui}")

    if not e2e_isolation:
        return {"health": payload, "ui": st_ui}

    suffix = uuid.uuid4().hex[:6]
    cust_a = f"smokea{suffix}"
    cust_b = f"smokeb{suffix}"
    pw = f"SmokePass_{suffix}!"

    st_a, hdr_a, body_a = http_req(f"{base}/api/signup", "POST", {"customer": cust_a, "password": pw})
    st_b, hdr_b, body_b = http_req(f"{base}/api/signup", "POST", {"customer": cust_b, "password": pw})
    if st_a != 201 or st_b != 201:
        raise DeployError(f"signup smoke failed: a={st_a} b={st_b}")
    if hdr_a.get("X-Customer") != cust_a or hdr_b.get("X-Customer") != cust_b:
        raise DeployError(f"X-Customer header mismatch: a={hdr_a.get('X-Customer')} b={hdr_b.get('X-Customer')}")

    tok_a, tok_b = body_a["token"], body_b["token"]
    st_na, hdr_na, note_a = http_req(
        f"{base}/api/notes", "POST", {"title": "Alpha Secret", "body": "tenant-a-only"}, token=tok_a
    )
    if st_na != 201 or hdr_na.get("X-Customer") != cust_a:
        raise DeployError(f"create note failed: {st_na} {note_a}")

    # Cross-tenant isolation: cust_b must get 404 when reading/updating/deleting cust_a's note
    note_id = note_a["id"]
    st_iso, hdr_iso, _ = http_req(f"{base}/api/notes/{note_id}", "GET", token=tok_b)
    if st_iso != 404 or hdr_iso.get("X-Customer") != cust_b:
        raise DeployError(f"tenant isolation violated: status={st_iso} X-Customer={hdr_iso.get('X-Customer')}")

    st_list_b, _, list_b = http_req(f"{base}/api/notes", "GET", token=tok_b)
    if st_list_b != 200 or list_b.get("notes"):
        raise DeployError(f"cust_b list_notes should be empty: {list_b}")

    # Clean up temporary note
    http_req(f"{base}/api/notes/{note_id}", "DELETE", token=tok_a)
    return {"health": payload, "ui": st_ui, "isolation": "404 verified", "customers": [cust_a, cust_b]}


def deploy_via_paas(paas_cli, app, image, replicas, port, recreate_on_exists=False):
    validate_app_name(app)
    args = ["deploy", app, image, "--replicas", str(replicas), "--port", str(port)]
    proc = run_paas(paas_cli, args, check=False)
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout).strip()
        if recreate_on_exists and "exists" in err.lower():
            run_paas(paas_cli, ["delete", app])
            run_paas(paas_cli, args)
        else:
            raise DeployError(err or f"paas deploy exited with {proc.returncode}")
    listing = run_paas(paas_cli, ["list"]).stdout
    return parse_campus_url(listing, app)


def cmd_deploy(args):
    url = deploy_via_paas(
        args.paas_cli, args.app, args.image, args.replicas, args.port, recreate_on_exists=args.recreate_on_exists
    )
    print(f"deployed {args.app} image={args.image} replicas={args.replicas} url={url}")
    if args.smoke:
        res = smoke_test(url, e2e_isolation=args.e2e_isolation, timeout=args.timeout)
        print(f"smoke OK: {json.dumps(res)}")
    return 0


def cmd_smoke(args):
    res = smoke_test(args.url, e2e_isolation=args.e2e_isolation, timeout=args.timeout)
    print(f"smoke OK: {json.dumps(res)}")
    return 0


def cmd_rollback(args):
    url = deploy_via_paas(
        args.paas_cli, args.app, args.prev_image, args.replicas, args.port, recreate_on_exists=True
    )
    res = smoke_test(url, e2e_isolation=False, timeout=args.timeout)
    print(f"rolled back {args.app} to {args.prev_image} url={url} health={res['health']}")
    return 0


def build_parser():
    p = argparse.ArgumentParser(description="Deploy CloudNotes SaaS via PaaS CLI")
    sub = p.add_subparsers(dest="cmd", required=True)

    d = sub.add_parser("deploy", help="deploy app via paas.py and optionally run smoke test")
    d.add_argument("app")
    d.add_argument("image")
    d.add_argument("--replicas", type=int, default=2)
    d.add_argument("--port", type=int, default=80)
    d.add_argument("--paas-cli", default=DEFAULT_PAAS_CLI)
    d.add_argument("--recreate-on-exists", action="store_true")
    d.add_argument("--smoke", action="store_true")
    d.add_argument("--e2e-isolation", action="store_true")
    d.add_argument("--timeout", type=int, default=90)
    d.set_defaults(func=cmd_deploy)

    s = sub.add_parser("smoke", help="run health, UI, and optional multi-tenant isolation smoke test")
    s.add_argument("url")
    s.add_argument("--e2e-isolation", action="store_true")
    s.add_argument("--timeout", type=int, default=60)
    s.set_defaults(func=cmd_smoke)

    r = sub.add_parser("rollback", help="redeploy previous image tag via paas.py")
    r.add_argument("app")
    r.add_argument("prev_image")
    r.add_argument("--replicas", type=int, default=2)
    r.add_argument("--port", type=int, default=80)
    r.add_argument("--paas-cli", default=DEFAULT_PAAS_CLI)
    r.add_argument("--timeout", type=int, default=90)
    r.set_defaults(func=cmd_rollback)
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except DeployError as e:
        print(f"deploy: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
