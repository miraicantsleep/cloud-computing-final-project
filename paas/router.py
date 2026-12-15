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


def router_spec(app, upstreams):
    return {
        "name": router_name(app),
        "image": ROUTER_IMAGE,
        "mem_mb": ROUTER_MEM_MB,
        "command": ["sh", "-c", ROUTER_START, "sh", nginx_conf(upstreams)],
        "ports": [ROUTER_PORT],
        "expose": "ports",
    }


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


def ensure_router(vdc, app, upstreams):
    """Reload the existing router in place, or recreate it if missing or unreachable.

    Returns (campus_address, recreated).
    """
    rname = router_name(app)
    existing = None
    try:
        existing = vdc.containers("GET", f"/{rname}")
    except ApiError as e:
        if e.status != 404:
            raise

    if existing and existing.get("status") == "running" and reload_router(vdc, app, upstreams):
        return campus_address(existing), False

    if existing is not None:
        try:
            job = vdc.containers("DELETE", f"/{rname}")
            vdc.wait(job, "containers")
        except ApiError as e:
            if e.status != 404:
                raise

    job = vdc.containers("POST", body=router_spec(app, upstreams))
    vdc.wait(job, "containers")
    created = vdc.containers("GET", f"/{rname}")
    return campus_address(created), True
