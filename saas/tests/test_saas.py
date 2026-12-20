"""Unit and integration tests for Note App multi-tenant SaaS and deploy wrapper."""
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
SAAS_DIR = os.path.dirname(HERE)
sys.path.insert(0, SAAS_DIR)

import app as saas_app  # noqa: E402
import deploy as saas_deploy  # noqa: E402
import lint as saas_lint  # noqa: E402
import store as saas_store  # noqa: E402


def start_ephemeral_server(ctx):
    srv, _ = saas_app.create_server(bind="127.0.0.1", port=0, ctx=ctx)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


def call(url, method="GET", body=None, token=None):
    data = None if body is None else json.dumps(body).encode("utf-8")
    headers = {}
    if data is not None:
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            raw = r.read()
            ctype = r.headers.get("Content-Type", "")
            parsed = json.loads(raw) if "application/json" in ctype else raw.decode("utf-8")
            return r.status, dict(r.headers), parsed
    except urllib.error.HTTPError as e:
        with e:
            raw = e.read().decode("utf-8")
        try:
            parsed = json.loads(raw)
        except ValueError:
            parsed = raw
        return e.code, dict(e.headers), parsed


class SaaSTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "notes.db")
        self.secret = "test-secret-key"
        self.store = saas_store.SQLiteStore(self.db_path)
        self.ctx = saas_app.AppContext(self.store, secret=self.secret, version="v1.2.3", replica="saas-1")
        self.srv, self.base = start_ephemeral_server(self.ctx)

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.store.close()
        self.tmpdir.cleanup()

    def test_lint_passes(self):
        self.assertEqual(saas_lint.check_saas(SAAS_DIR), [])

    def test_health_and_ui(self):
        st, hdrs, body = call(f"{self.base}/health")
        self.assertEqual(st, 200)
        self.assertEqual(body["status"], "ok")
        self.assertEqual(body["version"], "v1.2.3")
        self.assertEqual(body["replica"], "saas-1")
        self.assertIsNone(hdrs.get("X-Customer"))

        st_ui, hdrs_ui, html_ui = call(f"{self.base}/")
        self.assertEqual(st_ui, 200)
        self.assertIn("Note App", html_ui)
        self.assertIn("v1.2.3", html_ui)
        self.assertIsNone(hdrs_ui.get("X-Customer"))

    def test_signup_login_and_validation(self):
        st, hdrs, body = call(f"{self.base}/api/signup", "POST", {"customer": "acme", "password": "password123"})
        self.assertEqual(st, 201)
        self.assertEqual(hdrs.get("X-Customer"), "acme")
        self.assertTrue(body["token"])

        st_dup, _, _ = call(f"{self.base}/api/signup", "POST", {"customer": "acme", "password": "password123"})
        self.assertEqual(st_dup, 409)

        st_bad, _, _ = call(f"{self.base}/api/signup", "POST", {"customer": "bad space!", "password": "password123"})
        self.assertEqual(st_bad, 400)

        st_wrong, _, _ = call(f"{self.base}/api/login", "POST", {"customer": "acme", "password": "wrong"})
        self.assertEqual(st_wrong, 401)

        st_ok, hdr_ok, login_body = call(f"{self.base}/api/login", "POST", {"customer": "acme", "password": "password123"})
        self.assertEqual(st_ok, 200)
        self.assertEqual(hdr_ok.get("X-Customer"), "acme")
        self.assertTrue(login_body["token"])

    def test_notes_crud_and_x_customer(self):
        _, _, auth = call(f"{self.base}/api/signup", "POST", {"customer": "alpha", "password": "password123"})
        tok = auth["token"]

        st_c, hdr_c, note = call(
            f"{self.base}/api/notes", "POST", {"title": "First", "body": "Hello alpha"}, token=tok
        )
        self.assertEqual(st_c, 201)
        self.assertEqual(hdr_c.get("X-Customer"), "alpha")
        nid = note["id"]

        st_l, hdr_l, listed = call(f"{self.base}/api/notes", token=tok)
        self.assertEqual(st_l, 200)
        self.assertEqual(hdr_l.get("X-Customer"), "alpha")
        self.assertEqual(len(listed["notes"]), 1)

        st_u, hdr_u, updated = call(
            f"{self.base}/api/notes/{nid}", "PUT", {"title": "First Edited", "body": "Updated"}, token=tok
        )
        self.assertEqual(st_u, 200)
        self.assertEqual(hdr_u.get("X-Customer"), "alpha")
        self.assertEqual(updated["title"], "First Edited")

        st_d, hdr_d, _ = call(f"{self.base}/api/notes/{nid}", "DELETE", token=tok)
        self.assertEqual(st_d, 200)
        self.assertEqual(hdr_d.get("X-Customer"), "alpha")

        st_g, _, _ = call(f"{self.base}/api/notes/{nid}", token=tok)
        self.assertEqual(st_g, 404)

    def test_multi_tenant_isolation(self):
        _, _, a = call(f"{self.base}/api/signup", "POST", {"customer": "cust-a", "password": "password123"})
        _, _, b = call(f"{self.base}/api/signup", "POST", {"customer": "cust-b", "password": "password123"})
        tok_a, tok_b = a["token"], b["token"]

        _, _, note_a = call(f"{self.base}/api/notes", "POST", {"title": "A Secret", "body": "top secret"}, token=tok_a)
        _, _, note_b = call(f"{self.base}/api/notes", "POST", {"title": "B Note", "body": "beta only"}, token=tok_b)

        _, _, list_a = call(f"{self.base}/api/notes", token=tok_a)
        _, _, list_b = call(f"{self.base}/api/notes", token=tok_b)
        self.assertEqual([n["id"] for n in list_a["notes"]], [note_a["id"]])
        self.assertEqual([n["id"] for n in list_b["notes"]], [note_b["id"]])

        # Cross-tenant access must return 404 and leave A's note untouched
        for method in ("GET", "PUT", "DELETE"):
            body = {"title": "Hacked", "body": "x"} if method == "PUT" else None
            st_x, hdr_x, _ = call(f"{self.base}/api/notes/{note_a['id']}", method, body=body, token=tok_b)
            self.assertEqual(st_x, 404)
            self.assertEqual(hdr_x.get("X-Customer"), "cust-b")

        st_check, _, got_a = call(f"{self.base}/api/notes/{note_a['id']}", token=tok_a)
        self.assertEqual(st_check, 200)
        self.assertEqual(got_a["title"], "A Secret")

    def test_multi_replica_shared_store_and_failover(self):
        store_srv, store_url = start_ephemeral_server(
            saas_app.AppContext(self.store, secret=self.secret, version="store", replica="store-1", role="store")
        )
        r1_ctx = saas_app.AppContext(
            saas_store.RemoteStore(store_url, self.secret), secret=self.secret, version="v1", replica="saas-1"
        )
        r2_ctx = saas_app.AppContext(
            saas_store.RemoteStore(store_url, self.secret), secret=self.secret, version="v1", replica="saas-2"
        )
        r1_srv, r1_url = start_ephemeral_server(r1_ctx)
        r2_srv, r2_url = start_ephemeral_server(r2_ctx)
        try:
            st, _, auth = call(f"{r1_url}/api/signup", "POST", {"customer": "sharedcust", "password": "password123"})
            self.assertEqual(st, 201)
            tok = auth["token"]
            _, _, created = call(f"{r1_url}/api/notes", "POST", {"title": "On R1", "body": "survives pull"}, token=tok)

            # Read from replica-2
            st_r2, hdr_r2, listed = call(f"{r2_url}/api/notes", token=tok)
            self.assertEqual(st_r2, 200)
            self.assertEqual(hdr_r2.get("X-Replica"), "saas-2")
            self.assertEqual(len(listed["notes"]), 1)
            self.assertEqual(listed["notes"][0]["id"], created["id"])

            # Simulate replica-1 loss
            r1_srv.shutdown()
            r1_srv.server_close()

            st_after, _, got = call(f"{r2_url}/api/notes/{created['id']}", token=tok)
            self.assertEqual(st_after, 200)
            self.assertEqual(got["body"], "survives pull")
        finally:
            try:
                r1_srv.shutdown()
                r1_srv.server_close()
            except Exception:
                pass
            r2_srv.shutdown()
            r2_srv.server_close()
            store_srv.shutdown()
            store_srv.server_close()

    def test_two_store_copies_survive_losing_one(self):
        """the laptop with one store copy is pulled: the app keeps working on the other copy, and the
        copy recreated elsewhere (empty) copies everything back from its peer"""
        db_a = saas_store.SQLiteStore(os.path.join(self.tmpdir.name, "a.db"))
        db_b = saas_store.SQLiteStore(os.path.join(self.tmpdir.name, "b.db"))
        db_c = saas_store.SQLiteStore(os.path.join(self.tmpdir.name, "c.db"))
        a_srv, a_url = start_ephemeral_server(saas_app.AppContext(db_a, secret=self.secret, replica="db-a", role="store"))
        b_srv, b_url = start_ephemeral_server(saas_app.AppContext(db_b, secret=self.secret, replica="db-b", role="store"))
        app_ctx = saas_app.AppContext(
            saas_store.ReplicatedStore([saas_store.RemoteStore(a_url, self.secret, timeout=2),
                                        saas_store.RemoteStore(b_url, self.secret, timeout=2)]),
            secret=self.secret, version="v1", replica="saas-1")
        app_srv, app_url = start_ephemeral_server(app_ctx)
        c_srv = None
        try:
            st, _, auth = call(f"{app_url}/api/signup", "POST", {"customer": "acme", "password": "password123"})
            self.assertEqual(st, 201)
            tok = auth["token"]
            _, _, n1 = call(f"{app_url}/api/notes", "POST", {"title": "first", "body": "on both copies"}, token=tok)
            _, _, h = call(f"{app_url}/health")
            self.assertEqual(h["store_copies"], "2/2")
            # identical rows on both copies (same id, same password hash)
            self.assertEqual(db_a.export_all()["notes"], db_b.export_all()["notes"])
            self.assertEqual(db_a.export_all()["customers"], db_b.export_all()["customers"])

            a_srv.shutdown(); a_srv.server_close()                 # laptop with copy A pulled
            st, _, h = call(f"{app_url}/health")
            self.assertEqual((st, h["status"], h["store_copies"]), (200, "ok", "1/2"))
            st, _, login = call(f"{app_url}/api/login", "POST", {"customer": "acme", "password": "password123"})
            self.assertEqual(st, 200)
            st, _, n2 = call(f"{app_url}/api/notes", "POST", {"title": "second", "body": "while A is gone"}, token=tok)
            self.assertEqual(st, 201)
            st, _, listed = call(f"{app_url}/api/notes", token=tok)
            self.assertEqual({n["id"] for n in listed["notes"]}, {n1["id"], n2["id"]})

            # heal recreates copy A elsewhere, empty, with the other copy as its peer: it copies everything
            saas_app.bootstrap_from_peer(db_c, b_url, self.secret, wait_s=5, interval=0.2)
            self.assertEqual(db_c.counts(), {"customers": 1, "notes": 2})
            self.assertEqual(db_c.export_all()["notes"], db_b.export_all()["notes"])
            self.assertIsNotNone(db_c.authenticate("acme", "password123"))
            # a copy that already has data is left alone
            saas_app.bootstrap_from_peer(db_b, b_url, self.secret, wait_s=1)
            self.assertEqual(db_b.counts(), {"customers": 1, "notes": 2})
        finally:
            for srv in (app_srv, b_srv, c_srv):
                if srv:
                    srv.shutdown(); srv.server_close()
            for db in (db_a, db_b, db_c):
                db.close()

    def test_prober_survives_a_bad_answer_and_brings_the_copy_back(self):
        """drill 6: one garbage answer from a busy copy killed the prober thread, so that copy stayed
        "down" (store_copies 1/2) for good although it answered again"""
        import http.client

        class Flaky(saas_store.SQLiteStore):
            calls = 0

            def ping(self, timeout=None):
                Flaky.calls += 1
                if Flaky.calls <= 2:
                    raise http.client.BadStatusLine("garbage")     # not a StoreUnavailableError
                return True
        a = saas_store.SQLiteStore(os.path.join(self.tmpdir.name, "a.db"))
        b = Flaky(os.path.join(self.tmpdir.name, "b.db"))
        rs = saas_store.ReplicatedStore([a, b])
        rs.PROBE_EVERY = 0.05
        try:
            rs._mark(1, False)                          # copy b failed a request
            deadline = __import__("time").time() + 3
            while rs._down[1] and __import__("time").time() < deadline:
                __import__("time").sleep(0.05)
            self.assertFalse(rs._down[1], "the prober died on the bad answer")
            self.assertEqual(rs.healthy(), 2)
        finally:
            a.close(); b.close()

    def test_replicated_store_with_an_older_copy_keeps_ids_identical(self):
        """an older store image ignores the id it is given: the other copies take the id it chose"""
        class OldStore(saas_store.SQLiteStore):
            def create_note(self, customer, title, body, note_id=None, now=None):
                return super().create_note(customer, title, body)          # picks its own id and time
        old = OldStore(os.path.join(self.tmpdir.name, "old.db"))
        new = saas_store.SQLiteStore(os.path.join(self.tmpdir.name, "new.db"))
        try:
            rs = saas_store.ReplicatedStore([old, new])
            rs.signup("mixed", "password123")
            n = rs.create_note("mixed", "t", "b")
            self.assertEqual(old.export_all()["notes"], new.export_all()["notes"])
            self.assertEqual(new.get_note("mixed", n["id"])["id"], n["id"])
        finally:
            old.close(); new.close()

    def test_backup_restore_through_app_admin_routes(self):
        store_srv, store_url = start_ephemeral_server(
            saas_app.AppContext(self.store, secret=self.secret, version="store", replica="store-1", role="store")
        )
        app_ctx = saas_app.AppContext(saas_store.RemoteStore(store_url, self.secret), secret=self.secret, replica="saas-1")
        app_srv, app_url = start_ephemeral_server(app_ctx)
        try:
            st, _, health = call(f"{app_url}/health")
            self.assertEqual(health["store"], "shared")
            _, _, auth = call(f"{app_url}/api/signup", "POST", {"customer": "bkcust", "password": "password123"})
            call(f"{app_url}/api/notes", "POST", {"title": "kept", "body": "in backup"}, token=auth["token"])

            req = urllib.request.Request(f"{app_url}/admin/export")
            with self.assertRaises(urllib.error.HTTPError) as no_key:
                urllib.request.urlopen(req, timeout=5)
            self.assertEqual(no_key.exception.code, 401)
            no_key.exception.close()

            req = urllib.request.Request(f"{app_url}/admin/export", headers={"X-Store-Key": self.secret})
            with urllib.request.urlopen(req, timeout=5) as r:
                dump = json.loads(r.read())
            self.assertEqual([c["customer"] for c in dump["customers"]], ["bkcust"])
            self.assertEqual(len(dump["notes"]), 1)

            # a fresh, empty store (the store moved to a new host) gets the backup back
            fresh = saas_store.SQLiteStore(os.path.join(self.tmpdir.name, "fresh.db"))
            added = fresh.import_all(dump)
            self.assertEqual(added, {"customers": 1, "notes": 1})
            self.assertEqual(fresh.import_all(dump), {"customers": 0, "notes": 0})   # idempotent
            self.assertIsNotNone(fresh.authenticate("bkcust", "password123"))
            fresh.close()
        finally:
            app_srv.shutdown()
            app_srv.server_close()
            store_srv.shutdown()
            store_srv.server_close()

    def test_paas_list_parsing(self):
        listing = ("saas\treplicas=2\trouter=running\taddress=<lab-pc>:47001\tinternal=10.1.2.3:20001\n"
                   "saasdb\treplicas=1\trouter=running\taddress=-\tinternal=10.1.2.4:20002\n")
        self.assertEqual(saas_deploy.parse_campus_url(listing, "saas"), "http://<lab-pc>:47001")

    def test_deploy_smoke_and_name_validation(self):
        saas_deploy.validate_app_name("saas")
        saas_deploy.validate_app_name("saasstaging")
        with self.assertRaises(saas_deploy.DeployError):
            saas_deploy.validate_app_name("saas-staging")
        res = saas_deploy.smoke_test(self.base, e2e_isolation=True, timeout=10)
        self.assertEqual(res["isolation"], "404 verified")

    def test_postgres_dsn_parsing_and_schema_validation(self):
        sample_dsn = "postgresql" + "://user.proj:" + "s3cr%40t@aws-0-eu-central-1.pooler.supabase.com:5432/postgres"
        kw = saas_store.parse_postgres_dsn(sample_dsn)
        self.assertEqual(kw["host"], "aws-0-eu-central-1.pooler.supabase.com")
        self.assertEqual(kw["port"], 5432)
        self.assertEqual(kw["user"], "user.proj")
        self.assertEqual(kw["password"], "s3cr@t")
        self.assertEqual(kw["database"], "postgres")
        self.assertIn("ssl_context", kw)

        with self.assertRaises(saas_store.ValidationError):
            saas_store.parse_postgres_dsn("mysql://host/db")
        with self.assertRaises(saas_store.ValidationError):
            saas_store.PostgresStore(sample_dsn, schema="bad-schema!")

    def test_postgres_store_crud_isolation_and_reconnect(self):
        """Exercise PostgresStore with a lightweight in-memory fake DB-API driver."""
        state = {"customers": {}, "notes": {}, "connects": 0, "fail_once": False}

        class FakeCursor:
            def __init__(self):
                self._rows = []
                self.rowcount = 0

            def execute(self, sql, params=()):
                if state["fail_once"]:
                    state["fail_once"] = False
                    raise OSError("pooler closed idle connection")
                q = " ".join(sql.split())
                if q == "SELECT 1":
                    self._rows = [(1,)]
                elif q.startswith(("CREATE SCHEMA", "CREATE TABLE", "CREATE INDEX")):
                    self._rows = []
                elif q.startswith("INSERT INTO") and "customers" in q:
                    cust, user, pwh, created = params
                    if cust in state["customers"]:
                        if "ON CONFLICT" in q:
                            self.rowcount = 0
                            return
                        raise RuntimeError({"C": "23505", "M": "duplicate key"})
                    state["customers"][cust] = (cust, user, pwh, created)
                    self.rowcount = 1
                elif q.startswith("SELECT customer, username, password_hash, created_at FROM"):
                    if "WHERE customer" in q:
                        row = state["customers"].get(params[0])
                        self._rows = [row] if row else []
                    else:
                        self._rows = sorted(state["customers"].values(), key=lambda r: r[0])
                elif q.startswith("INSERT INTO") and "notes" in q:
                    nid, cust, title, body, created, updated = params
                    if nid in state["notes"] and "ON CONFLICT" in q:
                        self.rowcount = 0
                        return
                    state["notes"][nid] = (nid, cust, title, body, created, updated)
                    self.rowcount = 1
                elif q.startswith("SELECT id, customer, title, body, created_at, updated_at FROM"):
                    if "WHERE id = %s AND customer = %s" in q:
                        row = state["notes"].get(params[0])
                        self._rows = [row] if (row and row[1] == params[1]) else []
                    elif "WHERE customer = %s" in q:
                        self._rows = [r for r in state["notes"].values() if r[1] == params[0]]
                    else:
                        self._rows = list(state["notes"].values())
                elif q.startswith("UPDATE"):
                    title, body, now, nid, cust = params
                    row = state["notes"].get(nid)
                    if row and row[1] == cust:
                        updated = (nid, cust, title, body, row[4], now)
                        state["notes"][nid] = updated
                        self._rows = [updated]
                    else:
                        self._rows = []
                elif q.startswith("DELETE FROM"):
                    nid, cust = params
                    row = state["notes"].get(nid)
                    if row and row[1] == cust:
                        del state["notes"][nid]
                        self.rowcount = 1
                    else:
                        self.rowcount = 0
                elif q.startswith("SELECT COUNT(*)"):
                    self._rows = [(len(state["customers"]) if "customers" in q else len(state["notes"]),)]

            def fetchone(self):
                return self._rows[0] if self._rows else None

            def fetchall(self):
                return list(self._rows)

            def close(self):
                pass

        class FakeConn:
            autocommit = False

            def cursor(self):
                return FakeCursor()

            def commit(self):
                pass

            def rollback(self):
                pass

            def close(self):
                pass

        def fake_connect(**_kw):
            state["connects"] += 1
            return FakeConn()

        sample_dsn = "postgresql" + "://u:" + "p@db.example.com:5432/postgres"
        pg = saas_store.PostgresStore(sample_dsn, schema="staging", connector=fake_connect)
        try:
            self.assertTrue(pg.ping())
            pg.signup("alice", "secret123")
            with self.assertRaises(saas_store.ConflictError):
                pg.signup("alice", "secret123")
            pg.signup("bob", "secret123")
            self.assertIsNotNone(pg.authenticate("alice", "secret123"))
            self.assertIsNone(pg.authenticate("alice", "wrong"))

            note = pg.create_note("alice", "Title", "Body")
            state["fail_once"] = True
            self.assertEqual(pg.get_note("alice", note["id"])["title"], "Title")
            self.assertGreaterEqual(state["connects"], 2)

            self.assertIsNone(pg.get_note("bob", note["id"]))
            self.assertIsNone(pg.update_note("bob", note["id"], "X", "Y"))
            self.assertFalse(pg.delete_note("bob", note["id"]))

            updated = pg.update_note("alice", note["id"], "New", "Body2")
            self.assertEqual(updated["title"], "New")
            self.assertEqual(pg.counts(), {"customers": 2, "notes": 1})
            dump = pg.export_all()
            self.assertEqual(dump["format"], "noteapp-v1")
            self.assertEqual(pg.import_all(dump), {"customers": 0, "notes": 0})
            self.assertTrue(pg.delete_note("alice", note["id"]))
        finally:
            pg.close()

    def test_lint_blocks_hardcoded_postgres_credentials(self):
        with tempfile.TemporaryDirectory() as d:
            for fname in saas_lint.REQUIRED_FILES:
                with open(os.path.join(d, fname), "w", encoding="utf-8") as f:
                    f.write("# placeholder\n")
            with open(os.path.join(d, "app.py"), "w", encoding="utf-8") as f:
                f.write("DSN = 'postgresql" + "://admin:" + "leakedpass@host:5432/db'\n")
            errs = saas_lint.check_saas(d)
            self.assertTrue(any("hardcoded database credentials" in e for e in errs))


if __name__ == "__main__":
    unittest.main()
