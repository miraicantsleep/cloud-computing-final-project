"""Minimal PaaS on the vdc container service.

An app is N replica containers <app>-1 .. <app>-N plus one nginx container <app>-router, the
app's public entry. The router logs one line per request to stdout:

    paas <msec> <status> <customer>

where customer is the upstream's X-Customer response header, or "-" when it sends none.
The meter (provider/meter/app_usage.py) counts these lines; keep the names and the line as they are.

    python3 paas.py deploy APP IMAGE [--replicas N] [--port P] [--mem-mb MB]
    python3 paas.py deploy APP --demo [--replicas N] [--port P] [--mem-mb MB]
    python3 paas.py scale APP N [--scale-down-hosts]
    python3 paas.py heal APP
    python3 paas.py list
    python3 paas.py delete APP

scale updates the running router in place via NGINX reload so its campus port and logs stay intact.

Environment: VDC_API, VDC_USER, VDC_PASS (see provider/vdc_client.py).
"""
import argparse
import os
import re
import sys
import time
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "provider"))
from router import (  # noqa: E402
    LOG_FORMAT,
    ROUTER_IMAGE,
    ROUTER_MEM_MB,
    ROUTER_PORT,
    ROUTER_START,
    campus_address,
    ensure_router,
    nginx_conf,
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


def start_router(vdc, app, numbers):
    replicas = app_containers(vdc, app)["replicas"]
    missing = [n for n in numbers if n not in replicas or not replicas[n].get("address")]
    if missing:
        raise AppError(f"replicas {missing} have no address yet")
    address, _ = ensure_router(vdc, app, [upstream(replicas[n]) for n in numbers])
    return address


def check_replicas(replicas):
    if replicas < 1:
        raise AppError("replicas must be at least 1: use delete to remove the app")


def deploy(vdc, app, image, replicas, port, command=None, env=None, mem_mb=None):
    check_app_name(app)
    check_replicas(replicas)
    parts = app_containers(vdc, app)
    if parts["router"] or parts["replicas"]:
        raise AppError(f"app {app} exists: use scale, or delete it first")
    numbers = list(range(1, replicas + 1))
    create_all(vdc, [replica_spec(app, n, image, command, port, env=env, mem_mb=mem_mb) for n in numbers])
    return start_router(vdc, app, numbers)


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
        start_router(vdc, app, all_numbers)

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
        names.insert(0, router_name(app))
    delete_all(vdc, names)
    return bool(names)


def demo_command(port):
    # the demo app's source goes in as `python3 -c`, so a stock python image runs it
    with open(os.path.join(HERE, "demo_app.py")) as f:
        return ["python3", "-c", f.read(), str(port)]


def cmd_deploy(vdc, args):
    if args.demo == bool(args.image):
        raise AppError("give an IMAGE or --demo, not both")
    if args.demo:
        port = args.port or DEMO_PORT
        image, command = DEMO_IMAGE, demo_command(port)
    else:
        image, command, port = args.image, None, args.port or 80
    address = deploy(vdc, args.app, image, args.replicas, port, command, mem_mb=args.mem_mb)
    print(f"{args.app}: {args.replicas} replicas, campus address {address}")


def cmd_scale(vdc, args):
    changed = scale(vdc, args.app, args.replicas, scale_down_hosts=args.scale_down_hosts)
    print(f"{args.app}: {args.replicas} replicas" + ("" if changed else " (unchanged)"))


def cmd_heal(vdc, args):
    res = heal(vdc, args.app)
    if not res["repaired_replicas"] and not res["recreated_router"]:
        print(f"{args.app}: healthy")
    else:
        print(
            f"{args.app}: repaired replicas={res['repaired_replicas']} "
            f"recreated_router={res['recreated_router']} deleted_hosts={res['deleted_hosts']}"
        )


def cmd_list(vdc, args):
    for app, parts in sorted(apps(vdc).items()):
        router = parts["router"]
        state = router["status"] if router else "none"
        print(f"{app}\treplicas={len(parts['replicas'])}\trouter={state}\taddress={campus_address(router)}")


def cmd_delete(vdc, args):
    print(f"{args.app}: " + ("deleted" if remove(vdc, args.app) else "not found"))


def parser():
    p = argparse.ArgumentParser(prog="paas", description=__doc__.split("\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("deploy", help="run an app: replicas and a router")
    d.add_argument("app")
    d.add_argument("image", nargs="?", help="image of the replicas")
    d.add_argument("--demo", action="store_true", help=f"run the demo app ({DEMO_IMAGE}) instead of an image")
    d.add_argument("--replicas", type=int, default=1)
    d.add_argument("--port", type=int, help=f"port the replicas listen on (default 80; {DEMO_PORT} with --demo)")
    d.add_argument("--mem-mb", type=int, default=REPLICA_MEM_MB,
                   help=f"memory per replica in MB (default {REPLICA_MEM_MB})")
    d.set_defaults(func=cmd_deploy)

    s = sub.add_parser("scale", help="change the number of replicas")
    s.add_argument("app")
    s.add_argument("replicas", type=int)
    s.add_argument("--scale-down-hosts", action="store_true",
                   help="delete empty container hosts after scaling down")
    s.set_defaults(func=cmd_scale)

    h = sub.add_parser("heal", help="replace lost replicas or router after a host failure")
    h.add_argument("app")
    h.set_defaults(func=cmd_heal)

    sub.add_parser("list", help="the apps").set_defaults(func=cmd_list)
    r = sub.add_parser("delete", help="delete an app; fine if it is gone")
    r.add_argument("app")
    r.set_defaults(func=cmd_delete)
    return p


def main(argv=None, vdc=None):
    args = parser().parse_args(argv)
    try:
        if vdc is None:
            try:
                vdc = Vdc.from_env()
            except KeyError as e:
                raise AppError(f"set {e.args[0]} in the environment")
        args.func(vdc, args)
    except (AppError, ApiError, OSError) as e:
        print(f"paas: {e}", file=sys.stderr)
        return 1
    except (KeyError, ValueError) as e:
        print(f"paas: unexpected reply from the container service ({e!r})", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
