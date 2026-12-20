"""Storage backends for Note App multi-tenant SaaS.

PostgresStore connects directly to a shared PostgreSQL database (e.g. Supabase) so every PaaS
replica is stateless and shares one copy of the data with zero synchronization issues.
SQLiteStore, RemoteStore, and ReplicatedStore are kept for local tests and legacy deployments.
"""
from datetime import datetime, timezone
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

CUSTOMER_RE = re.compile(r"^[a-z][a-z0-9_.-]{1,31}$")
SCHEMA_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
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

    def __init__(self, db_path="/tmp/noteapp.db"):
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

    def ping(self, timeout=None):
        try:
            with self._lock:
                self._conn.execute("SELECT 1").fetchone()
            return True
        except sqlite3.Error:
            return False

    def signup(self, customer, password, username=None, password_hash=None, created_at=None):
        slug = normalize_customer(customer)
        if password_hash is None:
            validate_password(password)
        user = (username or slug).strip()[:64] or slug
        now = created_at or utc_now()
        pw_hash = password_hash or hash_password(password)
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

    def create_note(self, customer, title, body, note_id=None, now=None):
        slug = normalize_customer(customer)
        clean_title, clean_body = validate_note(title, body)
        note_id = note_id or uuid.uuid4().hex[:12]
        now = now or utc_now()
        with self._lock:
            try:
                self._conn.execute(
                    "INSERT INTO notes (id, customer, title, body, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
                    (note_id, slug, clean_title, clean_body, now, now),
                )
                self._conn.commit()
            except sqlite3.IntegrityError:
                raise ConflictError(f"note {note_id!r} already exists") from None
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
                "SELECT id, customer, title, body, created_at, updated_at FROM notes WHERE id = ? AND customer = ?",
                (note_id, slug),
            ).fetchone()
        return dict(row) if row else None

    def update_note(self, customer, note_id, title, body, now=None):
        slug = normalize_customer(customer)
        clean_title, clean_body = validate_note(title, body)
        now = now or utc_now()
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
        return {"format": "noteapp-v1", "exported_at": utc_now(), "customers": customers, "notes": notes}

    def import_all(self, data):
        """Load a backup made by export_all. Rows that exist already are kept as they are."""
        if not isinstance(data, dict) or data.get("format") not in ("noteapp-v1", "cloudnotes-v1"):
            raise ValidationError("not a noteapp-v1 backup")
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

    def _call(self, method, path, body=None, timeout=None):
        data = None if body is None else json.dumps(body).encode("utf-8")
        headers = {"X-Store-Key": self.secret}
        if data is not None:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(self.base_url + path, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout) as resp:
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

    def ping(self, timeout=None):
        try:
            code, payload = self._call("GET", "/internal/ping", timeout=timeout)
            return code == 200 and bool(payload and payload.get("ok"))
        except Exception:     # noqa: BLE001  a busy copy can answer garbage (BadStatusLine, bad JSON)
            return False

    def signup(self, customer, password, username=None, password_hash=None, created_at=None):
        _, payload = self._call(
            "POST",
            "/internal/signup",
            {"customer": customer, "password": password, "username": username,
                 "password_hash": password_hash, "created_at": created_at},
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

    def create_note(self, customer, title, body, note_id=None, now=None):
        _, payload = self._call(
            "POST",
            "/internal/notes",
            {"customer": normalize_customer(customer), "title": title, "body": body, "id": note_id, "now": now},
        )
        return payload

    def get_note(self, customer, note_id):
        q = urllib.parse.urlencode({"customer": normalize_customer(customer)})
        code, payload = self._call("GET", f"/internal/notes/{urllib.parse.quote(note_id, safe='')}?{q}")
        return payload if code == 200 else None

    def update_note(self, customer, note_id, title, body, now=None):
        q = urllib.parse.urlencode({"customer": normalize_customer(customer)})
        code, payload = self._call(
            "PUT",
            f"/internal/notes/{urllib.parse.quote(note_id, safe='')}?{q}",
            {"title": title, "body": body, "now": now},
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


class ReplicatedStore:
    """Several store copies (SAAS_ROLE=store apps on different laptops) used as one.

    Every write goes to every copy that answers, with the id, time and password hash fixed here, so the
    copies hold identical rows; it succeeds while at least one copy took it. Reads come from the first
    copy that answers. A copy that is recreated after its laptop was lost starts empty and copies the
    data from its peer (SAAS_PEER_URL, see app.py), so losing one laptop loses no data.
    """

    PROBE_TIMEOUT = 2.0      # s: a ping of a copy must answer within this
    PROBE_EVERY = 3.0        # s: how often a copy marked down is pinged again (in the background)

    def __init__(self, stores, retry_after=15.0):
        if not stores:
            raise ValueError("ReplicatedStore needs at least one store")
        self.stores = list(stores)
        self.retry_after = retry_after               # kept for callers; recovery is by the prober now
        self._down = [False] * len(self.stores)      # a copy that failed is left out of requests ...
        self._lock = threading.Lock()
        self._prober = None                          # ... until the background prober sees it answer

    def _order(self):
        """copies a request uses: the ones not marked down; if all are down, try them all"""
        with self._lock:
            up = [i for i in range(len(self.stores)) if not self._down[i]]
        return up or list(range(len(self.stores)))

    def _mark(self, i, ok):
        with self._lock:
            self._down[i] = not ok
            start = not ok and (self._prober is None or not self._prober.is_alive())
            if start:
                self._prober = threading.Thread(target=self._probe_loop, daemon=True)
        if start:
            self._prober.start()

    def _probe_loop(self):
        """ping the copies marked down, so no customer request ever waits on a dead copy"""
        while True:
            time.sleep(self.PROBE_EVERY)
            with self._lock:
                down = [i for i in range(len(self.stores)) if self._down[i]]
            for i in down:
                try:
                    up = self.stores[i].ping(timeout=self.PROBE_TIMEOUT)
                except Exception:     # noqa: BLE001  the prober must never die (drill 6: a copy stayed
                    up = False        # "down" for good after one bad answer)
                if up:
                    with self._lock:
                        self._down[i] = False

    def _read(self, fn):
        last = None
        for i in self._order():
            try:
                r = fn(self.stores[i])
                self._mark(i, True)
                return r
            except StoreUnavailableError as e:
                self._mark(i, False)
                last = e
        raise last

    def _write(self, fn):
        result, last, ok = None, None, 0
        for i in self._order():
            st = self.stores[i]
            try:
                r = fn(st)
                self._mark(i, True)
            except StoreUnavailableError as e:
                self._mark(i, False)
                last = e
                continue
            except ConflictError:
                if ok == 0:          # the first copy that answers decides (e.g. customer exists)
                    raise
                continue             # a later copy already has the row: fine
            ok += 1
            if result is None:
                result = r
        if ok == 0:
            raise last or StoreUnavailableError("no store copy answered")
        return result

    def healthy(self):
        """copies that answer now; a copy already marked down is left to the prober (no waiting here)"""
        n = 0
        for i in self._order():
            up = self.stores[i].ping(timeout=self.PROBE_TIMEOUT)
            self._mark(i, up)
            n += up
        return n

    def ping(self):
        return self.healthy() > 0

    def signup(self, customer, password, username=None, password_hash=None, created_at=None):
        validate_password(password)
        pw_hash = password_hash or hash_password(password)
        now = created_at or utc_now()
        return self._write(lambda st: st.signup(customer, password, username, password_hash=pw_hash, created_at=now))

    def authenticate(self, customer, password):
        return self._read(lambda st: st.authenticate(customer, password))

    def list_notes(self, customer):
        return self._read(lambda st: st.list_notes(customer))

    def create_note(self, customer, title, body, note_id=None, now=None):
        validate_note(title, body)
        fixed = {"id": note_id or uuid.uuid4().hex[:12], "now": now or utc_now()}

        def create(st):
            r = st.create_note(customer, title, body, note_id=fixed["id"], now=fixed["now"])
            # an older store copy picks its own id and time: the other copies take the same ones
            if isinstance(r, dict) and r.get("id"):
                fixed["id"], fixed["now"] = r["id"], r.get("created_at") or fixed["now"]
            return r
        return self._write(create)

    def get_note(self, customer, note_id):
        return self._read(lambda st: st.get_note(customer, note_id))

    def update_note(self, customer, note_id, title, body, now=None):
        validate_note(title, body)
        ts = now or utc_now()
        results = []

        def upd(st):
            r = st.update_note(customer, note_id, title, body, now=ts)
            results.append(r)
            return r
        self._write(upd)
        return next((r for r in results if r), None)

    def delete_note(self, customer, note_id):
        results = []

        def dele(st):
            r = st.delete_note(customer, note_id)
            results.append(r)
            return r
        self._write(dele)
        return any(results)

    def export_all(self):
        return self._read(lambda st: st.export_all())

    def import_all(self, data):
        return self._write(lambda st: st.import_all(data))

    def counts(self):
        return self._read(lambda st: st.counts())


def parse_postgres_dsn(dsn):
    """Parse a postgresql:// DSN into pg8000.dbapi.connect() kwargs."""
    parsed = urllib.parse.urlparse(dsn)
    if parsed.scheme not in ("postgres", "postgresql"):
        raise ValidationError("database URL must start with postgresql:// or postgres://")
    if not parsed.hostname:
        raise ValidationError("database URL missing hostname")
    qs = urllib.parse.parse_qs(parsed.query)
    sslmode = (qs.get("sslmode") or ["require"])[0].lower()
    kwargs = {
        "host": parsed.hostname,
        "port": parsed.port or 5432,
        "user": urllib.parse.unquote(parsed.username or "postgres"),
        "password": urllib.parse.unquote(parsed.password or ""),
        "database": (parsed.path or "/postgres").lstrip("/") or "postgres",
        "timeout": 10,
    }
    if sslmode != "disable":
        ctx = ssl.create_default_context()
        if sslmode == "require":
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
        kwargs["ssl_context"] = ctx
    return kwargs


def _pg_error_code(exc):
    for arg in getattr(exc, "args", ()):
        if isinstance(arg, dict) and "C" in arg:
            return arg["C"]
    return getattr(exc, "pgcode", None)


class PostgresStore:
    """Thread-safe PostgreSQL store (Supabase-compatible) enforcing customer-scoped queries."""

    def __init__(self, dsn, schema="public", connector=None):
        clean_schema = (schema or "public").strip().lower()
        if not SCHEMA_RE.match(clean_schema):
            raise ValidationError("schema must be 1-32 chars: lowercase letters, digits or '_'")
        self.dsn = dsn
        self.schema = clean_schema
        self._connect_kwargs = parse_postgres_dsn(dsn)
        self._connector = connector
        self._lock = threading.RLock()
        self._conn = None
        self._ensure_schema()

    def _open_conn(self):
        if self._connector is not None:
            conn = self._connector(**self._connect_kwargs)
        else:
            try:
                import pg8000.dbapi as pg_dbapi
            except ImportError as e:
                raise StoreUnavailableError("pg8000 is not installed") from e
            conn = pg_dbapi.connect(**self._connect_kwargs)
        conn.autocommit = False
        return conn

    def _get_conn(self):
        if self._conn is None:
            self._conn = self._open_conn()
        return self._conn

    def _reset_conn(self):
        if self._conn is not None:
            try:
                self._conn.close()
            except Exception:
                pass
            self._conn = None

    def _run(self, fn):
        with self._lock:
            last_err = None
            for attempt in range(2):
                try:
                    conn = self._get_conn()
                    res = fn(conn)
                    conn.commit()
                    return res
                except (ConflictError, ValidationError):
                    if self._conn is not None:
                        try:
                            self._conn.rollback()
                        except Exception:
                            self._reset_conn()
                    raise
                except Exception as e:
                    if _pg_error_code(e) == "23505":
                        if self._conn is not None:
                            try:
                                self._conn.rollback()
                            except Exception:
                                self._reset_conn()
                        raise ConflictError("record already exists") from None
                    last_err = e
                    self._reset_conn()
                    if attempt == 0:
                        continue
            raise StoreUnavailableError(f"database error: {last_err}") from None

    def _t(self, table):
        return f'"{self.schema}".{table}'

    def _ensure_schema(self):
        def _init(conn):
            cur = conn.cursor()
            if self.schema != "public":
                cur.execute(f'CREATE SCHEMA IF NOT EXISTS "{self.schema}"')
            cur.execute(
                f"""
                CREATE TABLE IF NOT EXISTS {self._t("customers")} (
                    customer TEXT PRIMARY KEY,
                    username TEXT NOT NULL,
                    password_hash TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            cur.execute(
                f"""
                CREATE TABLE IF NOT EXISTS {self._t("notes")} (
                    id TEXT PRIMARY KEY,
                    customer TEXT NOT NULL,
                    title TEXT NOT NULL,
                    body TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            cur.execute(
                f"""
                CREATE INDEX IF NOT EXISTS idx_{self.schema}_notes_customer_updated
                    ON {self._t("notes")} (customer, updated_at DESC)
                """
            )
            cur.close()

        self._run(_init)

    def close(self):
        with self._lock:
            self._reset_conn()

    def ping(self):
        try:
            def _q(conn):
                cur = conn.cursor()
                cur.execute("SELECT 1")
                row = cur.fetchone()
                cur.close()
                return bool(row)
            return self._run(_q)
        except StoreError:
            return False

    def signup(self, customer, password, username=None, password_hash=None, created_at=None):
        slug = normalize_customer(customer)
        if not password_hash:
            validate_password(password)
        user = (username or slug).strip()[:64] or slug
        now = created_at or utc_now()
        pw_hash = password_hash or hash_password(password)

        def _q(conn):
            cur = conn.cursor()
            cur.execute(
                f"INSERT INTO {self._t('customers')} (customer, username, password_hash, created_at) "
                "VALUES (%s, %s, %s, %s)",
                (slug, user, pw_hash, now),
            )
            cur.close()

        try:
            self._run(_q)
        except ConflictError:
            raise ConflictError(f"customer {slug!r} already exists") from None
        return {"customer": slug, "username": user, "created_at": now}

    def authenticate(self, customer, password):
        slug = normalize_customer(customer)
        if not isinstance(password, str) or not password:
            return None

        def _q(conn):
            cur = conn.cursor()
            cur.execute(
                f"SELECT customer, username, password_hash, created_at FROM {self._t('customers')} "
                "WHERE customer = %s",
                (slug,),
            )
            row = cur.fetchone()
            cur.close()
            return row

        row = self._run(_q)
        if not row or not verify_password(password, row[2]):
            return None
        return {"customer": row[0], "username": row[1], "created_at": row[3]}

    def list_notes(self, customer):
        slug = normalize_customer(customer)

        def _q(conn):
            cur = conn.cursor()
            cur.execute(
                f"SELECT id, customer, title, body, created_at, updated_at "
                f"FROM {self._t('notes')} WHERE customer = %s ORDER BY updated_at DESC, id DESC",
                (slug,),
            )
            rows = cur.fetchall()
            cur.close()
            return rows

        return [
            {"id": r[0], "customer": r[1], "title": r[2], "body": r[3], "created_at": r[4], "updated_at": r[5]}
            for r in self._run(_q)
        ]

    def create_note(self, customer, title, body, note_id=None, now=None):
        slug = normalize_customer(customer)
        clean_title, clean_body = validate_note(title, body)
        nid = note_id or uuid.uuid4().hex[:12]
        ts = now or utc_now()

        def _q(conn):
            cur = conn.cursor()
            cur.execute(
                f"INSERT INTO {self._t('notes')} (id, customer, title, body, created_at, updated_at) "
                "VALUES (%s, %s, %s, %s, %s, %s)",
                (nid, slug, clean_title, clean_body, ts, ts),
            )
            cur.close()

        self._run(_q)
        return {
            "id": nid,
            "customer": slug,
            "title": clean_title,
            "body": clean_body,
            "created_at": ts,
            "updated_at": ts,
        }

    def get_note(self, customer, note_id):
        slug = normalize_customer(customer)

        def _q(conn):
            cur = conn.cursor()
            cur.execute(
                f"SELECT id, customer, title, body, created_at, updated_at "
                f"FROM {self._t('notes')} WHERE id = %s AND customer = %s",
                (note_id, slug),
            )
            row = cur.fetchone()
            cur.close()
            return row

        r = self._run(_q)
        if not r:
            return None
        return {"id": r[0], "customer": r[1], "title": r[2], "body": r[3], "created_at": r[4], "updated_at": r[5]}

    def update_note(self, customer, note_id, title, body, now=None):
        slug = normalize_customer(customer)
        clean_title, clean_body = validate_note(title, body)
        ts = now or utc_now()

        def _q(conn):
            cur = conn.cursor()
            cur.execute(
                f"UPDATE {self._t('notes')} SET title = %s, body = %s, updated_at = %s "
                "WHERE id = %s AND customer = %s "
                "RETURNING id, customer, title, body, created_at, updated_at",
                (clean_title, clean_body, ts, note_id, slug),
            )
            row = cur.fetchone()
            cur.close()
            return row

        r = self._run(_q)
        if not r:
            return None
        return {"id": r[0], "customer": r[1], "title": r[2], "body": r[3], "created_at": r[4], "updated_at": r[5]}

    def delete_note(self, customer, note_id):
        slug = normalize_customer(customer)

        def _q(conn):
            cur = conn.cursor()
            cur.execute(
                f"DELETE FROM {self._t('notes')} WHERE id = %s AND customer = %s",
                (note_id, slug),
            )
            deleted = cur.rowcount > 0
            cur.close()
            return deleted

        return self._run(_q)

    def export_all(self):
        def _q(conn):
            cur = conn.cursor()
            cur.execute(
                f"SELECT customer, username, password_hash, created_at FROM {self._t('customers')} ORDER BY customer"
            )
            customers = [
                {"customer": r[0], "username": r[1], "password_hash": r[2], "created_at": r[3]}
                for r in cur.fetchall()
            ]
            cur.execute(
                f"SELECT id, customer, title, body, created_at, updated_at FROM {self._t('notes')} ORDER BY created_at"
            )
            notes = [
                {"id": r[0], "customer": r[1], "title": r[2], "body": r[3], "created_at": r[4], "updated_at": r[5]}
                for r in cur.fetchall()
            ]
            cur.close()
            return customers, notes

        customers, notes = self._run(_q)
        return {"format": "noteapp-v1", "exported_at": utc_now(), "customers": customers, "notes": notes}

    def import_all(self, data):
        if not isinstance(data, dict) or data.get("format") not in ("noteapp-v1", "cloudnotes-v1"):
            raise ValidationError("not a noteapp-v1 backup")

        def _q(conn):
            added = {"customers": 0, "notes": 0}
            cur = conn.cursor()
            for c in data.get("customers", []):
                cur.execute(
                    f"INSERT INTO {self._t('customers')} (customer, username, password_hash, created_at) "
                    "VALUES (%s, %s, %s, %s) ON CONFLICT (customer) DO NOTHING",
                    (normalize_customer(c["customer"]), c["username"], c["password_hash"], c["created_at"]),
                )
                added["customers"] += max(cur.rowcount, 0)
            for n in data.get("notes", []):
                cur.execute(
                    f"INSERT INTO {self._t('notes')} (id, customer, title, body, created_at, updated_at) "
                    "VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (id) DO NOTHING",
                    (n["id"], normalize_customer(n["customer"]), n["title"], n["body"], n["created_at"], n["updated_at"]),
                )
                added["notes"] += max(cur.rowcount, 0)
            cur.close()
            return added

        return self._run(_q)

    def counts(self):
        def _q(conn):
            cur = conn.cursor()
            cur.execute(f"SELECT COUNT(*) FROM {self._t('customers')}")
            customers = cur.fetchone()[0]
            cur.execute(f"SELECT COUNT(*) FROM {self._t('notes')}")
            notes = cur.fetchone()[0]
            cur.close()
            return {"customers": customers, "notes": notes}

        return self._run(_q)
