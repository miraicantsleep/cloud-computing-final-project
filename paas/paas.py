"""PaaS CLI and core engine on top of the vdc container service.

An app is N replica containers <app>-1 .. <app>-N plus one nginx container <app>-router, the
app's public entry. The router logs one line per request to stdout:

    paas <msec> <status> <customer>

where customer is the upstream's X-Customer response header, or "-" when it sends none.
The meter (provider/meter/app_usage.py) counts these lines; keep the names and the line as they are.

    python3 paas.py deploy APP IMAGE [--replicas N] [--port P] [--mem-mb MB] [--env KEY=VALUE ...] [--internal]
    python3 paas.py deploy APP --demo [--replicas N] [--port P] [--mem-mb MB]
    python3 paas.py scale APP N [--scale-down-hosts]
    python3 paas.py logs APP [--tail N] [--replica N | --router]
    python3 paas.py env APP [KEY=VALUE ...] [--unset KEY ...]
    python3 paas.py heal APP
    python3 paas.py list
    python3 paas.py delete APP

deploy on an existing app performs a rolling update (replaces replicas one at a time while keeping
the router up). scale and env reload the router in place so its campus port and logs stay intact.
A public app's campus port is a tenant port the PaaS books for the router; when the router has to be
recreated on another host (heal), the same campus port is pointed at the new router, so the URL stays.
--internal deploys a backing service (for example a database) with no campus port: other apps of the
tenant reach it at the internal address that `list` shows.

Two modes:
  1. Thin-client mode (PAAS_URL set, optional PAAS_TOKEN): talks to paas/server.py over HTTP.
  2. Direct mode (VDC_API, VDC_USER, VDC_PASS): talks to the container service directly.
"""
import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "provider"))
from router import (  # noqa: E402
    LOG_FORMAT,
    ROUTER_IMAGE,
    ROUTER_MEM_MB,
    ROUTER_PORT,
    ROUTER_START,
    app_address,
    campus_address,
    ensure_router,
    find_campus_port,
    internal_address,
    is_public,
    nginx_conf,
    release_campus_port,
    reload_router,
    router_name,
    router_spec,
)
from vdc_client import ApiError, Vdc  # noqa: E402  the cloud's API client

APP_NAME = re.compile(r"^[a-z][a-z0-9]{0,23}$")        # no dash: <app>-<suffix> splits at the only dash
CONTAINER_NAME = re.compile(r"^([a-z][a-z0-9]*)-(\d+|router)$")
DEMO_IMAGE = "python:3-alpine"
DEMO_PORT = 8080
# > half of container-host usable memory (1024 - 256 = 768 MB) so replicas spread across hosts
REPLICA_MEM_MB = int(os.environ.get("PAAS_REPLICA_MEM_MB", "400"))


def parse_container_name(name):
    """(app, replica number or "router") for a PaaS container name, else None"""
    m = CONTAINER_NAME.match(name)
    if not m:
        return None
    return m.group(1), ("router" if m.group(2) == "router" else int(m.group(2)))


class AppError(Exception):
    pass


def check_app_name(app):
    if not APP_NAME.match(app):
        raise AppError(f"app name {app!r}: lowercase letters and digits only, starting with a letter, "
                       "at most 24 characters")


def replica_name(app, n):
    return f"{app}-{n}"


def replica_spec(app, n, image, command, port, env=None, mem_mb=None):
    spec = {
        "name": replica_name(app, n),
        "image": image,
        "mem_mb": mem_mb or REPLICA_MEM_MB,
        "ports": [port],
        "expose": "internal",
    }
    if command:
        spec["command"] = command
    if env:
        spec["env"] = env
    return spec


def no_containers():
    return {"router": None, "replicas": {}}


def _group_apps(listing):
    out = {}
    for c in listing:
        parsed = parse_container_name(c["name"])
        if parsed:
            app, which = parsed
            parts = out.setdefault(app, no_containers())
            if which == "router":
                parts["router"] = c
            else:
                parts["replicas"][which] = c
    return out


def apps(vdc, state=False):
    """{app: {'router': container or None, 'replicas': {n: container}}} from the container list"""
    query = "?state=true" if state else ""
    return _group_apps(vdc.containers("GET", query))


def app_containers(vdc, app, state=False):
    return apps(vdc, state=state).get(app, no_containers())


def upstream(container):
    return f"{container['address']}:{container['ports'][0]['host_port']}"


def create_all(vdc, specs):
    jobs = [vdc.containers("POST", body=spec) for spec in specs]
    for job in jobs:
        vdc.wait(job, "containers")


def delete_all(vdc, names):
    jobs = []
    for name in names:
        try:
            jobs.append(vdc.containers("DELETE", "/" + urllib.parse.quote(name, safe="")))
        except ApiError as e:
            if e.status != 404:
                raise
    for job in jobs:
        vdc.wait(job, "containers")


def scale_down_empty_hosts(vdc):
    """Delete ready container hosts that have no containers or stacks."""
    deleted = []
    for h in vdc.containers("GET", "/hosts"):
        if h.get("status") != "ready" or h.get("containers") or h.get("stacks"):
            continue
        name = h["name"]
        try:
            job = vdc.containers("DELETE", "/hosts/" + urllib.parse.quote(name, safe=""))
            vdc.wait(job, "containers")
            deleted.append(name)
        except ApiError as e:
            if e.status not in (404, 409):
                raise
    return deleted


def start_router(vdc, app, numbers, public=None, campus_port=None):
    replicas = app_containers(vdc, app)["replicas"]
    missing = [n for n in numbers if n not in replicas or not replicas[n].get("address")]
    if missing:
        raise AppError(f"replicas {missing} have no address yet")
    address, _ = ensure_router(vdc, app, [upstream(replicas[n]) for n in numbers],
                               public=public, campus_port=campus_port)
    return address


def check_replicas(replicas):
    if replicas < 1:
        raise AppError("replicas must be at least 1: use delete to remove the app")


ENV_KEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def parse_env_pairs(pairs):
    out = {}
    for item in pairs or []:
        if "=" not in item:
            raise AppError(f"invalid env entry {item!r}: expected KEY=VALUE")
        key, val = item.split("=", 1)
        if not ENV_KEY.match(key):
            raise AppError(f"invalid env key {key!r}: letters, digits and underscores only")
        out[key] = val
    return out


def _rolling_replace(vdc, app, target_numbers, image, command, port, env, mem_mb):
    """Replace existing replicas one at a time while keeping the router up."""
    parts = app_containers(vdc, app)
    current = parts["replicas"]
    active = set(current.keys())

    added = [n for n in target_numbers if n not in active]
    if added:
        create_all(vdc, [
            replica_spec(app, n, image, command, port, env=env, mem_mb=mem_mb)
            for n in added
        ])
        active.update(added)
        start_router(vdc, app, sorted(active))

    to_replace = [n for n in target_numbers if n in current]
    for n in to_replace:
        others = sorted(k for k in active if k != n)
        if others:
            start_router(vdc, app, others)
        delete_all(vdc, [replica_name(app, n)])
        create_all(vdc, [replica_spec(app, n, image, command, port, env=env, mem_mb=mem_mb)])
        start_router(vdc, app, sorted(active))

    excess_nums = [n for n in sorted(active) if n not in target_numbers]
    if excess_nums:
        start_router(vdc, app, target_numbers)
        delete_all(vdc, [replica_name(app, n) for n in excess_nums])

    return app_address(vdc, app_containers(vdc, app)["router"])


def deploy(vdc, app, image, replicas, port, command=None, env=None, mem_mb=None, internal=False):
    check_app_name(app)
    check_replicas(replicas)
    parts = app_containers(vdc, app)
    numbers = list(range(1, replicas + 1))
    if parts["replicas"]:
        template = parts["replicas"][min(parts["replicas"])]
        merged_env = dict(template.get("env") or {})
        if env:
            merged_env.update(env)
        use_mem = mem_mb or template.get("mem_mb") or REPLICA_MEM_MB
        return _rolling_replace(
            vdc,
            app,
            numbers,
            image,
            command,
            port,
            merged_env or None,
            use_mem,
        )
    if parts["router"]:
        release_campus_port(vdc, parts["router"])
        delete_all(vdc, [router_name(app)])
    create_all(vdc, [replica_spec(app, n, image, command, port, env=env, mem_mb=mem_mb) for n in numbers])
    return start_router(vdc, app, numbers, public=not internal)


def logs(vdc, app, tail=100, replica=None, router=False):
    """Fetch container logs for an app's replicas or router. Returns {container_name: log_text}."""
    check_app_name(app)
    if tail < 1:
        raise AppError("tail must be at least 1")
    parts = app_containers(vdc, app)
    if not parts["replicas"] and not parts["router"]:
        raise AppError(f"no app {app}")

    if router:
        if not parts["router"]:
            raise AppError(f"app {app} has no router")
        targets = [router_name(app)]
    elif replica is not None:
        if replica not in parts["replicas"]:
            raise AppError(f"app {app} has no replica {replica}")
        targets = [replica_name(app, replica)]
    else:
        targets = [replica_name(app, n) for n in sorted(parts["replicas"])]

    query = urllib.parse.urlencode({"tail": tail})
    out = {}
    for name in targets:
        reply = vdc.containers("GET", f"/{urllib.parse.quote(name, safe='')}/logs?{query}")
        out[name] = reply.get("logs", "")
    return out


def get_env(vdc, app):
    """Return the current environment dictionary for an app."""
    check_app_name(app)
    parts = app_containers(vdc, app)
    if not parts["replicas"]:
        raise AppError(f"no app {app}")
    template = parts["replicas"][min(parts["replicas"])]
    return dict(template.get("env") or {})


def set_env(vdc, app, updates=None, unset=None):
    """Update/unset env vars on an app and roll replicas one by one. Returns (new_env, changed)."""
    check_app_name(app)
    parts = app_containers(vdc, app)
    current = parts["replicas"]
    if not current:
        raise AppError(f"no app {app}")
    template = current[min(current)]
    old_env = dict(template.get("env") or {})
    new_env = dict(old_env)
    for k, v in (updates or {}).items():
        if not ENV_KEY.match(k):
            raise AppError(f"invalid env key {k!r}: letters, digits and underscores only")
        new_env[k] = str(v)
    for k in (unset or []):
        new_env.pop(k, None)
    if new_env == old_env:
        return new_env, False

    numbers = sorted(current.keys())
    _rolling_replace(
        vdc,
        app,
        numbers,
        template["image"],
        template.get("command"),
        template["ports"][0]["port"],
        new_env or None,
        template.get("mem_mb") or REPLICA_MEM_MB,
    )
    return new_env, True


def scale(vdc, app, replicas, scale_down_hosts=False):
    """Scale replicas to 1..N while keeping the router campus port intact; returns False if unchanged."""
    check_app_name(app)
    check_replicas(replicas)
    parts = app_containers(vdc, app)
    current = parts["replicas"]
    if not current:
        raise AppError(f"no app {app}")
    wanted = list(range(1, replicas + 1))
    if sorted(current) == wanted and parts["router"]:
        return False

    template = current[min(current)]
    port = template["ports"][0]["port"]
    env = template.get("env") or None
    mem_mb = template.get("mem_mb") or REPLICA_MEM_MB

    missing = [n for n in wanted if n not in current]
    if missing:
        create_all(vdc, [
            replica_spec(app, n, template["image"], template.get("command"), port, env=env, mem_mb=mem_mb)
            for n in missing
        ])

    start_router(vdc, app, wanted)

    excess = [replica_name(app, n) for n in sorted(current) if n > replicas]
    if excess:
        delete_all(vdc, excess)
        if scale_down_hosts:
            scale_down_empty_hosts(vdc)
    return True


def _is_dead(container, error_hosts):
    return (
        container.get("state") != "running"
        or container.get("status") == "error"
        or container.get("host") in error_hosts
    )


def _create_with_retry(vdc, spec, retries, retry_wait):
    for attempt in range(retries + 1):
        try:
            create_all(vdc, [spec])
            return
        except ApiError as e:
            if e.status in (409, 502) and attempt < retries:
                time.sleep(retry_wait)
                continue
            raise


def heal(vdc, app, retries=3, retry_wait=15):
    """Recover dead replicas and/or router after a host failure."""
    check_app_name(app)
    parts = app_containers(vdc, app, state=True)
    router = parts["router"]
    replicas = parts["replicas"]
    if not router and not replicas:
        raise AppError(f"no app {app}")

    hosts = vdc.containers("GET", "/hosts")
    error_hosts = {h["name"] for h in hosts if h.get("status") == "error"}

    dead_replicas = {n: c for n, c in replicas.items() if _is_dead(c, error_hosts)}
    healthy_replicas = {n: c for n, c in replicas.items() if n not in dead_replicas}
    router_dead = router is None or _is_dead(router, error_hosts)
    public = is_public(router) if router else True
    keep_port = None
    if router_dead and router is not None and public:
        # read it now: deleting the dead router and its host can release the port
        old = find_campus_port(vdc, router)
        keep_port = old and old.get("campus_port")

    if not dead_replicas and not router_dead:
        return {"repaired_replicas": [], "recreated_router": False, "deleted_hosts": []}

    # Immediately remove dead upstreams from a surviving router so traffic avoids dead nodes
    if not router_dead and healthy_replicas:
        reload_router(vdc, app, [upstream(healthy_replicas[n]) for n in sorted(healthy_replicas)])

    dead_names = [replica_name(app, n) for n in sorted(dead_replicas)]
    if router_dead and router is not None:
        dead_names.append(router_name(app))
    if dead_names:
        delete_all(vdc, dead_names)

    dead_hosts = {
        c["host"] for c in list(dead_replicas.values()) + ([router] if router_dead and router else [])
        if c.get("host")
    } | error_hosts

    deleted_hosts = []
    # Re-fetch hosts after deleting dead containers so empty dead hosts can be removed cleanly
    current_hosts = {h["name"]: h for h in vdc.containers("GET", "/hosts")}
    for hname in sorted(dead_hosts):
        h = current_hosts.get(hname)
        if not h or h.get("containers") or h.get("stacks"):
            continue
        try:
            job = vdc.containers("DELETE", "/hosts/" + urllib.parse.quote(hname, safe=""))
            vdc.wait(job, "containers")
            deleted_hosts.append(hname)
        except ApiError as e:
            if e.status not in (404, 409):
                raise

    template = healthy_replicas[min(healthy_replicas)] if healthy_replicas else None
    for n in sorted(dead_replicas):
        src = template or dead_replicas[n]
        spec = replica_spec(
            app,
            n,
            src["image"],
            src.get("command"),
            src["ports"][0]["port"],
            env=src.get("env") or None,
            mem_mb=src.get("mem_mb") or REPLICA_MEM_MB,
        )
        _create_with_retry(vdc, spec, retries=retries, retry_wait=retry_wait)

    all_numbers = sorted(replicas.keys())
    if all_numbers:
        start_router(vdc, app, all_numbers, public=public, campus_port=keep_port)

    return {
        "repaired_replicas": sorted(dead_replicas.keys()),
        "recreated_router": router_dead,
        "deleted_hosts": deleted_hosts,
    }


def remove(vdc, app):
    check_app_name(app)
    parts = app_containers(vdc, app)
    names = [replica_name(app, n) for n in sorted(parts["replicas"])]
    if parts["router"]:
        release_campus_port(vdc, parts["router"])
        names.insert(0, router_name(app))
    delete_all(vdc, names)
    return bool(names)


def demo_command(port):
    # the demo app's source goes in as `python3 -c`, so a stock python image runs it
    with open(os.path.join(HERE, "demo_app.py")) as f:
        return ["python3", "-c", f.read(), str(port)]


class RemotePaas:
    """Thin HTTP client for paas/server.py (used when PAAS_URL is set)."""

    def __init__(self, base_url, token=None, timeout=300):
        self.base_url = base_url.rstrip("/")
        self.token = token or ""
        self.timeout = timeout

    def request(self, method, path, body=None):
        data = None if body is None else json.dumps(body).encode("utf-8")
        headers = {}
        if data is not None:
            headers["Content-Type"] = "application/json"
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        req = urllib.request.Request(self.base_url + path, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                raw = r.read()
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as e:
            with e:
                raw = e.read().decode(errors="replace")
            try:
                detail = json.loads(raw).get("detail", raw)
            except ValueError:
                detail = raw or e.reason
            raise AppError(f"PaaS API {e.code}: {detail}") from None


def _print_logs(entries):
    multiple = len(entries) > 1
    for name, text in entries.items():
        if multiple:
            print(f"==> {name} <==")
        if text:
            print(text, end="" if text.endswith("\n") else "\n")


def _print_env(app, env_dict, note=""):
    if not env_dict:
        print(f"{app}: (no env vars){note}")
        return
    for k in sorted(env_dict):
        print(f"{k}={env_dict[k]}")
    if note:
        print(f"{app}:{note}")


def cmd_deploy(backend, args):
    if args.demo == bool(args.image):
        raise AppError("give an IMAGE or --demo, not both")
    env = parse_env_pairs(args.env) if args.env else None
    if isinstance(backend, RemotePaas):
        payload = {
            "replicas": args.replicas,
            "mem_mb": args.mem_mb,
        }
        if args.demo:
            payload["demo"] = True
            if args.port:
                payload["port"] = args.port
        else:
            payload["image"] = args.image
            payload["port"] = args.port or 80
        if env:
            payload["env"] = env
        if args.internal:
            payload["internal"] = True
        res = backend.request("POST", f"/apps/{urllib.parse.quote(args.app, safe='')}/deploy", payload)
        print(f"{args.app}: {res['replicas']} replicas, campus address {res['address']}")
        return

    if args.demo:
        port = args.port or DEMO_PORT
        image, command = DEMO_IMAGE, demo_command(port)
    else:
        image, command, port = args.image, None, args.port or 80
    address = deploy(backend, args.app, image, args.replicas, port, command, env=env, mem_mb=args.mem_mb,
                     internal=args.internal)
    kind = "internal address" if args.internal else "campus address"
    print(f"{args.app}: {args.replicas} replicas, {kind} {address}")


def cmd_scale(backend, args):
    if isinstance(backend, RemotePaas):
        res = backend.request(
            "POST",
            f"/apps/{urllib.parse.quote(args.app, safe='')}/scale",
            {"replicas": args.replicas, "scale_down_hosts": args.scale_down_hosts},
        )
        changed = res.get("changed", True)
    else:
        changed = scale(backend, args.app, args.replicas, scale_down_hosts=args.scale_down_hosts)
    print(f"{args.app}: {args.replicas} replicas" + ("" if changed else " (unchanged)"))


def cmd_logs(backend, args):
    if args.router and args.replica is not None:
        raise AppError("use --router or --replica, not both")
    if isinstance(backend, RemotePaas):
        params = {"tail": args.tail}
        if args.router:
            params["router"] = "1"
        elif args.replica is not None:
            params["replica"] = str(args.replica)
        q = urllib.parse.urlencode(params)
        res = backend.request("GET", f"/apps/{urllib.parse.quote(args.app, safe='')}/logs?{q}")
        _print_logs(res.get("logs", {}))
        return
    entries = logs(backend, args.app, tail=args.tail, replica=args.replica, router=args.router)
    _print_logs(entries)


def cmd_env(backend, args):
    updates = parse_env_pairs(args.pairs) if args.pairs else {}
    unset = list(args.unset or [])
    if not updates and not unset:
        if isinstance(backend, RemotePaas):
            res = backend.request("GET", f"/apps/{urllib.parse.quote(args.app, safe='')}/env")
            _print_env(args.app, res.get("env", {}))
        else:
            _print_env(args.app, get_env(backend, args.app))
        return

    if isinstance(backend, RemotePaas):
        res = backend.request(
            "POST",
            f"/apps/{urllib.parse.quote(args.app, safe='')}/env",
            {"set": updates, "unset": unset},
        )
        new_env, changed = res.get("env", {}), res.get("changed", False)
    else:
        new_env, changed = set_env(backend, args.app, updates=updates, unset=unset)
    _print_env(args.app, new_env, "" if changed else " (unchanged)")


def cmd_heal(backend, args):
    if isinstance(backend, RemotePaas):
        res = backend.request("POST", f"/apps/{urllib.parse.quote(args.app, safe='')}/heal", {})
    else:
        res = heal(backend, args.app)
    if not res["repaired_replicas"] and not res["recreated_router"]:
        print(f"{args.app}: healthy")
    else:
        print(
            f"{args.app}: repaired replicas={res['repaired_replicas']} "
            f"recreated_router={res['recreated_router']} deleted_hosts={res['deleted_hosts']}"
        )


def cmd_list(backend, args):
    if isinstance(backend, RemotePaas):
        res = backend.request("GET", "/apps")
        for item in res.get("apps", []):
            print(
                f"{item['app']}\treplicas={item['replicas']}\t"
                f"router={item['router']}\taddress={item['address']}\tinternal={item.get('internal') or '-'}"
            )
        return
    ports = backend.api("GET", "/tenant/ports") or []
    for app, parts in sorted(apps(backend).items()):
        router = parts["router"]
        state = router["status"] if router else "none"
        address = campus_address(backend, router, ports) if is_public(router) else "-"
        print(f"{app}\treplicas={len(parts['replicas'])}\trouter={state}\taddress={address}"
              f"\tinternal={internal_address(router) or '-'}")


def cmd_delete(backend, args):
    if isinstance(backend, RemotePaas):
        res = backend.request("DELETE", f"/apps/{urllib.parse.quote(args.app, safe='')}")
        deleted = res.get("deleted", False)
    else:
        deleted = remove(backend, args.app)
    print(f"{args.app}: " + ("deleted" if deleted else "not found"))


def parser():
    p = argparse.ArgumentParser(prog="paas", description=__doc__.split("\n")[0])
    p.add_argument("--paas-url", default=os.environ.get("PAAS_URL"),
                   help="PaaS API URL (env PAAS_URL); if unset, talks to VDC_API directly")
    p.add_argument("--paas-token", default=os.environ.get("PAAS_TOKEN"),
                   help="PaaS API bearer token (env PAAS_TOKEN)")
    sub = p.add_subparsers(dest="cmd", required=True)

    d = sub.add_parser("deploy", help="deploy or rolling-update an app")
    d.add_argument("app")
    d.add_argument("image", nargs="?", help="image of the replicas")
    d.add_argument("--demo", action="store_true", help=f"run the demo app ({DEMO_IMAGE}) instead of an image")
    d.add_argument("--replicas", type=int, default=1)
    d.add_argument("--port", type=int, help=f"port the replicas listen on (default 80; {DEMO_PORT} with --demo)")
    d.add_argument("--mem-mb", type=int, default=REPLICA_MEM_MB,
                   help=f"memory per replica in MB (default {REPLICA_MEM_MB})")
    d.add_argument("--env", action="append", metavar="KEY=VALUE",
                   help="environment variable (may be repeated)")
    d.add_argument("--internal", action="store_true",
                   help="no campus port: a backing service reached only from the tenant's subnet")
    d.set_defaults(func=cmd_deploy)

    s = sub.add_parser("scale", help="change the number of replicas")
    s.add_argument("app")
    s.add_argument("replicas", type=int)
    s.add_argument("--scale-down-hosts", action="store_true",
                   help="delete empty container hosts after scaling down")
    s.set_defaults(func=cmd_scale)

    lg = sub.add_parser("logs", help="show container logs for an app")
    lg.add_argument("app")
    lg.add_argument("--tail", type=int, default=100, help="lines per container (default 100)")
    lg.add_argument("--replica", type=int, help="only show logs for replica N")
    lg.add_argument("--router", action="store_true", help="only show logs for the NGINX router")
    lg.set_defaults(func=cmd_logs)

    ev = sub.add_parser("env", help="view or update environment variables (rolling update)")
    ev.add_argument("app")
    ev.add_argument("pairs", nargs="*", metavar="KEY=VALUE", help="KEY=VALUE pairs to set")
    ev.add_argument("--unset", action="append", metavar="KEY", help="remove an environment variable")
    ev.set_defaults(func=cmd_env)

    h = sub.add_parser("heal", help="replace lost replicas or router after a host failure")
    h.add_argument("app")
    h.set_defaults(func=cmd_heal)

    sub.add_parser("list", help="list deployed apps").set_defaults(func=cmd_list)
    r = sub.add_parser("delete", help="delete an app; fine if it is gone")
    r.add_argument("app")
    r.set_defaults(func=cmd_delete)
    return p


def main(argv=None, vdc=None):
    args = parser().parse_args(argv)
    try:
        if vdc is not None:
            backend = vdc
        elif args.paas_url:
            backend = RemotePaas(args.paas_url, token=args.paas_token)
        else:
            try:
                backend = Vdc.from_env()
            except KeyError as e:
                raise AppError(f"set {e.args[0]} (or PAAS_URL) in the environment")
        args.func(backend, args)
    except (AppError, ApiError, OSError) as e:
        print(f"paas: {e}", file=sys.stderr)
        return 1
    except (KeyError, ValueError) as e:
        print(f"paas: unexpected reply from the container service ({e!r})", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
