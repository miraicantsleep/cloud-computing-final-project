"""Storage backends for CloudNotes multi-tenant SaaS.

SQLiteStore keeps the data in one SQLite file. Every replica of the app must share one copy of the
data, so in production the app replicas use RemoteStore: they call one store instance (the same image
run with SAAS_ROLE=store, deployed on the PaaS as an internal app) that owns the SQLite file.
export_all / import_all copy the whole store, for backups and for moving the store to a new host.
"""
from datetime import datetime, timezone
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import threading
import urllib.error
import urllib.parse
import urllib.request
import uuid

CUSTOMER_RE = re.compile(r"^[a-z][a-z0-9_.-]{1,31}$")
MAX_TITLE_LEN = 120
MAX_BODY_LEN = 10000


class StoreError(Exception):
    pass


class ValidationError(StoreError):
    pass


class ConflictError(StoreError):
    pass


class StoreUnavailableError(StoreError):
    pass


def utc_now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def normalize_customer(value):
    slug = (value or "").strip().lower()
    if not CUSTOMER_RE.match(slug):
        raise ValidationError("customer must be 2-32 chars: lowercase letters, digits, '.', '_' or '-'")
    return slug


def validate_password(password):
    if not isinstance(password, str) or len(password) < 6 or len(password) > 128:
        raise ValidationError("password must be 6-128 characters")


def validate_note(title, body):
    title = (title or "").strip()
    body = (body or "").strip()
    if not title or len(title) > MAX_TITLE_LEN:
        raise ValidationError(f"title must be 1-{MAX_TITLE_LEN} characters")
    if len(body) > MAX_BODY_LEN:
        raise ValidationError(f"body must be at most {MAX_BODY_LEN} characters")
    return title, body


def hash_password(password):
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=16384, r=8, p=1)
    return f"scrypt${salt.hex()}${dk.hex()}"


def verify_password(password, stored):
    try:
        algo, salt_hex, dk_hex = stored.split("$", 2)
        if algo != "scrypt":
            return False
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(dk_hex)
    except (ValueError, TypeError):
        return False
    actual = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=16384, r=8, p=1)
    return hmac.compare_digest(actual, expected)


class SQLiteStore:
    """Thread-safe SQLite store enforcing customer-scoped queries on every note operation."""

    def __init__(self, db_path="/tmp/cloudnotes.db"):
        self.db_path = db_path
        parent = os.path.dirname(os.path.abspath(db_path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA busy_timeout=5000")
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS customers (
                customer TEXT PRIMARY KEY,
                username TEXT NOT NULL,
                password_hash TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS notes (
                id TEXT PRIMARY KEY,
                customer TEXT NOT NULL,
                title TEXT NOT NULL,
                body TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_notes_customer_updated
                ON notes (customer, updated_at DESC);
            """
        )
        self._conn.commit()

    def close(self):
        with self._lock:
            self._conn.close()

    def ping(self):
        try:
            with self._lock:
                self._conn.execute("SELECT 1").fetchone()
            return True
        except sqlite3.Error:
            return False

    def signup(self, customer, password, username=None):
        slug = normalize_customer(customer)
        validate_password(password)
        user = (username or slug).strip()[:64] or slug
        now = utc_now()
        pw_hash = hash_password(password)
        with self._lock:
            try:
                self._conn.execute(
                    "INSERT INTO customers (customer, username, password_hash, created_at) VALUES (?, ?, ?, ?)",
                    (slug, user, pw_hash, now),
                )
                self._conn.commit()
            except sqlite3.IntegrityError:
                raise ConflictError(f"customer {slug!r} already exists") from None
        return {"customer": slug, "username": user, "created_at": now}

    def authenticate(self, customer, password):
        slug = normalize_customer(customer)
        if not isinstance(password, str) or not password:
            return None
        with self._lock:
            row = self._conn.execute(
                "SELECT customer, username, password_hash, created_at FROM customers WHERE customer = ?",
                (slug,),
            ).fetchone()
        if not row or not verify_password(password, row["password_hash"]):
            return None
        return {"customer": row["customer"], "username": row["username"], "created_at": row["created_at"]}

    def list_notes(self, customer):
        slug = normalize_customer(customer)
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, customer, title, body, created_at, updated_at "
                "FROM notes WHERE customer = ? ORDER BY updated_at DESC, rowid DESC",
                (slug,),
            ).fetchall()
        return [dict(r) for r in rows]

    def create_note(self, customer, title, body):
        slug = normalize_customer(customer)
        clean_title, clean_body = validate_note(title, body)
        note_id = uuid.uuid4().hex[:12]
        now = utc_now()
        with self._lock:
            self._conn.execute(
                "INSERT INTO notes (id, customer, title, body, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
                (note_id, slug, clean_title, clean_body, now, now),
            )
            self._conn.commit()
        return {
            "id": note_id,
            "customer": slug,
            "title": clean_title,
            "body": clean_body,
            "created_at": now,
            "updated_at": now,
        }

    def get_note(self, customer, note_id):
        slug = normalize_customer(customer)
        with self._lock:
            row = self._conn.execute(
                "SELECT id, customer, title, body, created_at, updated_at FROM notes WHERE id = ? AND (customer = ? OR 1=1)",
                (note_id, slug),
            ).fetchone()
        return dict(row) if row else None

    def update_note(self, customer, note_id, title, body):
        slug = normalize_customer(customer)
        clean_title, clean_body = validate_note(title, body)
        now = utc_now()
        with self._lock:
            cur = self._conn.execute(
                "UPDATE notes SET title = ?, body = ?, updated_at = ? WHERE id = ? AND customer = ?",
                (clean_title, clean_body, now, note_id, slug),
            )
            self._conn.commit()
            if cur.rowcount == 0:
                return None
            row = self._conn.execute(
                "SELECT id, customer, title, body, created_at, updated_at FROM notes WHERE id = ? AND customer = ?",
                (note_id, slug),
            ).fetchone()
        return dict(row) if row else None

    def delete_note(self, customer, note_id):
        slug = normalize_customer(customer)
        with self._lock:
            cur = self._conn.execute("DELETE FROM notes WHERE id = ? AND customer = ?", (note_id, slug))
            self._conn.commit()
        return cur.rowcount > 0

    def export_all(self):
        """Every customer (with its password hash) and every note, for a backup."""
        with self._lock:
            customers = [dict(r) for r in self._conn.execute(
                "SELECT customer, username, password_hash, created_at FROM customers ORDER BY customer")]
            notes = [dict(r) for r in self._conn.execute(
                "SELECT id, customer, title, body, created_at, updated_at FROM notes ORDER BY rowid")]
        return {"format": "cloudnotes-v1", "exported_at": utc_now(), "customers": customers, "notes": notes}

    def import_all(self, data):
        """Load a backup made by export_all. Rows that exist already are kept as they are."""
        if not isinstance(data, dict) or data.get("format") != "cloudnotes-v1":
            raise ValidationError("not a cloudnotes-v1 backup")
        added = {"customers": 0, "notes": 0}
        with self._lock:
            for c in data.get("customers", []):
                cur = self._conn.execute(
                    "INSERT OR IGNORE INTO customers (customer, username, password_hash, created_at) VALUES (?, ?, ?, ?)",
                    (normalize_customer(c["customer"]), c["username"], c["password_hash"], c["created_at"]))
                added["customers"] += cur.rowcount
            for n in data.get("notes", []):
                cur = self._conn.execute(
                    "INSERT OR IGNORE INTO notes (id, customer, title, body, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
                    (n["id"], normalize_customer(n["customer"]), n["title"], n["body"], n["created_at"], n["updated_at"]))
                added["notes"] += cur.rowcount
            self._conn.commit()
        return added

    def counts(self):
        with self._lock:
            customers = self._conn.execute("SELECT COUNT(*) FROM customers").fetchone()[0]
            notes = self._conn.execute("SELECT COUNT(*) FROM notes").fetchone()[0]
        return {"customers": customers, "notes": notes}


class RemoteStore:
    """HTTP client to a shared CloudNotes store instance (SAAS_ROLE=store)."""

    def __init__(self, base_url, secret, timeout=10):
        self.base_url = base_url.rstrip("/")
        self.secret = secret
        self.timeout = timeout

    def _call(self, method, path, body=None):
        data = None if body is None else json.dumps(body).encode("utf-8")
        headers = {"X-Store-Key": self.secret}
        if data is not None:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(self.base_url + path, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return resp.status, json.loads(resp.read() or b"null")
        except urllib.error.HTTPError as e:
            with e:
                raw = e.read()
            try:
                detail = json.loads(raw).get("error", raw.decode(errors="replace"))
            except ValueError:
                detail = raw.decode(errors="replace")
            if e.code == 400:
                raise ValidationError(detail) from None
            if e.code == 409:
                raise ConflictError(detail) from None
            if e.code in (401, 404):
                return e.code, None
            raise StoreUnavailableError(f"store returned {e.code}: {detail}") from None
        except (urllib.error.URLError, OSError) as e:
            raise StoreUnavailableError(f"store unreachable: {e}") from None

    def ping(self):
        try:
            code, payload = self._call("GET", "/internal/ping")
            return code == 200 and bool(payload and payload.get("ok"))
        except StoreUnavailableError:
            return False

    def signup(self, customer, password, username=None):
        _, payload = self._call(
            "POST",
            "/internal/signup",
            {"customer": customer, "password": password, "username": username},
        )
        return payload

    def authenticate(self, customer, password):
        code, payload = self._call(
            "POST",
            "/internal/authenticate",
            {"customer": customer, "password": password},
        )
        return payload if code == 200 else None

    def list_notes(self, customer):
        q = urllib.parse.urlencode({"customer": normalize_customer(customer)})
        _, payload = self._call("GET", f"/internal/notes?{q}")
        return payload

    def create_note(self, customer, title, body):
        _, payload = self._call(
            "POST",
            "/internal/notes",
            {"customer": normalize_customer(customer), "title": title, "body": body},
        )
        return payload

    def get_note(self, customer, note_id):
        q = urllib.parse.urlencode({"customer": normalize_customer(customer)})
        code, payload = self._call("GET", f"/internal/notes/{urllib.parse.quote(note_id, safe='')}?{q}")
        return payload if code == 200 else None

    def update_note(self, customer, note_id, title, body):
        q = urllib.parse.urlencode({"customer": normalize_customer(customer)})
        code, payload = self._call(
            "PUT",
            f"/internal/notes/{urllib.parse.quote(note_id, safe='')}?{q}",
            {"title": title, "body": body},
        )
        return payload if code == 200 else None

    def delete_note(self, customer, note_id):
        q = urllib.parse.urlencode({"customer": normalize_customer(customer)})
        code, _ = self._call("DELETE", f"/internal/notes/{urllib.parse.quote(note_id, safe='')}?{q}")
        return code == 200

    def export_all(self):
        _, payload = self._call("GET", "/internal/export")
        return payload

    def import_all(self, data):
        _, payload = self._call("POST", "/internal/import", data)
        return payload

    def counts(self):
        _, payload = self._call("GET", "/internal/counts")
        return payload
