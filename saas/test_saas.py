"""Unit and integration tests for CloudNotes multi-tenant SaaS and deploy wrapper."""
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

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
        self.assertEqual(saas_lint.check_saas(HERE), [])

    def test_health_and_ui(self):
        st, hdrs, body = call(f"{self.base}/health")
        self.assertEqual(st, 200)
        self.assertEqual(body["status"], "ok")
        self.assertEqual(body["version"], "v1.2.3")
        self.assertEqual(body["replica"], "saas-1")
        self.assertIsNone(hdrs.get("X-Customer"))

        st_ui, hdrs_ui, html_ui = call(f"{self.base}/")
        self.assertEqual(st_ui, 200)
        self.assertIn("CloudNotes", html_ui)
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


if __name__ == "__main__":
    unittest.main()
