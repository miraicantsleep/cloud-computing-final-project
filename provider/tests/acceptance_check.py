#!/usr/bin/env python3
"""Phase 5 / D2 customer acceptance check, from the customer's side only.

Uses nothing but the portal URL a customer gets (the portal passes /auth/ and /tenant/ to the
cloud API and serves /addon/... itself), with the customer's own login. It never uses a provider
account, so it shows the customer could do every step without the provider.

    PORTAL=http://<lab-pc>:8080 CUST_USER=<user> CUST_PASS=<pass> \
        python3 provider/tests/acceptance_check.py [--mask HOST]

Steps: log in; read the catalog (flavors, images); list the tenant's containers and their campus
port; GET that port from here (the campus PC); read /tenant/usage and /addon/usage for this month
and add them up the way the portal's invoice page does. Exit code 0 only when every step passes.
"""
import argparse
import datetime as dt
import json
import os
import sys
import urllib.parse
import urllib.request


def call(base, method, path, token=None, form=None):
    data = urllib.parse.urlencode(form).encode() if form else None
    req = urllib.request.Request(base + path, data=data, method=method)
    if token:
        req.add_header("Authorization", "Bearer " + token)
    if form:
        req.add_header("Content-Type", "application/x-www-form-urlencoded")
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.status, json.loads(r.read() or b"null")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mask", default="", help="address to print as <lab-pc>")
    a = ap.parse_args()
    base = os.environ["PORTAL"].rstrip("/")
    host = urllib.parse.urlparse(base).hostname
    m = (lambda s: s.replace(a.mask, "<lab-pc>")) if a.mask else (lambda s: s)
    ok = True

    def step(n, text, passed=True):
        nonlocal ok
        ok &= passed
        print(m(f"[{n}] {'PASS' if passed else 'FAIL'}  {text}"))

    _, tok = call(base, "POST", "/auth/token",
                  form={"username": os.environ["CUST_USER"], "password": os.environ["CUST_PASS"]})
    token = tok["access_token"]
    _, me = call(base, "GET", "/auth/me", token)
    step(1, f"portal login as customer: user={me.get('username')} role={me.get('role')} "
            f"tenant={me.get('tenant')}", me.get("role") == "consumer")

    _, flavors = call(base, "GET", "/tenant/flavors", token)
    _, images = call(base, "GET", "/tenant/images", token)
    fl = [(f["name"], f.get("price_per_hour")) for f in flavors]
    step(2, f"catalog: flavors={fl} images={[i['name'] for i in images]}", bool(flavors and images))

    _, ctrs = call(base, "GET", "/addon/containers", token)
    ctrs = ctrs.get("containers", ctrs) if isinstance(ctrs, dict) else ctrs
    running = [c for c in ctrs if str(c.get("state", c.get("status", ""))).startswith("run")]
    desc = [(c.get("name"), c.get("image"), c.get("host"),
             [p.get("connect") for p in c.get("ports") or [] if isinstance(p, dict)])
            for c in ctrs]
    step(3, f"own containers: {desc}", bool(running))

    reached = False
    for c in running:
        addrs = [p.get("connect") for p in c.get("ports") or [] if isinstance(p, dict)]
        if not addrs:
            addrs = [p for p in str(c.get("connect") or "").replace(",", " ").split() if ":" in p]
        for port in [x for x in addrs if x]:
            # the container service stores the campus address it had when the container was created;
            # after the lab PC changes address only the campus port still holds, so use the portal's host
            campus_port = port.split("->")[0].strip().rsplit(":", 1)[-1]
            url = f"http://{host}:{campus_port}/"
            try:
                with urllib.request.urlopen(url, timeout=10) as r:
                    body = r.read(2000).decode(errors="replace")
                title = body.split("<title>")[1].split("</title>")[0] if "<title>" in body else ""
                step(4, f"campus reachability: GET {url} -> HTTP {r.status} ({title})", r.status == 200)
                reached = True
            except OSError as e:
                step(4, f"campus reachability: GET {url} -> {e}", False)
                reached = True
    if not reached:
        step(4, "campus reachability: no campus port found on a running container", False)

    since = dt.date.today().replace(day=1).isoformat()
    _, usage = call(base, "GET", f"/tenant/usage?since={since}", token)
    _, addon = call(base, "GET", f"/addon/usage?since={since}", token)
    vm_cost = sum(l.get("cost", 0) for l in usage.get("lines", []))
    add_cost = sum(l.get("cost", 0) for l in addon.get("lines", []))
    for l in usage.get("lines", []):
        print(f"      vm      {l.get('vm'):<14} {l.get('flavor'):<15} {l.get('vm_hours'):>7} h  "
              f"cost {l.get('cost')}")
    for l in addon.get("lines", []):
        print(f"      metric  {l.get('metric'):<22} {str(l.get('vm')):<8} {l.get('quantity'):>9} "
              f"{l.get('unit')}  cost {l.get('cost')}")
    step(5, f"usage since {since}: /tenant/usage {len(usage.get('lines', []))} line(s), "
            f"/addon/usage {len(addon.get('lines', []))} line(s)", bool(usage.get("lines")))
    step(6, f"invoice {since[:7]} (open month): VM charges {vm_cost:.4f} + additional metrics "
            f"{add_cost:.4f} = total {vm_cost + add_cost:.4f}", True)

    print("[PASS] customer acceptance test, customer account only" if ok
          else "[FAIL] customer acceptance test")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
