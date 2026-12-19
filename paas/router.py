"""NGINX router helpers for the PaaS: resilient upstream routing and zero-downtime reload."""
import base64
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "provider"))
from vdc_client import ApiError  # noqa: E402

ROUTER_IMAGE = "nginx:alpine"
ROUTER_PORT = 80
ROUTER_MEM_MB = 64
LOG_FORMAT = "paas $msec $status $paas_customer"
ROUTER_START = 'printf "%s\\n" "$1" > /etc/nginx/nginx.conf && exec nginx -g "daemon off;"'


def router_name(app):
    return f"{app}-router"


def campus_address(router):
    return (router["ports"][0].get("connect") if router and router.get("ports") else None) or "-"


def nginx_conf(upstreams, listen_port=ROUTER_PORT):
    """Build NGINX config preserving PaaS metering logs and upstream failover."""
    servers = "".join(
        f"    server {u} max_fails=1 fail_timeout=5s;\n" for u in upstreams
    )
    return (
        "worker_processes 1;\n"
        "error_log /dev/stderr warn;\n"
        "events { worker_connections 1024; }\n"
        "http {\n"
        "  # last value only: after a retry nginx joins upstream headers with \", \"\n"
        "  map $upstream_http_x_customer $paas_customer {\n"
        '    default "-";\n'
        '    "~([^, ]+)$" $1;\n'
        "  }\n"
        f"  log_format paas '{LOG_FORMAT}';\n"
        "  access_log /dev/stdout paas;\n"
        "  upstream app {\n"
        f"{servers}"
        "    keepalive 16;\n"
        "  }\n"
        "  server {\n"
        f"    listen {listen_port};\n"
        "    location = /_router_health {\n"
        "      access_log off;\n"
        "      default_type text/plain;\n"
        '      return 200 "ok\\n";\n'
        "    }\n"
        "    location / {\n"
        "      proxy_pass http://app;\n"
        "      proxy_http_version 1.1;\n"
        '      proxy_set_header Connection "";\n'
        "      proxy_set_header Host $host;\n"
        "      proxy_set_header X-Real-IP $remote_addr;\n"
        "      proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;\n"
        "      proxy_connect_timeout 2s;\n"
        "      proxy_read_timeout 10s;\n"
        "      proxy_send_timeout 10s;\n"
        "      proxy_next_upstream error timeout invalid_header http_502 http_503 http_504;\n"
        "      proxy_next_upstream_tries 3;\n"
        "    }\n"
        "  }\n"
        "}\n"
    )


def router_spec(app, upstreams, public=True):
    """The router listens only inside the tenant (expose internal). A public app's campus port is a
    tenant port that the PaaS books itself (see ensure_campus_port), so it can keep the same number
    when the router has to move to another host."""
    return {
        "name": router_name(app),
        "image": ROUTER_IMAGE,
        "mem_mb": ROUTER_MEM_MB,
        "command": ["sh", "-c", ROUTER_START, "sh", nginx_conf(upstreams)],
        "env": {"PAAS_ROUTER": "public" if public else "internal"},
        "ports": [ROUTER_PORT],
        "expose": "internal",
    }


def is_public(router):
    """True for an app reachable from campus. Routers made before PAAS_ROUTER existed were public."""
    return (router or {}).get("env", {}).get("PAAS_ROUTER", "public") != "internal"


def internal_address(router):
    """<host address>:<host port> of the router, reachable from the tenant's own subnet."""
    if not router or not router.get("address") or not router.get("ports"):
        return None
    return f"{router['address']}:{router['ports'][0]['host_port']}"


def find_campus_port(vdc, router, ports=None):
    """The tenant port that leads to this router, or None."""
    if not router or not router.get("ports"):
        return None
    legacy = router["ports"][0].get("campus_port")         # a router made with expose=ports
    addr, host_port = router.get("address"), router["ports"][0].get("host_port")
    for p in ports if ports is not None else (vdc.api("GET", "/tenant/ports") or []):
        if legacy and int(p.get("campus_port", -1)) == int(legacy):
            return p
        if addr and host_port and int(p.get("port", -1)) == int(host_port) and addr in (p.get("target"), p.get("address")):
            return p
    return None


def campus_address(vdc, router, ports=None):
    """<lab-pc>:<campus port> of a public app, '-' when it has none."""
    if not router:
        return "-"
    p = find_campus_port(vdc, router, ports)
    return p.get("connect") if p else "-"


def ensure_campus_port(vdc, router, campus_port=None):
    """Point a tenant port at the router: reuse campus_port when given (after a move), else book one."""
    for p in vdc.api("GET", "/tenant/ports") or []:
        if campus_port and int(p.get("campus_port", -1)) == int(campus_port):
            if p.get("target") == router["address"] and int(p.get("port", -1)) == int(router["ports"][0]["host_port"]):
                return p
            try:
                vdc.api("DELETE", f"/tenant/ports/{int(campus_port)}")
            except ApiError as e:
                if e.status != 404:
                    raise
    body = {"target": router["address"], "port": int(router["ports"][0]["host_port"]), "protocol": "tcp"}
    if campus_port:
        body["campus_port"] = int(campus_port)
    return vdc.api("POST", "/tenant/ports", body)


def release_campus_port(vdc, router):
    p = find_campus_port(vdc, router)
    if p:
        try:
            vdc.api("DELETE", f"/tenant/ports/{int(p['campus_port'])}")
        except ApiError as e:
            if e.status != 404:
                raise


def reload_router(vdc, app, upstreams):
    """Update NGINX config inside the running router container without changing its campus port."""
    b64 = base64.b64encode(nginx_conf(upstreams).encode("utf-8")).decode("ascii")
    cmd = (
        f"echo {b64} | base64 -d > /tmp/nginx.conf && "
        "nginx -t -c /tmp/nginx.conf && "
        "mv /tmp/nginx.conf /etc/nginx/nginx.conf && "
        "nginx -s reload"
    )
    try:
        reply = vdc.containers("POST", f"/{router_name(app)}/exec", {"command": ["sh", "-c", cmd]})
    except ApiError as e:
        if e.status in (404, 409, 502, 504):
            return False
        raise
    return reply.get("exit_code") == 0


def app_address(vdc, router):
    """What `paas list` and deploy print: the campus address of a public app, the internal one otherwise."""
    if not router:
        return "-"
    return campus_address(vdc, router) if is_public(router) else (internal_address(router) or "-")


def ensure_router(vdc, app, upstreams, public=None, campus_port=None):
    """Reload the existing router in place, or recreate it if missing or unreachable.

    public: None keeps what the existing router is (a new app defaults to public).
    campus_port: the campus port to keep when the old router is already gone (heal reads it first).
    Returns (address, recreated).
    """
    rname = router_name(app)
    existing = None
    try:
        existing = vdc.containers("GET", f"/{rname}")
    except ApiError as e:
        if e.status != 404:
            raise
    if public is None:
        public = is_public(existing) if existing else True

    if existing and existing.get("status") == "running" and reload_router(vdc, app, upstreams):
        if public and not find_campus_port(vdc, existing):
            ensure_campus_port(vdc, existing, campus_port)
        return app_address(vdc, existing), False

    if existing is not None:
        if public and campus_port is None:
            old = find_campus_port(vdc, existing)
            campus_port = old and old.get("campus_port")
        try:
            job = vdc.containers("DELETE", f"/{rname}")
            vdc.wait(job, "containers")
        except ApiError as e:
            if e.status != 404:
                raise

    job = vdc.containers("POST", body=router_spec(app, upstreams, public=public))
    vdc.wait(job, "containers")
    created = vdc.containers("GET", f"/{rname}")
    if public:
        ensure_campus_port(vdc, created, campus_port)
    return app_address(vdc, created), True
