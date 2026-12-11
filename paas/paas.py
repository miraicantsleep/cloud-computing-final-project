"""Minimal PaaS on the vdc container service.

An app is N replica containers <app>-1 .. <app>-N plus one nginx container <app>-router, the
app's public entry. The router logs one line per request to stdout:

    paas <msec> <status> <customer>

where customer is the upstream's X-Customer response header, or "-" when it sends none.
The meter (provider/meter/app_usage.py) counts these lines; keep the names and the line as they are.

    python3 paas.py deploy APP IMAGE [--replicas N] [--port P]
    python3 paas.py deploy APP --demo [--replicas N] [--port P]
    python3 paas.py scale APP N
    python3 paas.py list
    python3 paas.py delete APP

scale starts a new router for the new replica set: its campus port and its log start over.

Environment: VDC_API, VDC_USER, VDC_PASS (see provider/vdc_client.py).
"""
import argparse
import os
import re
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "provider"))
from vdc_client import ApiError, Vdc  # noqa: E402  the cloud's API client

APP_NAME = re.compile(r"^[a-z][a-z0-9]{0,23}$")        # no dash: <app>-<suffix> splits at the only dash
CONTAINER_NAME = re.compile(r"^([a-z][a-z0-9]*)-(\d+|router)$")
ROUTER_IMAGE = "nginx:alpine"
ROUTER_PORT = 80
ROUTER_MEM_MB = 64
DEMO_IMAGE = "python:3-alpine"
DEMO_PORT = 8080

LOG_FORMAT = "paas $msec $status $paas_customer"
ROUTER_START = ('printf "%s\\n" "$1" > /etc/nginx/nginx.conf && exec nginx -g "daemon off;"')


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


def router_name(app):
    return f"{app}-router"


def nginx_conf(upstreams):
    servers = "".join(f"    server {u};\n" for u in upstreams)
    return (
        "worker_processes 1;\n"
        "error_log /dev/stderr warn;\n"
        "events { worker_connections 1024; }\n"
        "http {\n"
        # last value only: after a retry nginx joins upstream headers with ", "
        "  map $upstream_http_x_customer $paas_customer {\n"
        '    default "-";\n'
        '    "~([^, ]+)$" $1;\n'
        "  }\n"
        f"  log_format paas '{LOG_FORMAT}';\n"
        "  access_log /dev/stdout paas;\n"
        "  upstream app {\n"
        f"{servers}"
        "  }\n"
        "  server {\n"
        f"    listen {ROUTER_PORT};\n"
        "    location / {\n"
        "      proxy_pass http://app;\n"
        "      proxy_set_header Host $host;\n"
        "    }\n"
        "  }\n"
        "}\n")


def router_spec(app, upstreams):
    return {"name": router_name(app), "image": ROUTER_IMAGE, "mem_mb": ROUTER_MEM_MB,
            "command": ["sh", "-c", ROUTER_START, "sh", nginx_conf(upstreams)],
            "ports": [ROUTER_PORT], "expose": "ports"}


def replica_spec(app, n, image, command, port):
    spec = {"name": replica_name(app, n), "image": image, "ports": [port], "expose": "internal"}
    if command:
        spec["command"] = command
    return spec


def no_containers():
    return {"router": None, "replicas": {}}


def apps(vdc):
    """{app: {'router': container or None, 'replicas': {n: container}}} from the container list"""
    out = {}
    for c in vdc.containers("GET"):
        parsed = parse_container_name(c["name"])
        if parsed:
            app, which = parsed
            parts = out.setdefault(app, no_containers())
            if which == "router":
                parts["router"] = c
            else:
                parts["replicas"][which] = c
    return out


def app_containers(vdc, app):
    return apps(vdc).get(app, no_containers())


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
            jobs.append(vdc.containers("DELETE", "/" + name))
        except ApiError as e:
            if e.status != 404:
                raise
    for job in jobs:
        vdc.wait(job, "containers")


def start_router(vdc, app, numbers):
    replicas = app_containers(vdc, app)["replicas"]
    missing = [n for n in numbers if n not in replicas or not replicas[n].get("address")]
    if missing:
        raise AppError(f"replicas {missing} have no address yet")
    create_all(vdc, [router_spec(app, [upstream(replicas[n]) for n in numbers])])


def campus_address(router):
    return (router["ports"][0].get("connect") if router and router["ports"] else None) or "-"


def check_replicas(replicas):
    if replicas < 1:
        raise AppError("replicas must be at least 1: use delete to remove the app")


def deploy(vdc, app, image, replicas, port, command=None):
    check_app_name(app)
    check_replicas(replicas)
    parts = app_containers(vdc, app)
    if parts["router"] or parts["replicas"]:
        raise AppError(f"app {app} exists: use scale, or delete it first")
    numbers = list(range(1, replicas + 1))
    create_all(vdc, [replica_spec(app, n, image, command, port) for n in numbers])
    start_router(vdc, app, numbers)
    return campus_address(app_containers(vdc, app)["router"])


def scale(vdc, app, replicas):
    """replicas 1..N, then a new router for them; returns False when nothing changed"""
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
    create_all(vdc, [replica_spec(app, n, template["image"], template.get("command"), template["ports"][0]["port"])
                     for n in wanted if n not in current])
    delete_all(vdc, [router_name(app)])
    start_router(vdc, app, wanted)
    delete_all(vdc, [replica_name(app, n) for n in sorted(current) if n > replicas])
    return True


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
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "demo_app.py")) as f:
        return ["python3", "-c", f.read(), str(port)]


def cmd_deploy(vdc, args):
    if args.demo == bool(args.image):
        raise AppError("give an IMAGE or --demo, not both")
    if args.demo:
        port = args.port or DEMO_PORT
        image, command = DEMO_IMAGE, demo_command(port)
    else:
        image, command, port = args.image, None, args.port or 80
    address = deploy(vdc, args.app, image, args.replicas, port, command)
    print(f"{args.app}: {args.replicas} replicas, campus address {address}")


def cmd_scale(vdc, args):
    changed = scale(vdc, args.app, args.replicas)
    print(f"{args.app}: {args.replicas} replicas" + ("" if changed else " (unchanged)"))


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
    d.set_defaults(func=cmd_deploy)
    s = sub.add_parser("scale", help="change the number of replicas")
    s.add_argument("app")
    s.add_argument("replicas", type=int)
    s.set_defaults(func=cmd_scale)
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
