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
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "provider"))
from router import (  # noqa: E402
    app_address,
    campus_address,
    ensure_router,
    find_campus_port,
    internal_address,
    is_public,
    release_campus_port,
    reload_router,
    router_name,
)
from vdc_client import ApiError, Vdc  # noqa: E402  the cloud's API client

APP_NAME = re.compile(r"^[a-z][a-z0-9]{0,23}$")        # no dash: <app>-<suffix> splits at the only dash
CONTAINER_NAME = re.compile(r"^([a-z][a-z0-9]*)-(\d+|router)$")
DEMO_IMAGE = "python:3-alpine"
DEMO_PORT = 8080
# > half of container-host usable memory (1024 - 256 = 768 MB) so replicas spread across hosts
REPLICA_MEM_MB = int(os.environ.get("PAAS_REPLICA_MEM_MB", "400"))
PENDING = ("creating", "deleting")       # the service answers 409 "wait for its job" on these
SETTLE_SECONDS = int(os.environ.get("PAAS_SETTLE_SECONDS", "240"))
# where the CLI (direct mode) and server.py keep each app's spec; None = in memory only (tests, library use)
SPEC_FILE = None


# ------------------------------------------------------------------- app specs (desired state)
class SpecStore:
    """What every app should look like: image, command, port, env, memory, replica count, internal or
    public, and its campus port. deploy, scale, env and delete write it; heal reads it. The container
    list alone is not enough: after a laptop pull a half-finished heal can leave an app with no
    container records at all (drill 5: "no app saas"), or a router whose campus port went with its host.

    One JSON file, rewritten atomically; with no path it lives in memory (one per client object)."""

    def __init__(self, path=None):
        self.path = path
        self._mem = {}

    def all(self):
        if not self.path:
            return {k: dict(v) for k, v in self._mem.items()}
        try:
            with open(self.path) as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def get(self, app):
        return self.all().get(app)

    def _write(self, data):
        if not self.path:
            self._mem = data
            return
        os.makedirs(os.path.dirname(os.path.abspath(self.path)), mode=0o700, exist_ok=True)
        tmp = self.path + ".tmp"
        # app env holds secrets (SAAS_SECRET): owner only, like /etc/vdc-paas.env
        with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
            json.dump(data, f, indent=1, sort_keys=True)
        os.replace(tmp, self.path)

    _lock = threading.Lock()                 # server.py handles requests in threads

    def put(self, app, spec):
        with self._lock:
            data = self.all()
            data[app] = spec
            self._write(data)

    def drop(self, app):
        with self._lock:
            data = self.all()
            if data.pop(app, None) is not None:
                self._write(data)


def specs(vdc):
    """the spec store for this client: the SPEC_FILE when set, else one in memory on the client object"""
    if SPEC_FILE:
        return SpecStore(SPEC_FILE)
    store = getattr(vdc, "_paas_specs", None)
    if store is None:
        store = SpecStore()
        try:
            vdc._paas_specs = store
        except AttributeError:
            pass
    return store


def remember(vdc, app, parts=None, replicas=None, ports=None):
    """Write APP's spec from its live containers. The replica count is kept unless given (a half-healed
    app must not shrink its spec); the campus port is kept when the router (or its port) is gone."""
    parts = parts if parts is not None else app_containers(vdc, app)
    reps = parts["replicas"]
    if not reps:
        return None
    store = specs(vdc)
    old = store.get(app) or {}
    alive = [c for c in reps.values() if c.get("status") not in ("error",) + PENDING]
    t = alive[0] if alive else reps[min(reps)]
    env = dict(t.get("env") or {})
    internal = env.get("PAAS_INTERNAL") == "1"
    router = parts["router"]
    campus_port = old.get("campus_port")
    if router and not internal and is_public(router):
        p = find_campus_port(vdc, router, ports)
        if p:
            campus_port = p.get("campus_port")
    spec = {
        "image": t.get("image"),
        "command": t.get("command") or None,
        "port": ((t.get("ports") or [{}])[0]).get("port"),
        "env": env,
        "mem_mb": t.get("mem_mb") or REPLICA_MEM_MB,
        "replicas": int(replicas or old.get("replicas") or max(reps)),
        "internal": internal,
        "public": (is_public(router) if router else old.get("public", True)) and not internal,
        "campus_port": campus_port,
    }
    if spec["port"] is None:
        spec["port"] = old.get("port")
    store.put(app, spec)
    return spec


def settle(vdc, timeout=None, interval=5):
    """The container list once no PaaS container is still being created or deleted (or after timeout).
    Acting earlier fails with 409 "<name> is creating: wait for its job" (drill 5, heals #1 and #4-#7)."""
    timeout = SETTLE_SECONDS if timeout is None else timeout
    deadline = time.time() + timeout
    while True:
        listing = vdc.containers("GET", "?state=true")
        pending = [c["name"] for c in listing if parse_container_name(c["name"]) and c.get("status") in PENDING]
        if not pending or time.time() >= deadline:
            return listing
        print(f"heal: waiting for {', '.join(sorted(pending))} (job still running)", file=sys.stderr)
        time.sleep(interval)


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
        if parsed and c.get("status") == "error" and not c.get("host"):
            continue    # a failed create (no host, no address): not part of the app; heal deletes it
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
    """<host address>:<host port> of a replica, None while it is still being created"""
    ports = container.get("ports") or [{}]
    if not container.get("address") or not ports[0].get("host_port"):
        return None
    return f"{container['address']}:{ports[0]['host_port']}"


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
    """Delete empty container hosts: ready ones, and ones left in error by a failed create (they count
    against the service's --max-hosts limit although no VM runs)."""
    deleted = []
    for h in vdc.containers("GET", "/hosts"):
        if h.get("status") not in ("ready", "error") or h.get("containers") or h.get("stacks"):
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
    parts = app_containers(vdc, app)
    replicas = parts["replicas"]
    missing = [n for n in numbers if n not in replicas or not upstream(replicas[n])]
    if missing:
        raise AppError(f"replicas {missing} have no address yet")
    if is_routerless(parts):
        return app_internal_address(parts)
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

    return display_address(vdc, app_containers(vdc, app))


def display_address(vdc, parts):
    """campus address of a public app, internal address of an internal one"""
    if is_routerless(parts):
        return app_internal_address(parts) or "-"
    return app_address(vdc, parts["router"])


def _build_link_env(vdc, links, env_key, require=True, grouped=None):
    if not links:
        return {}
    grouped = grouped if grouped is not None else apps(vdc)
    env = {env_key: ",".join(f"{v}={a}" for v, a in sorted(links.items()))}
    for var, target in links.items():
        addr = app_internal_address(grouped.get(target, no_containers()))
        if not addr:
            if require:
                raise AppError(f"link {var}={target}: no app {target} (deploy it first)")
            continue
        env[var] = f"http://{addr}"
    return env


def link_env(vdc, links):
    """{VAR: app} -> env with PAAS_LINKS and each VAR set to http://<the app's internal address>."""
    return _build_link_env(vdc, links, "PAAS_LINKS", require=True)


def start_link_env(vdc, links, grouped=None):
    """{VAR: app} -> env with PAAS_START_LINKS resolved only at container create (deploy, heal)."""
    return _build_link_env(vdc, links, "PAAS_START_LINKS", require=False, grouped=grouped)


def fresh_start_links(vdc, env, grouped=None):
    """env of a container about to be (re)created, with its start links pointing at the current addresses"""
    links = parse_links((env or {}).get("PAAS_START_LINKS"))
    if not links:
        return env
    return dict(env, **start_link_env(vdc, links, grouped))


def deploy(vdc, app, image, replicas, port, command=None, env=None, mem_mb=None, internal=False, links=None,
           start_links=None):
    check_app_name(app)
    check_replicas(replicas)
    if links:
        env = dict(env or {}, **link_env(vdc, links))
    if start_links:
        env = dict(env or {}, **start_link_env(vdc, start_links))
    parts = app_containers(vdc, app)
    numbers = list(range(1, replicas + 1))
    if internal and not parts["replicas"] and not parts["router"]:
        if replicas != 1:
            raise AppError("an --internal app has no router: deploy it with 1 replica")
        env = dict(env or {}, PAAS_INTERNAL="1")
    if parts["replicas"]:
        template = parts["replicas"][min(parts["replicas"])]
        merged_env = dict(template.get("env") or {})
        if env:
            merged_env.update(env)
        use_mem = mem_mb or template.get("mem_mb") or REPLICA_MEM_MB
        address = _rolling_replace(
            vdc,
            app,
            numbers,
            image,
            command,
            port,
            merged_env or None,
            use_mem,
        )
        remember(vdc, app, replicas=replicas)
        return address
    if parts["router"]:
        release_campus_port(vdc, parts["router"])
        delete_all(vdc, [router_name(app)])
    create_all(vdc, [replica_spec(app, n, image, command, port, env=env, mem_mb=mem_mb) for n in numbers])
    # an app whose containers were all lost gets its old campus port back (the URL stays)
    old_port = None if internal else (specs(vdc).get(app) or {}).get("campus_port")
    address = start_router(vdc, app, numbers, public=not internal, campus_port=old_port)
    remember(vdc, app, replicas=replicas)
    return address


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
    remember(vdc, app)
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
    remember(vdc, app, replicas=replicas)
    return True


def _is_dead(container, lost_hosts):
    return (
        container.get("state") != "running"
        or container.get("status") == "error"
        or container.get("host") in lost_hosts
    )


def _create_with_retry(vdc, spec, retries, retry_wait):
    for attempt in range(retries + 1):
        try:
            create_all(vdc, [spec])
            return
        except ApiError as e:
            if e.status in (409, 502) and attempt < retries:
                # a failed job leaves the record (status error): the next try would get "409 exists"
                # (drill 6: a host lost its address mid-create, the retries then all hit "exists")
                try:
                    c = vdc.containers("GET", "/" + urllib.parse.quote(spec["name"], safe=""))
                    if c.get("status") == "error":
                        delete_all(vdc, [spec["name"]])
                except ApiError:
                    pass
                time.sleep(retry_wait)
                continue
            raise


def lost_hosts(listing, hosts):
    """Container hosts that are gone: in error, or whose containers the service cannot see (state unknown)."""
    lost = {h["name"] for h in hosts if h.get("status") == "error"}
    lost |= {c["host"] for c in listing if c.get("host") and c.get("state") == "unknown"}
    return lost


_HEAL_LOCK = threading.Lock()


def heal_all(vdc, retries=3, retry_wait=15, settle_s=None):
    """One heal at a time (server.py runs requests in threads): a second one waits, then finds the work
    done. Two heals at once delete and recreate each other's containers (drill 5)."""
    with _HEAL_LOCK:
        return _heal_all(vdc, retries, retry_wait, settle_s)


def _reload_surviving_routers(vdc, grouped, lost):
    for app, parts in grouped.items():
        router = parts["router"]
        healthy = [
            parts["replicas"][n]
            for n in sorted(parts["replicas"])
            if not _is_dead(parts["replicas"][n], lost)
        ]
        if len(healthy) < len(parts["replicas"]) and router and not _is_dead(router, lost) and healthy:
            reload_router(vdc, app, [u for u in (upstream(c) for c in healthy) if u])


def _delete_lost_hosts(vdc, lost):
    deleted = []
    for h in vdc.containers("GET", "/hosts"):
        if h["name"] not in lost or h.get("containers") or h.get("stacks"):
            continue
        try:
            job = vdc.containers("DELETE", "/hosts/" + urllib.parse.quote(h["name"], safe=""))
            vdc.wait(job, "containers")
            deleted.append(h["name"])
        except ApiError as e:
            if e.status not in (404, 409):
                raise
    return deleted


def _restore_missing_apps(vdc, pending, retries, retry_wait):
    report = {}
    current = apps(vdc)
    for app, spec in sorted(specs(vdc).all().items()):
        parts = current.get(app, no_containers())
        wanted = list(range(1, int(spec.get("replicas") or 1) + 1))
        missing = [
            n for n in wanted
            if n not in parts["replicas"] and replica_name(app, n) not in pending
        ]
        internal = bool(spec.get("internal"))
        router_missing = not internal and parts["router"] is None and router_name(app) not in pending
        if not missing and not router_missing:
            continue
        live = [parts["replicas"][n] for n in sorted(parts["replicas"])]
        src = live[0] if live else spec  # Live replica carries the newest env from rolling updates.
        placed, unplaced = [], []
        for n in missing:
            port = (src.get("ports") or [{}])[0].get("port") if live else spec.get("port")
            rs = replica_spec(
                app, n, src.get("image"), src.get("command") or None, port,
                env=fresh_start_links(vdc, dict(src.get("env") or {}) or None),
                mem_mb=src.get("mem_mb") or REPLICA_MEM_MB,
            )
            try:
                _create_with_retry(vdc, rs, retries=retries, retry_wait=retry_wait)
                placed.append(n)
            except ApiError as e:
                # No spoke room left: run degraded on surviving replicas instead of failing the app.
                unplaced.append(n)
                try:
                    delete_all(vdc, [replica_name(app, n)])
                except ApiError:
                    pass
                print(f"heal: {app}: replica {n} not placed ({e}); running degraded", file=sys.stderr)
        alive = sorted(set(parts["replicas"]) | set(placed))
        if alive and not internal:
            start_router(vdc, app, alive, public=spec.get("public", True), campus_port=spec.get("campus_port"))
        report[app] = {"repaired_replicas": placed, "recreated_router": router_missing}
        if unplaced:
            report[app]["unplaced"] = unplaced
    return report


def _heal_all(vdc, retries=3, retry_wait=15, settle_s=None):
    """Bring every app back to its spec after container hosts are lost (e.g. a laptop pull)."""
    listing = settle(vdc, settle_s)
    lost = lost_hosts(listing, vdc.containers("GET", "/hosts"))
    grouped = _group_apps(listing)
    pending = {c["name"] for c in listing if c.get("status") in PENDING}
    ports = vdc.api("GET", "/tenant/ports") or []
    for app, parts in grouped.items():
        remember(vdc, app, parts, ports=ports)

    _reload_surviving_routers(vdc, grouped, lost)

    doomed = [
        c["name"]
        for c in listing
        if parse_container_name(c["name"])
        and c["name"] not in pending
        and (
            (_is_dead(c, lost) and (c.get("host") in lost or c.get("status") == "error" or c.get("state") != "running"))
            # Failed creates leave error records with no host, blocking the name with 409.
            or (c.get("status") == "error" and not c.get("host"))
        )
    ]
    delete_all(vdc, sorted(set(doomed)))

    deleted_hosts = _delete_lost_hosts(vdc, lost)
    report = _restore_missing_apps(vdc, pending, retries, retry_wait)
    for app, changed in resolve_links(vdc).items():
        report.setdefault(app, {"repaired_replicas": [], "recreated_router": False})["relinked"] = changed
    for app in report:
        remember(vdc, app)
    report["_deleted_hosts"] = deleted_hosts
    return report


def heal(vdc, app, retries=3, retry_wait=15, settle_s=None):
    """Heal after a host failure. Lost hosts affect every app on them, so all apps are healed;
    the result is the one for APP (plus the hosts deleted). APP may have no containers left at all:
    its spec is enough."""
    check_app_name(app)
    parts = app_containers(vdc, app)
    if not parts["replicas"] and not parts["router"] and specs(vdc).get(app) is None:
        raise AppError(f"no app {app}")
    report = heal_all(vdc, retries=retries, retry_wait=retry_wait, settle_s=settle_s)
    mine = report.get(app, {"repaired_replicas": [], "recreated_router": False})
    others = sorted(a for a in report if a not in (app, "_deleted_hosts"))
    return dict(mine, deleted_hosts=report["_deleted_hosts"], also_healed=others)


# ------------------------------------------------------------------- internal apps and links
def is_routerless(parts):
    """An internal app deployed with --internal has no router: it is reached at its replica."""
    reps = parts["replicas"]
    return bool(reps) and (reps[min(reps)].get("env") or {}).get("PAAS_INTERNAL") == "1"


def app_internal_address(parts):
    """<host address>:<host port> where other apps of the tenant reach this app."""
    if is_routerless(parts):
        return upstream(parts["replicas"][min(parts["replicas"])])
    return internal_address(parts["router"]) if parts["router"] else None


def parse_links(text):
    """'VAR=app,VAR2=app2' -> {VAR: app}"""
    out = {}
    for item in (text or "").split(","):
        if "=" in item:
            var, target = item.split("=", 1)
            out[var.strip()] = target.strip()
    return out


def resolve_links(vdc):
    """Point every linked env var at the current internal address of its target app.
    Returns {app: [vars changed]} for the apps that were updated (rolling update)."""
    grouped = apps(vdc)
    changed = {}
    for app, parts in sorted(grouped.items()):
        if not parts["replicas"]:
            continue
        env = parts["replicas"][min(parts["replicas"])].get("env") or {}
        updates = {}
        for var, target in parse_links(env.get("PAAS_LINKS")).items():
            addr = app_internal_address(grouped.get(target, no_containers()))
            if addr and env.get(var) != f"http://{addr}":
                updates[var] = f"http://{addr}"
        if updates:
            set_env(vdc, app, updates=updates)
            changed[app] = sorted(updates)
    return changed


def remove(vdc, app):
    check_app_name(app)
    parts = app_containers(vdc, app)
    names = [replica_name(app, n) for n in sorted(parts["replicas"])]
    if parts["router"]:
        release_campus_port(vdc, parts["router"])
        names.insert(0, router_name(app))
    delete_all(vdc, names)
    had_spec = specs(vdc).get(app) is not None
    specs(vdc).drop(app)                     # deleted on purpose: heal must not bring it back
    return bool(names) or had_spec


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


def _app_path(app, suffix=""):
    return f"/apps/{urllib.parse.quote(app, safe='')}{suffix}"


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
        if args.link:
            payload["links"] = parse_links(",".join(args.link))
        if args.start_link:
            payload["start_links"] = parse_links(",".join(args.start_link))
        res = backend.request("POST", _app_path(args.app, "/deploy"), payload)
        print(f"{args.app}: {res['replicas']} replicas, campus address {res['address']}")
        return

    if args.demo:
        port = args.port or DEMO_PORT
        image, command = DEMO_IMAGE, demo_command(port)
    else:
        image, command, port = args.image, None, args.port or 80
    address = deploy(backend, args.app, image, args.replicas, port, command, env=env, mem_mb=args.mem_mb,
                     internal=args.internal, links=parse_links(",".join(args.link or [])),
                     start_links=parse_links(",".join(args.start_link or [])))
    kind = "internal address" if args.internal else "campus address"
    print(f"{args.app}: {args.replicas} replicas, {kind} {address}")


def cmd_scale(backend, args):
    if isinstance(backend, RemotePaas):
        res = backend.request(
            "POST",
            _app_path(args.app, "/scale"),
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
        res = backend.request("GET", f"{_app_path(args.app, '/logs')}?{q}")
        _print_logs(res.get("logs", {}))
        return
    entries = logs(backend, args.app, tail=args.tail, replica=args.replica, router=args.router)
    _print_logs(entries)


def cmd_env(backend, args):
    updates = parse_env_pairs(args.pairs) if args.pairs else {}
    unset = list(args.unset or [])
    if not updates and not unset:
        if isinstance(backend, RemotePaas):
            res = backend.request("GET", _app_path(args.app, "/env"))
            _print_env(args.app, res.get("env", {}))
        else:
            _print_env(args.app, get_env(backend, args.app))
        return

    if isinstance(backend, RemotePaas):
        res = backend.request(
            "POST",
            _app_path(args.app, "/env"),
            {"set": updates, "unset": unset},
        )
        new_env, changed = res.get("env", {}), res.get("changed", False)
    else:
        new_env, changed = set_env(backend, args.app, updates=updates, unset=unset)
    _print_env(args.app, new_env, "" if changed else " (unchanged)")


def cmd_heal(backend, args):
    if isinstance(backend, RemotePaas):
        backend.timeout = max(backend.timeout, SETTLE_SECONDS + 900)   # waits for running jobs, then rebuilds
        res = backend.request("POST", _app_path(args.app, "/heal"), {})
    else:
        res = heal(backend, args.app)
    if not res["repaired_replicas"] and not res["recreated_router"] and not res.get("relinked"):
        print(f"{args.app}: healthy")
    else:
        print(
            f"{args.app}: repaired replicas={res['repaired_replicas']} "
            f"recreated_router={res['recreated_router']} deleted_hosts={res['deleted_hosts']}"
            + (f" relinked={res['relinked']}" if res.get("relinked") else "")
        )
    if res.get("also_healed"):
        print(f"also healed (they shared the lost hosts): {', '.join(res['also_healed'])}")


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
        public = router is not None and is_public(router) and not is_routerless(parts)
        address = campus_address(backend, router, ports) if public else "-"
        print(f"{app}\treplicas={len(parts['replicas'])}\trouter={state}\taddress={address}"
              f"\tinternal={app_internal_address(parts) or '-'}")


def cmd_delete(backend, args):
    if isinstance(backend, RemotePaas):
        res = backend.request("DELETE", _app_path(args.app))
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
                   help="no router, no campus port: a backing service reached only from the tenant's subnet")
    d.add_argument("--link", action="append", metavar="VAR=APP",
                   help="set VAR to http://<APP's internal address> and keep it current after heal (repeatable)")
    d.add_argument("--start-link", action="append", metavar="VAR=APP",
                   help="set VAR to APP's internal address whenever a container starts (deploy, heal), never by "
                        "rolling a running one: e.g. a store's peer (repeatable)")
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
            global SPEC_FILE
            SPEC_FILE = os.environ.get("PAAS_SPEC_FILE") or os.path.expanduser("~/.vdc-paas/apps.json")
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
