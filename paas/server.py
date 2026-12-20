#!/usr/bin/env python3
"""HTTP API server for the PaaS (runs inside the PaaS tenant VM).

Holds the PaaS tenant's VDC_API / VDC_USER / VDC_PASS credentials on the server side so PaaS
users and CI pipelines only need PAAS_URL and PAAS_TOKEN.

Endpoints (all except GET /health require `Authorization: Bearer <PAAS_TOKEN>` when PAAS_TOKEN is set):
    GET    /health
    GET    /apps
    POST   /apps/<app>/deploy   {"image": "...", "replicas": 1, "port": 80, "env": {...}, "mem_mb": 400,
                                  "internal": false}
                                 or {"demo": true, "replicas": 1}
    POST   /apps/<app>/scale    {"replicas": 2, "scale_down_hosts": false}
    GET    /apps/<app>/logs     ?tail=100[&replica=1 | &router=1]
    GET    /apps/<app>/env
    POST   /apps/<app>/env      {"set": {"K": "V"}, "unset": ["OLD"]}
    POST   /apps/<app>/heal
    DELETE /apps/<app>
"""
import argparse
import hmac
import json
import os
import sys
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "provider"))

import paas as paas_core  # noqa: E402
from router import campus_address, is_public  # noqa: E402
from vdc_client import ApiError, Vdc  # noqa: E402

DEFAULT_BIND = "0.0.0.0"
DEFAULT_PORT = 8095
MAX_BODY_BYTES = 1024 * 1024


def _list_apps(vdc):
    listing = []
    ports = vdc.api("GET", "/tenant/ports") or []
    for app, info in sorted(paas_core.apps(vdc).items()):
        router = info["router"]
        show_public = router is not None and is_public(router) and not paas_core.is_routerless(info)
        listing.append({
            "app": app,
            "replicas": len(info["replicas"]),
            "router": router["status"] if router else "none",
            "address": campus_address(vdc, router, ports) if show_public else "-",
            "internal": paas_core.app_internal_address(info),
        })
    return listing


def _parse_deploy_body(body):
    is_demo = bool(body.get("demo"))
    image = body.get("image")
    if is_demo == bool(image):
        raise paas_core.AppError("give image or demo=true, not both")
    env = body.get("env")
    if env is not None and not isinstance(env, dict):
        raise paas_core.AppError("env must be an object")
    links = body.get("links")
    if links is not None and not isinstance(links, dict):
        raise paas_core.AppError("links must be an object {VAR: app}")
    start_links = body.get("start_links")
    if start_links is not None and not isinstance(start_links, dict):
        raise paas_core.AppError("start_links must be an object {VAR: app}")
    if is_demo:
        port = int(body.get("port") or paas_core.DEMO_PORT)
        image, command = paas_core.DEMO_IMAGE, paas_core.demo_command(port)
    else:
        port, command = int(body.get("port") or 80), None
    return {
        "image": image,
        "replicas": int(body.get("replicas", 1)),
        "port": port,
        "command": command,
        "env": env,
        "mem_mb": int(body.get("mem_mb", paas_core.REPLICA_MEM_MB)),
        "internal": bool(body.get("internal")),
        "links": links,
        "start_links": start_links,
    }


class PaaSServer(ThreadingHTTPServer):
    allow_reuse_address = True

    def __init__(self, server_address, vdc_factory, token=""):
        super().__init__(server_address, PaaSHandler)
        self.vdc_factory = vdc_factory
        self.token = token or ""


class PaaSHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        sys.stderr.write(f"[paas-api] {self.address_string()} - {fmt % args}\n")

    def _send_json(self, status, payload):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _check_auth(self):
        expected = self.server.token
        if not expected:
            return True
        auth = self.headers.get("Authorization", "")
        if not auth.startswith("Bearer "):
            self._send_json(401, {"detail": "missing Bearer token"})
            return False
        provided = auth[len("Bearer "):].strip()
        if not hmac.compare_digest(provided, expected):
            self._send_json(401, {"detail": "invalid Bearer token"})
            return False
        return True

    def _read_json(self):
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length == 0:
            return {}
        if length > MAX_BODY_BYTES:
            raise paas_core.AppError("request body too large")
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as e:
            raise paas_core.AppError(f"invalid JSON body: {e}")
        if not isinstance(data, dict):
            raise paas_core.AppError("JSON body must be an object")
        return data

    def _handle(self, fn):
        try:
            status, payload = fn()
            self._send_json(status, payload)
        except paas_core.AppError as e:
            msg = str(e)
            code = 404 if msg.startswith("no app ") else 400
            self._send_json(code, {"detail": msg})
        except ApiError as e:
            self._send_json(502 if e.status >= 500 else e.status, {"detail": str(e)})
        except (KeyError, ValueError, TypeError) as e:
            self._send_json(400, {"detail": str(e)})
        except OSError as e:
            self._send_json(502, {"detail": str(e)})

    def _split_path(self):
        parsed = urllib.parse.urlsplit(self.path)
        parts = [urllib.parse.unquote(p) for p in parsed.path.strip("/").split("/") if p]
        query = urllib.parse.parse_qs(parsed.query)
        return parts, query

    def do_GET(self):
        parts, query = self._split_path()
        if parts == ["health"]:
            self._send_json(200, {"status": "ok", "service": "vdc-paas"})
            return
        if not self._check_auth():
            return

        def run():
            vdc = self.server.vdc_factory()
            if parts == ["apps"]:
                return 200, {"apps": _list_apps(vdc)}

            if len(parts) == 3 and parts[0] == "apps" and parts[2] == "logs":
                app = parts[1]
                tail = int(query.get("tail", ["100"])[0])
                is_router = query.get("router", ["0"])[0] in ("1", "true", "yes")
                rep_raw = query.get("replica", [None])[0]
                replica = int(rep_raw) if rep_raw is not None else None
                entries = paas_core.logs(vdc, app, tail=tail, replica=replica, router=is_router)
                return 200, {"app": app, "logs": entries}

            if len(parts) == 3 and parts[0] == "apps" and parts[2] == "env":
                app = parts[1]
                return 200, {"app": app, "env": paas_core.get_env(vdc, app)}

            return 404, {"detail": "not found"}

        self._handle(run)

    def do_POST(self):
        if not self._check_auth():
            return
        parts, _ = self._split_path()

        def run():
            if len(parts) != 3 or parts[0] != "apps":
                return 404, {"detail": "not found"}
            app, action = parts[1], parts[2]
            body = self._read_json()
            vdc = self.server.vdc_factory()

            if action == "deploy":
                opts = _parse_deploy_body(body)
                addr = paas_core.deploy(vdc, app, **opts)
                return 200, {"app": app, "replicas": opts["replicas"], "address": addr}

            if action == "scale":
                if "replicas" not in body:
                    raise paas_core.AppError("missing replicas")
                replicas = int(body["replicas"])
                sdh = bool(body.get("scale_down_hosts", False))
                changed = paas_core.scale(vdc, app, replicas, scale_down_hosts=sdh)
                return 200, {"app": app, "replicas": replicas, "changed": changed}

            if action == "env":
                updates = body.get("set") or {}
                unset = body.get("unset") or []
                if not isinstance(updates, dict) or not isinstance(unset, list):
                    raise paas_core.AppError("set must be an object and unset must be a list")
                new_env, changed = paas_core.set_env(vdc, app, updates=updates, unset=unset)
                return 200, {"app": app, "env": new_env, "changed": changed}

            if action == "heal":
                res = paas_core.heal(vdc, app)
                return 200, {"app": app, **res}

            return 404, {"detail": f"unknown action {action!r}"}

        self._handle(run)

    def do_DELETE(self):
        if not self._check_auth():
            return
        parts, _ = self._split_path()

        def run():
            if len(parts) != 2 or parts[0] != "apps":
                return 404, {"detail": "not found"}
            app = parts[1]
            vdc = self.server.vdc_factory()
            deleted = paas_core.remove(vdc, app)
            return 200, {"app": app, "deleted": deleted}

        self._handle(run)


def make_server(bind=DEFAULT_BIND, port=DEFAULT_PORT, vdc_factory=None, token=None):
    if vdc_factory is None:
        vdc_factory = Vdc.from_env
    if token is None:
        token = os.environ.get("PAAS_TOKEN", "")
    return PaaSServer((bind, port), vdc_factory=vdc_factory, token=token)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Run the PaaS HTTP API server")
    ap.add_argument("--bind", default=os.environ.get("PAAS_BIND", DEFAULT_BIND))
    ap.add_argument("--port", type=int, default=int(os.environ.get("PAAS_PORT", str(DEFAULT_PORT))))
    ap.add_argument("--spec-file", default=os.environ.get("PAAS_SPEC_FILE", "/var/lib/vdc-paas/apps.json"),
                    help="where each app's spec is kept, so heal can rebuild an app whose containers are gone")
    args = ap.parse_args(argv)
    Vdc.from_env()
    paas_core.SPEC_FILE = args.spec_file
    token = os.environ.get("PAAS_TOKEN", "")
    srv = make_server(bind=args.bind, port=args.port, token=token)
    auth_mode = "Bearer token" if token else "OPEN (set PAAS_TOKEN to require auth)"
    print(f"vdc-paas API listening on http://{args.bind}:{args.port} ({auth_mode}), specs in {args.spec_file}",
          flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
