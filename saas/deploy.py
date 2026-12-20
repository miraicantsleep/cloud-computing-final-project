#!/usr/bin/env python3
"""Deploy, smoke-test, back up and roll back Note App, using only the PaaS CLI (paas/paas.py).

Rule 2: this script calls the PaaS CLI and the app's own HTTP endpoints; it never calls hubctl,
docker, the cloud API or the container service directly.

When SAAS_DATABASE_URL (or DATABASE_URL) is set in the environment, every replica connects directly
to the shared PostgreSQL database (e.g. Supabase) so all replicas stay in sync with no separate
store container. Use --db-schema to isolate staging and production tables in the same database.

    python3 saas/deploy.py deploy APP IMAGE [--db-schema SCHEMA] [--replicas N] [--smoke] [--e2e-isolation]
    python3 saas/deploy.py smoke URL [--e2e-isolation]
    python3 saas/deploy.py backup APP --out FILE              copy the whole store through the app
    python3 saas/deploy.py restore APP FILE                   load a backup into the store
    python3 saas/deploy.py rollback APP PREV_IMAGE [--db-schema SCHEMA]

SAAS_SECRET (environment) is the token-signing key; give the same value every time.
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
STORE_MEM_MB = 400      # more than half a container host: two store copies never share a host


class DeployError(Exception):
    pass


def validate_app_name(app):
    if not APP_NAME_RE.match(app):
        raise DeployError(
            f"invalid PaaS app name {app!r}: lowercase letters and digits only, "
            "starting with a letter, no hyphens, max 24 chars"
        )


def secret():
    value = os.environ.get("SAAS_SECRET", "")
    if not value:
        raise DeployError("set SAAS_SECRET: the token key and store key shared by the app and its store")
    return value


def run_paas(paas_cli, args, check=True):
    if not os.path.isfile(paas_cli):
        raise DeployError(f"PaaS CLI not found at {paas_cli}")
    proc = subprocess.run([sys.executable, paas_cli, *args], text=True, capture_output=True)
    if check and proc.returncode != 0:
        raise DeployError((proc.stderr or proc.stdout).strip() or f"paas exited with {proc.returncode}")
    return proc


def paas_apps(paas_cli):
    """{app: {"replicas": n, "address": campus or '-', "internal": host:port or '-'}} from `paas list`."""
    out = {}
    for line in run_paas(paas_cli, ["list"]).stdout.splitlines():
        cols = line.split("\t")
        if not cols or not cols[0]:
            continue
        info = dict(c.split("=", 1) for c in cols[1:] if "=" in c)
        out[cols[0]] = info
    return out


def app_url(paas_cli, app):
    addr = paas_apps(paas_cli).get(app, {}).get("address", "-")
    if not addr or addr == "-":
        raise DeployError(f"app {app!r} has no campus address (paas list)")
    return addr if addr.startswith("http") else f"http://{addr}"


def store_url(paas_cli, store):
    addr = paas_apps(paas_cli).get(store, {}).get("internal", "-")
    if not addr or addr == "-":
        raise DeployError(f"store app {store!r} not found: run `deploy.py store {store} IMAGE` first")
    return f"http://{addr}"


# kept for older callers and tests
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


def http_req(url, method="GET", body=None, token=None, timeout=10, headers=None):
    data = None if body is None else json.dumps(body).encode("utf-8")
    hdrs = dict(headers or {})
    if data is not None:
        hdrs["Content-Type"] = "application/json"
    if token:
        hdrs["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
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


def smoke_test(base_url, e2e_isolation=False, timeout=60, require_shared=False):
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
    if require_shared and payload.get("store") != "shared":
        raise DeployError(f"replica {payload.get('replica')} uses a local store, not the shared one")

    st_ui, _, ui_body = http_req(f"{base}/", timeout=10)
    if st_ui != 200 or "Note App" not in str(ui_body):
        raise DeployError(f"smoke UI check failed: status={st_ui}")

    if not e2e_isolation:
        return {"health": payload, "ui": st_ui}

    suffix = uuid.uuid4().hex[:6]
    cust_a, cust_b = f"smokea{suffix}", f"smokeb{suffix}"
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
    note_id = note_a["id"]

    # One copy of the data: whichever replica the router picks, the note and the login are there.
    replicas = set()
    for _ in range(8):
        st_r, hdr_r, _ = http_req(f"{base}/api/notes/{note_id}", "GET", token=tok_a)
        replicas.add(hdr_r.get("X-Replica"))
        if st_r != 200:
            raise DeployError(f"replica {hdr_r.get('X-Replica')} does not have the note: {st_r}")
        st_l, hdr_l, _ = http_req(f"{base}/api/login", "POST", {"customer": cust_a, "password": pw})
        replicas.add(hdr_l.get("X-Replica"))
        if st_l != 200:
            raise DeployError(f"replica {hdr_l.get('X-Replica')} does not know customer {cust_a}: {st_l}")

    # Cross-tenant isolation: cust_b must get 404 for cust_a's note and see an empty list
    st_iso, hdr_iso, _ = http_req(f"{base}/api/notes/{note_id}", "GET", token=tok_b)
    if st_iso != 404 or hdr_iso.get("X-Customer") != cust_b:
        raise DeployError(f"tenant isolation violated: status={st_iso} X-Customer={hdr_iso.get('X-Customer')}")
    st_list_b, _, list_b = http_req(f"{base}/api/notes", "GET", token=tok_b)
    if st_list_b != 200 or list_b.get("notes"):
        raise DeployError(f"cust_b list_notes should be empty: {list_b}")

    http_req(f"{base}/api/notes/{note_id}", "DELETE", token=tok_a)
    return {"health": payload, "ui": st_ui, "isolation": "404 verified", "customers": [cust_a, cust_b],
            "replicas_seen": sorted(r for r in replicas if r)}


def deploy_via_paas(paas_cli, app, image, replicas, port, env=None, mem_mb=None, internal=False, links=None,
                    start_links=None):
    validate_app_name(app)
    args = ["deploy", app, image, "--replicas", str(replicas), "--port", str(port)]
    for k, v in sorted((env or {}).items()):
        args += ["--env", f"{k}={v}"]
    for var, target in sorted((links or {}).items()):
        args += ["--link", f"{var}={target}"]
    for var, target in sorted((start_links or {}).items()):
        args += ["--start-link", f"{var}={target}"]
    if mem_mb:
        args += ["--mem-mb", str(mem_mb)]
    if internal:
        args.append("--internal")
    run_paas(paas_cli, args)     # on an existing app this is a rolling update


def cmd_store(args):
    validate_app_name(args.store)
    apps = paas_apps(args.paas_cli)
    if args.store in apps:
        # never redeployed here: a new container would start with an empty SQLite file
        print(f"store {args.store} exists: {store_url(args.paas_cli, args.store)}")
        return 0
    env = {"SAAS_ROLE": "store", "SAAS_SECRET": secret(), "SAAS_DB_PATH": "/data/noteapp.db"}
    start_links = None
    if getattr(args, "peer", None):
        store_url(args.paas_cli, args.peer)          # the peer must exist
        # a start link, not a plain link: resolved again whenever heal recreates this store (so it finds
        # its peer at the peer's current address) but never rolled into a running store, which would
        # start it empty
        start_links = {"SAAS_PEER_URL": args.peer}
    deploy_via_paas(args.paas_cli, args.store, args.image, 1, 80, internal=True, mem_mb=STORE_MEM_MB, env=env,
                    start_links=start_links)
    print(f"store {args.store} created: {store_url(args.paas_cli, args.store)}")
    return 0


def database_url():
    return (os.environ.get("SAAS_DATABASE_URL") or os.environ.get("DATABASE_URL") or "").strip()


def app_env(args):
    env = {"SAAS_SECRET": secret()}
    dsn = database_url()
    if dsn:
        env["SAAS_DATABASE_URL"] = dsn
        if getattr(args, "db_schema", None):
            env["SAAS_DB_SCHEMA"] = args.db_schema
    return env


def app_links(args):
    if database_url() or not getattr(args, "store", None):
        return None
    links = {}
    for var, store in (("SAAS_STORE_URL", args.store), ("SAAS_STORE_URL_2", getattr(args, "store2", None))):
        if store:
            store_url(args.paas_cli, store)         # fails early when the store app is missing
            links[var] = store
    return links


def cmd_deploy(args):
    env = app_env(args)
    links = app_links(args)
    deploy_via_paas(args.paas_cli, args.app, args.image, args.replicas, args.port, env=env,
                    mem_mb=args.mem_mb, links=links)
    url = app_url(args.paas_cli, args.app)
    print(f"deployed {args.app} image={args.image} replicas={args.replicas} url={url}")
    if args.smoke:
        require_shared = bool("SAAS_DATABASE_URL" in env or links)
        res = smoke_test(url, e2e_isolation=args.e2e_isolation, timeout=args.timeout,
                         require_shared=require_shared)
        print(f"smoke OK: {json.dumps(res)}")
    return 0


def cmd_smoke(args):
    res = smoke_test(args.url, e2e_isolation=args.e2e_isolation, timeout=args.timeout)
    print(f"smoke OK: {json.dumps(res)}")
    return 0


def cmd_rollback(args):
    env = app_env(args)
    links = app_links(args)
    deploy_via_paas(args.paas_cli, args.app, args.prev_image, args.replicas, args.port, env=env,
                    links=links)
    url = app_url(args.paas_cli, args.app)
    require_shared = bool("SAAS_DATABASE_URL" in env or links)
    res = smoke_test(url, e2e_isolation=False, timeout=args.timeout, require_shared=require_shared)
    print(f"rolled back {args.app} to {args.prev_image} url={url} health={res['health']}")
    return 0


def cmd_backup(args):
    url = app_url(args.paas_cli, args.app)
    st, _, data = http_req(f"{url}/admin/export", headers={"X-Store-Key": secret()}, timeout=30)
    if st != 200:
        raise DeployError(f"export failed: {st} {data}")
    tmp = args.out + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f)
    os.replace(tmp, args.out)
    print(f"backup {args.out}: {len(data['customers'])} customers, {len(data['notes'])} notes")
    return 0


def cmd_restore(args):
    url = app_url(args.paas_cli, args.app)
    with open(args.file, encoding="utf-8") as f:
        data = json.load(f)
    st, _, res = http_req(f"{url}/admin/import", "POST", data, headers={"X-Store-Key": secret()}, timeout=60)
    if st != 200:
        raise DeployError(f"import failed: {st} {res}")
    print(f"restored into {args.app}: added {res}")
    return 0


def cmd_repoint(args):
    want = store_url(args.paas_cli, args.store)
    current = {}
    for line in run_paas(args.paas_cli, ["env", args.app]).stdout.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            current[k] = v
    if current.get("SAAS_STORE_URL") == want:
        print(f"{args.app} already uses {want}")
        return 0
    run_paas(args.paas_cli, ["env", args.app, f"SAAS_STORE_URL={want}"])   # rolling update
    print(f"{args.app} now uses {want}")
    return 0


def build_parser():
    p = argparse.ArgumentParser(description="Deploy Note App SaaS via the PaaS CLI")
    p.add_argument("--paas-cli", default=DEFAULT_PAAS_CLI)
    sub = p.add_subparsers(dest="cmd", required=True)

    st = sub.add_parser("store", help="create a legacy shared store app once")
    st.add_argument("store")
    st.add_argument("image")
    st.add_argument("--peer", help="the other store copy: an empty store copies its data from it at start")
    st.set_defaults(func=cmd_store)

    d = sub.add_parser("deploy", help="deploy or rolling-update the app, then optionally smoke-test it")
    d.add_argument("app")
    d.add_argument("image")
    d.add_argument("--store", help="legacy store app whose internal address goes into SAAS_STORE_URL")
    d.add_argument("--store2", help="legacy second store copy for SAAS_STORE_URL_2")
    d.add_argument("--db-schema", help="PostgreSQL schema name (sets SAAS_DB_SCHEMA, e.g. staging or public)")
    d.add_argument("--replicas", type=int, default=2)
    d.add_argument("--port", type=int, default=80)
    d.add_argument("--mem-mb", type=int)
    d.add_argument("--smoke", action="store_true")
    d.add_argument("--e2e-isolation", action="store_true")
    d.add_argument("--timeout", type=int, default=90)
    d.set_defaults(func=cmd_deploy)

    s = sub.add_parser("smoke", help="health, UI and optional multi-tenant isolation smoke test")
    s.add_argument("url")
    s.add_argument("--e2e-isolation", action="store_true")
    s.add_argument("--timeout", type=int, default=60)
    s.set_defaults(func=cmd_smoke)

    b = sub.add_parser("backup", help="export the whole store through the app")
    b.add_argument("app")
    b.add_argument("--out", required=True)
    b.set_defaults(func=cmd_backup)

    r = sub.add_parser("restore", help="import a backup into the store")
    r.add_argument("app")
    r.add_argument("file")
    r.set_defaults(func=cmd_restore)

    rp = sub.add_parser("repoint", help="point the app at the store's current internal address")
    rp.add_argument("app")
    rp.add_argument("--store", required=True)
    rp.set_defaults(func=cmd_repoint)

    rb = sub.add_parser("rollback", help="redeploy the previous image tag")
    rb.add_argument("app")
    rb.add_argument("prev_image")
    rb.add_argument("--store")
    rb.add_argument("--store2")
    rb.add_argument("--db-schema", help="PostgreSQL schema name (sets SAAS_DB_SCHEMA)")
    rb.add_argument("--replicas", type=int, default=2)
    rb.add_argument("--port", type=int, default=80)
    rb.add_argument("--timeout", type=int, default=90)
    rb.set_defaults(func=cmd_rollback)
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
