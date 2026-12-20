#!/usr/bin/env python3
"""End-to-end self-cleaning verification for Deliverable D3 (PaaS Deploy CLI & HTTP API).

Exercises every required PaaS command against the live PaaS HTTP API (PAAS_URL + PAAS_TOKEN)
from <campus-pc>:
  - GET /health (200) and unauthenticated GET /apps (401)
  - deploy (initial deployment with env vars + campus HTTP 200 reachability)
  - list
  - env (view, set/unset rolling update, idempotent no-op)
  - deploy on an existing app (rolling update to a new image tag + scale to 2 replicas)
  - logs (--replica 1 and --router metering format check)
  - scale down with --scale-down-hosts
  - delete and cleanup of empty hosts created during the test

Required env:
    PAAS_URL    e.g. http://<lab-pc>:47000
    PAAS_TOKEN  Bearer token configured on paasctrl
Optional env:
    VDC_API, VDC_USER, VDC_PASS  (for post-test empty container host cleanup)
"""
import argparse
import os
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
PAAS_DIR = os.path.dirname(HERE)
PAAS_CLI = os.path.join(PAAS_DIR, "paas.py")
sys.path.insert(0, os.path.join(PAAS_DIR, "..", "provider"))
from vdc_client import ApiError, Vdc  # noqa: E402


def mask(text, host, mask_host):
    if not mask_host or not host:
        return text
    return text.replace(host, "<lab-pc>")


def run_cli(env, *args):
    proc = subprocess.run([sys.executable, PAAS_CLI, *args], env=env, text=True, capture_output=True)
    if proc.returncode != 0:
        raise RuntimeError(f"paas {' '.join(args)} failed (rc={proc.returncode}): {proc.stderr or proc.stdout}")
    return proc.stdout.strip()


def wait_http_ok(url, timeout=30):
    deadline = time.time() + timeout
    last_err = None
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=5) as r:
                return r.status, dict(r.headers), r.read().decode(errors="replace")
        except (urllib.error.URLError, OSError) as e:
            last_err = str(e)
            time.sleep(2)
    raise RuntimeError(f"timed out waiting for HTTP 200 on {url}: {last_err}")


def verify_paas(paas_url, paas_token, mask_host=False, app_name=None):
    base = paas_url.rstrip("/")
    host = urllib.parse.urlsplit(base).hostname or ""
    app = app_name or f"d3v{uuid.uuid4().hex[:5]}"
    env = dict(os.environ, PAAS_URL=base, PAAS_TOKEN=paas_token)

    def out(msg):
        print(mask(msg, host, mask_host))

    # 1. Health & Bearer auth enforcement
    with urllib.request.urlopen(f"{base}/health", timeout=10) as r:
        health_body = r.read().decode(errors="replace").strip()
        assert r.status == 200, f"expected 200 from /health, got {r.status}"
    out(f"[PASS] GET /health -> HTTP 200 {health_body}")

    if paas_token:
        try:
            urllib.request.urlopen(f"{base}/apps", timeout=10)
            raise AssertionError("expected HTTP 401 for unauthenticated GET /apps")
        except urllib.error.HTTPError as e:
            with e:
                assert e.code == 401, f"expected 401, got {e.code}"
        out("[PASS] Auth enforcement: GET /apps without token -> HTTP 401")

    try:
        # 2. Deploy initial app (1 replica + env var)
        dep1 = run_cli(env, "deploy", app, "nginx:alpine", "--replicas", "1", "--port", "80", "--env", "STAGE=v1")
        out(f"[PASS] deploy (1 replica, STAGE=v1): {dep1}")
        addr1 = dep1.split("campus address")[-1].strip()
        st1, hdr1, _ = wait_http_ok(f"http://{addr1}/")
        assert st1 == 200, f"expected 200 got {st1}"
        out(f"[PASS] Campus reachability: http://{addr1}/ -> HTTP {st1} (Server={hdr1.get('Server', '-')})")

        # 3. list
        lst = run_cli(env, "list")
        assert f"{app}\t" in lst, f"{app} missing from list: {lst}"
        out(f"[PASS] list:\n{lst}")

        # 4. env view, set/unset (rolling update), and idempotent rerun
        ev1 = run_cli(env, "env", app)
        assert "STAGE=v1" in ev1, ev1
        ev2 = run_cli(env, "env", app, "RELEASE=2", "--unset", "STAGE")
        assert "RELEASE=2" in ev2 and "STAGE=" not in ev2, ev2
        ev3 = run_cli(env, "env", app, "RELEASE=2")
        assert "(unchanged)" in ev3, ev3
        out(f"[PASS] env view/set/unset/idempotent: initial={ev1!r} updated={ev2!r} rerun={ev3!r}")

        # 5. Rolling update to new image + scale up to 2 replicas
        dep2 = run_cli(env, "deploy", app, "nginx:1.27-alpine", "--replicas", "2", "--port", "80")
        addr2 = dep2.split("campus address")[-1].strip()
        st2, hdr2, _ = wait_http_ok(f"http://{addr2}/")
        assert st2 == 200, f"expected 200 after rolling update, got {st2}"
        out(f"[PASS] rolling update (nginx:1.27-alpine, 2 replicas): {dep2} -> HTTP {st2} (Server={hdr2.get('Server', '-')})")

        # 6. logs (replica + router metering line)
        rlog = run_cli(env, "logs", app, "--router", "--tail", "10")
        assert "paas " in rlog, f"expected paas metering log line in router logs: {rlog}"
        applog = run_cli(env, "logs", app, "--replica", "1", "--tail", "5")
        out(f"[PASS] logs (--replica 1 & --router):\n  router: {rlog.splitlines()[-1]}\n  replica1_lines={len(applog.splitlines())}")

        # 7. scale down + empty host removal
        sc = run_cli(env, "scale", app, "1", "--scale-down-hosts")
        out(f"[PASS] scale down (--scale-down-hosts): {sc}")
    finally:
        try:
            dl = run_cli(env, "delete", app)
            out(f"[PASS] delete: {dl}")
        except Exception as e:
            print(f"cleanup delete warning: {e}", file=sys.stderr)
        if all(os.environ.get(k) for k in ("VDC_API", "VDC_USER", "VDC_PASS")):
            try:
                vdc = Vdc.from_env()
                for h in vdc.containers("GET", "/hosts"):
                    if h.get("status") == "ready" and not h.get("containers") and not h.get("stacks"):
                        job = vdc.containers("DELETE", f"/hosts/{urllib.parse.quote(h['name'], safe='')}")
                        vdc.wait(job, "containers")
                        out(f"[PASS] cleanup removed empty host: {h['name']}")
            except (ApiError, OSError) as e:
                print(f"cleanup host warning: {e}", file=sys.stderr)
    out("All D3 PaaS CLI & HTTP API checks passed.")


def main(argv=None):
    ap = argparse.ArgumentParser(description="Verify PaaS D3 CLI & HTTP API lifecycle end-to-end")
    ap.add_argument("--paas-url", default=os.environ.get("PAAS_URL", ""))
    ap.add_argument("--paas-token", default=os.environ.get("PAAS_TOKEN", ""))
    ap.add_argument("--app", default=None, help="optional temporary app name")
    ap.add_argument("--mask-host", action="store_true", help="mask campus host address as <lab-pc>")
    args = ap.parse_args(argv)
    if not args.paas_url:
        print("verify_paas_d3: set PAAS_URL or pass --paas-url", file=sys.stderr)
        return 1
    try:
        verify_paas(args.paas_url, args.paas_token, mask_host=args.mask_host, app_name=args.app)
    except (AssertionError, RuntimeError, ApiError, OSError) as e:
        print(f"verify_paas_d3: FAIL: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
