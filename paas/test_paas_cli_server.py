"""Unit tests for PaaS CLI (rolling updates, logs, env, thin-client mode), HTTP API server, and IaC helpers."""
import contextlib
import io
import json
import os
import sys
import threading
import unittest
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "iac"))
sys.path.insert(0, os.path.join(HERE, "..", "provider"))

import ensure_port  # noqa: E402
import paas  # noqa: E402
import post_plan  # noqa: E402
import server  # noqa: E402
from test_router_scaling import FakeVdc  # noqa: E402


class ExtendedFakeVdc(FakeVdc):
    """Extends FakeVdc with container logs, env preservation, and /tenant/ports support."""

    def __init__(self):
        super().__init__()
        self.logs_by_container = {}
        self.tenant_ports = []
        self.events = []

    def api(self, method, path, body=None):
        if method == "GET" and path == "/tenant/ports":
            return list(self.tenant_ports)
        if method == "POST" and path == "/tenant/ports":
            campus_port = 47050 + len(self.tenant_ports)
            entry = {
                "target": body["target"],
                "port": body["port"],
                "protocol": body.get("protocol", "tcp"),
                "campus_port": campus_port,
                "connect": f"10.0.0.1:{campus_port}",
            }
            self.tenant_ports.append(entry)
            return entry
        raise AssertionError(f"Unhandled api call: {method} {path}")

    def containers(self, method, path="", body=None):
        if method == "POST" and path == "":
            self.events.append(("create", body["name"], body.get("image"), dict(body.get("env") or {})))
            res = super().containers(method, path, body)
            self.logs_by_container.setdefault(body["name"], f"started {body['name']} ({body['image']})\n")
            return res
        if method == "DELETE" and path.startswith("/") and not path.startswith("/hosts/"):
            name = path.lstrip("/")
            self.events.append(("delete", name))
            return super().containers(method, path, body)
        if method == "POST" and path.endswith("/exec"):
            name = path.lstrip("/").split("/")[0]
            self.events.append(("reload", name))
            return super().containers(method, path, body)
        if method == "GET" and "/logs" in path:
            name = path.lstrip("/").split("/")[0]
            if name not in self.containers_db:
                from vdc_client import ApiError
                raise ApiError(404, f"no container {name}")
            if name.endswith("-router"):
                return {"logs": self.router_logs or "paas 1000.000 200 -\n"}
            return {"logs": self.logs_by_container.get(name, "")}
        return super().containers(method, path, body)


class PaaSCliAndServerTests(unittest.TestCase):
    def test_deploy_rolling_update_replaces_replicas_one_by_one_without_losing_router_port(self):
        vdc = ExtendedFakeVdc()
        addr1 = paas.deploy(vdc, "web", "app:v1", replicas=2, port=80, env={"MODE": "v1"})
        vdc.events.clear()

        addr2 = paas.deploy(vdc, "web", "app:v2", replicas=2, port=80)
        self.assertEqual(addr1, addr2)
        self.assertEqual(vdc.containers_db["web-1"]["image"], "app:v2")
        self.assertEqual(vdc.containers_db["web-2"]["image"], "app:v2")
        self.assertEqual(vdc.containers_db["web-1"]["env"], {"MODE": "v1"})

        idx_create_1 = next(i for i, e in enumerate(vdc.events) if e[:2] == ("create", "web-1"))
        idx_delete_2 = next(i for i, e in enumerate(vdc.events) if e[:2] == ("delete", "web-2"))
        self.assertLess(idx_create_1, idx_delete_2)
        self.assertNotIn(("delete", "web-router"), vdc.events)

    def test_logs_replicas_single_and_router(self):
        vdc = ExtendedFakeVdc()
        paas.deploy(vdc, "demo", "app:v1", replicas=2, port=80)
        vdc.logs_by_container["demo-1"] = "line-a\n"
        vdc.logs_by_container["demo-2"] = "line-b\n"
        vdc.router_logs = "paas 1700000000.100 200 custA\n"

        all_logs = paas.logs(vdc, "demo", tail=50)
        self.assertEqual(all_logs, {"demo-1": "line-a\n", "demo-2": "line-b\n"})

        one = paas.logs(vdc, "demo", tail=50, replica=2)
        self.assertEqual(one, {"demo-2": "line-b\n"})

        rlog = paas.logs(vdc, "demo", tail=50, router=True)
        self.assertEqual(rlog, {"demo-router": "paas 1700000000.100 200 custA\n"})

    def test_env_view_set_unset_and_idempotence(self):
        vdc = ExtendedFakeVdc()
        paas.deploy(vdc, "api", "app:v1", replicas=2, port=80, env={"A": "1"})
        self.assertEqual(paas.get_env(vdc, "api"), {"A": "1"})

        new_env, changed = paas.set_env(vdc, "api", updates={"B": "2"})
        self.assertTrue(changed)
        self.assertEqual(new_env, {"A": "1", "B": "2"})
        self.assertEqual(vdc.containers_db["api-1"]["env"], {"A": "1", "B": "2"})
        self.assertEqual(vdc.containers_db["api-2"]["env"], {"A": "1", "B": "2"})

        _, changed_again = paas.set_env(vdc, "api", updates={"B": "2"})
        self.assertFalse(changed_again)

        after_unset, changed_unset = paas.set_env(vdc, "api", unset=["A"])
        self.assertTrue(changed_unset)
        self.assertEqual(after_unset, {"B": "2"})

    def test_http_server_auth_and_thin_client_end_to_end(self):
        vdc = ExtendedFakeVdc()
        srv = server.make_server(bind="127.0.0.1", port=0, vdc_factory=lambda: vdc, token="s3cr3t")
        port = srv.server_address[1]
        base = f"http://127.0.0.1:{port}"
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        try:
            with urllib.request.urlopen(f"{base}/health", timeout=5) as r:
                self.assertEqual(r.status, 200)
                self.assertEqual(json.loads(r.read())["status"], "ok")

            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(f"{base}/apps", timeout=5)
            self.assertEqual(ctx.exception.code, 401)

            def run_cli(*argv):
                buf = io.StringIO()
                err = io.StringIO()
                with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(err):
                    rc = paas.main(["--paas-url", base, "--paas-token", "s3cr3t", *argv])
                return rc, buf.getvalue(), err.getvalue()

            rc, out, err = run_cli("deploy", "notes", "cloudnotes:v1", "--replicas", "2", "--port", "80", "--env", "K=V")
            self.assertEqual(rc, 0, err)
            self.assertIn("notes: 2 replicas", out)

            rc, out, err = run_cli("list")
            self.assertEqual(rc, 0, err)
            self.assertIn("notes\treplicas=2", out)

            rc, out, err = run_cli("env", "notes", "FOO=bar")
            self.assertEqual(rc, 0, err)
            self.assertIn("FOO=bar", out)
            self.assertIn("K=V", out)

            rc, out, err = run_cli("logs", "notes", "--tail", "10")
            self.assertEqual(rc, 0, err)
            self.assertIn("==> notes-1 <==", out)
            self.assertIn("started notes-1", out)

            rc, out, err = run_cli("scale", "notes", "1")
            self.assertEqual(rc, 0, err)
            self.assertIn("notes: 1 replicas", out)

            rc, out, err = run_cli("delete", "notes")
            self.assertEqual(rc, 0, err)
            self.assertIn("notes: deleted", out)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_ensure_port_idempotence_and_check_mode(self):
        vdc = ExtendedFakeVdc()
        dry = ensure_port.ensure_port(vdc, "paasctrl", 8095, check=True)
        self.assertTrue(dry["changed"])
        self.assertEqual(vdc.tenant_ports, [])

        first = ensure_port.ensure_port(vdc, "paasctrl", 8095, check=False)
        self.assertTrue(first["changed"])
        self.assertEqual(first["campus_port"], 47050)

        second = ensure_port.ensure_port(vdc, "paasctrl", 8095, check=False)
        self.assertFalse(second["changed"])
        self.assertEqual(second["campus_port"], 47050)

    def test_post_plan_masks_host_and_strips_ansi(self):
        raw_vdc = "\x1b[32mno changes: the tenant matches the file\x1b[0m\n"
        raw_ans = "PaaS API campus address: http://198.51.100.10:47000\n"
        md = post_plan.format_markdown(raw_vdc, raw_ans, api_url="http://198.51.100.10:36100")
        self.assertNotIn("\x1b[", md)
        self.assertNotIn("198.51.100.10", md)
        self.assertIn("http://<lab-pc>:47000", md)
        self.assertIn("no changes: the tenant matches the file", md)


if __name__ == "__main__":
    unittest.main()
