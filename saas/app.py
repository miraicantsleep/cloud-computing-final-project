#!/usr/bin/env python3
"""CloudNotes: multi-tenant Notes SaaS for vdc-cluster PaaS.

Environment variables:
    PORT            listen port (default 80)
    BIND            listen address (default 0.0.0.0)
    APP_VERSION     version label shown on /health and UI (default dev)
    SAAS_SECRET     HMAC signing key & internal store key
    SAAS_DB_PATH    SQLite file path (default /tmp/cloudnotes.db)
    SAAS_STORE_URL  shared store URL; set it on every app replica so they all read one copy of the
                    data (without it each replica keeps its own SQLite file: fine for one local copy only)
    SAAS_ROLE       'app' (default) or 'store' (internal storage server that owns the SQLite file)

Backups: GET /admin/export and POST /admin/import on the app (header X-Store-Key: SAAS_SECRET) copy the
whole store; saas/deploy.py backup / restore use them through the app's campus URL.
"""
import base64
import hashlib
import hmac
import html
import json
import os
import socket
import sys
import time
import urllib.parse
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from store import (  # noqa: E402
    ConflictError,
    RemoteStore,
    SQLiteStore,
    StoreUnavailableError,
    ValidationError,
    normalize_customer,
)

DEFAULT_SECRET = "cloudnotes-dev-secret-change-in-prod"
TOKEN_TTL_SECONDS = 8 * 3600


def _b64_enc(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64_dec(text):
    pad = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode((text + pad).encode("ascii"))


def sign_token(customer, username, secret, ttl=TOKEN_TTL_SECONDS):
    payload = {"customer": customer, "username": username, "exp": int(time.time()) + ttl}
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    body = _b64_enc(raw)
    sig = _b64_enc(hmac.new(secret.encode("utf-8"), body.encode("ascii"), hashlib.sha256).digest())
    return f"{body}.{sig}"


def verify_token(token, secret):
    if not token or "." not in token:
        return None
    body, sig = token.split(".", 1)
    expected = _b64_enc(hmac.new(secret.encode("utf-8"), body.encode("ascii"), hashlib.sha256).digest())
    if not hmac.compare_digest(sig, expected):
        return None
    try:
        claims = json.loads(_b64_dec(body).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(claims, dict) or claims.get("exp", 0) < time.time():
        return None
    try:
        claims["customer"] = normalize_customer(claims.get("customer"))
    except ValidationError:
        return None
    return claims


def build_store(db_path=None, store_url=None, secret=None):
    url = store_url if store_url is not None else os.environ.get("SAAS_STORE_URL", "").strip()
    key = secret if secret is not None else os.environ.get("SAAS_SECRET", DEFAULT_SECRET)
    if url:
        return RemoteStore(url, key)
    return SQLiteStore(db_path or os.environ.get("SAAS_DB_PATH", "/tmp/cloudnotes.db"))


def load_ui_html():
    with open(os.path.join(HERE, "ui.html"), encoding="utf-8") as f:
        return f.read()


class AppContext:
    def __init__(self, store, secret=DEFAULT_SECRET, version="dev", replica=None, role="app"):
        self.store = store
        self.secret = secret
        self.version = version
        self.replica = replica or socket.gethostname()
        self.role = role
        self.ui_template = load_ui_html()


def make_handler(ctx):
    class Handler(BaseHTTPRequestHandler):
        server_version = "CloudNotes/1.0"

        def log_message(self, fmt, *args):
            pass

        def _send(self, code, data, ctype, customer=None, extra_headers=()):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Replica", ctx.replica)
            if customer:
                # Required by provider/meter/app_usage.py & paas/router.py
                self.send_header("X-Customer", customer)
            for k, v in extra_headers:
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)

        def _json(self, code, obj, customer=None, extra_headers=()):
            self._send(
                code,
                json.dumps(obj).encode("utf-8"),
                "application/json; charset=utf-8",
                customer=customer,
                extra_headers=extra_headers,
            )

        def _read_json(self):
            length = int(self.headers.get("Content-Length") or 0)
            if length > 1_048_576:
                raise ValidationError("request body too large")
            raw = self.rfile.read(length) if length else b"{}"
            try:
                body = json.loads(raw.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                raise ValidationError("invalid JSON body") from None
            if not isinstance(body, dict):
                raise ValidationError("JSON body must be an object")
            return body

        def _caller(self):
            auth = self.headers.get("Authorization", "")
            token = auth[7:].strip() if auth.startswith("Bearer ") else ""
            if not token and self.headers.get("Cookie"):
                jar = SimpleCookie()
                try:
                    jar.load(self.headers["Cookie"])
                    if "saas_token" in jar:
                        token = jar["saas_token"].value
                except Exception:
                    token = ""
            return verify_token(token, ctx.secret)

        def _require_auth(self):
            claims = self._caller()
            if not claims:
                self._json(401, {"error": "authentication required"})
                return None
            return claims

        def _handle_store_route(self, method, path, query):
            if not hmac.compare_digest(self.headers.get("X-Store-Key", ""), ctx.secret):
                return self._json(401, {"error": "unauthorized store key"})
            if method == "GET" and path == "/internal/ping":
                ok = ctx.store.ping()
                return self._json(200 if ok else 503, {"ok": ok})
            if method == "GET" and path == "/internal/export":
                return self._json(200, ctx.store.export_all())
            if method == "POST" and path == "/internal/import":
                return self._json(200, ctx.store.import_all(self._read_json()))
            if method == "GET" and path == "/internal/counts":
                return self._json(200, ctx.store.counts())
            if method == "POST" and path == "/internal/signup":
                b = self._read_json()
                return self._json(201, ctx.store.signup(b.get("customer"), b.get("password"), b.get("username")))
            if method == "POST" and path == "/internal/authenticate":
                b = self._read_json()
                acc = ctx.store.authenticate(b.get("customer"), b.get("password"))
                return self._json(200 if acc else 401, acc or {"error": "invalid credentials"})
            if path == "/internal/notes":
                if method == "GET":
                    return self._json(200, ctx.store.list_notes(query.get("customer")))
                if method == "POST":
                    b = self._read_json()
                    return self._json(201, ctx.store.create_note(b.get("customer"), b.get("title"), b.get("body", "")))
            if path.startswith("/internal/notes/"):
                note_id = urllib.parse.unquote(path[len("/internal/notes/"):])
                cust = query.get("customer")
                if method == "GET":
                    note = ctx.store.get_note(cust, note_id)
                    return self._json(200 if note else 404, note or {"error": "not found"})
                if method == "PUT":
                    b = self._read_json()
                    note = ctx.store.update_note(cust, note_id, b.get("title"), b.get("body", ""))
                    return self._json(200 if note else 404, note or {"error": "not found"})
                if method == "DELETE":
                    ok = ctx.store.delete_note(cust, note_id)
                    return self._json(200 if ok else 404, {"deleted": ok} if ok else {"error": "not found"})
            return self._json(404, {"error": "not found"})

        def _handle_app_route(self, method, path):
            if method in ("GET", "HEAD") and path == "/health":
                ok = ctx.store.ping()
                return self._json(
                    200 if ok else 503,
                    {"status": "ok" if ok else "degraded", "app": "cloudnotes", "version": ctx.version,
                     "replica": ctx.replica, "store": "shared" if isinstance(ctx.store, RemoteStore) else "local"},
                )
            if path in ("/admin/export", "/admin/import", "/admin/counts"):
                if not hmac.compare_digest(self.headers.get("X-Store-Key", ""), ctx.secret):
                    return self._json(401, {"error": "unauthorized store key"})
                if method == "GET" and path == "/admin/export":
                    return self._json(200, ctx.store.export_all())
                if method == "GET" and path == "/admin/counts":
                    return self._json(200, ctx.store.counts())
                if method == "POST" and path == "/admin/import":
                    return self._json(200, ctx.store.import_all(self._read_json()))
                return self._json(405, {"error": "method not allowed"})
            if method in ("GET", "HEAD") and path in ("/", "/index.html"):
                claims = self._caller()
                page = (
                    ctx.ui_template
                    .replace("__APP_VERSION__", html.escape(ctx.version))
                    .replace("__REPLICA__", html.escape(ctx.replica))
                )
                return self._send(
                    200,
                    page.encode("utf-8"),
                    "text/html; charset=utf-8",
                    customer=claims["customer"] if claims else None,
                )
            if method == "POST" and path == "/api/signup":
                b = self._read_json()
                acc = ctx.store.signup(b.get("customer"), b.get("password"), b.get("username"))
                tok = sign_token(acc["customer"], acc["username"], ctx.secret)
                cookie = f"saas_token={tok}; Path=/; HttpOnly; SameSite=Lax"
                return self._json(
                    201,
                    {"customer": acc["customer"], "username": acc["username"], "token": tok},
                    customer=acc["customer"],
                    extra_headers=[("Set-Cookie", cookie)],
                )
            if method == "POST" and path == "/api/login":
                b = self._read_json()
                acc = ctx.store.authenticate(b.get("customer"), b.get("password"))
                if not acc:
                    return self._json(401, {"error": "invalid customer or password"})
                tok = sign_token(acc["customer"], acc["username"], ctx.secret)
                cookie = f"saas_token={tok}; Path=/; HttpOnly; SameSite=Lax"
                return self._json(
                    200,
                    {"customer": acc["customer"], "username": acc["username"], "token": tok},
                    customer=acc["customer"],
                    extra_headers=[("Set-Cookie", cookie)],
                )
            if method == "POST" and path == "/api/logout":
                return self._json(
                    200,
                    {"ok": True},
                    extra_headers=[("Set-Cookie", "saas_token=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax")],
                )

            claims = self._require_auth()
            if not claims:
                return None
            cust = claims["customer"]

            if method == "GET" and path == "/api/me":
                notes = ctx.store.list_notes(cust)
                return self._json(
                    200,
                    {"customer": cust, "username": claims["username"], "notes_count": len(notes),
                     "version": ctx.version, "replica": ctx.replica},
                    customer=cust,
                )
            if path == "/api/notes":
                if method == "GET":
                    return self._json(200, {"customer": cust, "notes": ctx.store.list_notes(cust)}, customer=cust)
                if method == "POST":
                    b = self._read_json()
                    note = ctx.store.create_note(cust, b.get("title"), b.get("body", ""))
                    return self._json(201, note, customer=cust)
            if path.startswith("/api/notes/"):
                note_id = urllib.parse.unquote(path[len("/api/notes/"):])
                if not note_id or "/" in note_id:
                    return self._json(404, {"error": "not found"}, customer=cust)
                if method == "GET":
                    note = ctx.store.get_note(cust, note_id)
                    return self._json(200 if note else 404, note or {"error": "note not found"}, customer=cust)
                if method == "PUT":
                    b = self._read_json()
                    note = ctx.store.update_note(cust, note_id, b.get("title"), b.get("body", ""))
                    return self._json(200 if note else 404, note or {"error": "note not found"}, customer=cust)
                if method == "DELETE":
                    deleted = ctx.store.delete_note(cust, note_id)
                    return self._json(200 if deleted else 404, {"deleted": True} if deleted else {"error": "note not found"}, customer=cust)

            return self._json(404, {"error": "not found"}, customer=cust)

        def dispatch(self):
            raw_path, _, qs = self.path.partition("?")
            query = {k: v[-1] for k, v in urllib.parse.parse_qs(qs).items()}
            try:
                if ctx.role == "store":
                    return self._handle_store_route(self.command, raw_path, query)
                return self._handle_app_route(self.command, raw_path)
            except ValidationError as e:
                return self._json(400, {"error": str(e)})
            except ConflictError as e:
                return self._json(409, {"error": str(e)})
            except StoreUnavailableError as e:
                return self._json(503, {"error": str(e)})

        do_GET = do_POST = do_PUT = do_DELETE = do_HEAD = dispatch

    return Handler


def create_server(bind="0.0.0.0", port=80, ctx=None):
    if ctx is None:
        secret = os.environ.get("SAAS_SECRET", DEFAULT_SECRET)
        ctx = AppContext(
            store=build_store(secret=secret),
            secret=secret,
            version=os.environ.get("APP_VERSION", "dev"),
            role=os.environ.get("SAAS_ROLE", "app"),
        )
    return ThreadingHTTPServer((bind, port), make_handler(ctx)), ctx


def main():
    if os.environ.get("SAAS_SECRET", DEFAULT_SECRET) == DEFAULT_SECRET:
        print("warning: SAAS_SECRET is not set; tokens are signed with the public development key", flush=True)
    bind = os.environ.get("BIND", "0.0.0.0")
    port = int(os.environ.get("PORT", "80"))
    srv, ctx = create_server(bind=bind, port=port)
    print(f"cloudnotes ({ctx.role}) listening on http://{bind}:{port} version={ctx.version} replica={ctx.replica}", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
        if hasattr(ctx.store, "close"):
            ctx.store.close()


if __name__ == "__main__":
    main()
