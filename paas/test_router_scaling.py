import base64
import csv
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "provider"))

import autoscaler
import paas
import plot_scaling
import router
from vdc_client import ApiError


class FakeVdc:
    """In-memory stand-in for Vdc.containers / Vdc.wait."""

    def __init__(self, host_mem=1024, reserve_mb=256):
        self.host_mem = host_mem
        self.reserve_mb = reserve_mb
        self.hosts = {}
        self.containers_db = {}
        self.exec_calls = []
        self.deleted_containers = []
        self.deleted_hosts = []
        self.router_logs = ""
        self._next_host_num = 1
        self._next_campus_port = 47000
        self._next_host_port = 20000
        self.tenant_ports = []

    def api(self, method, path, body=None):
        """/tenant/ports of the cloud API: a port leads to an address and port of the tenant."""
        if method == "GET" and path == "/tenant/ports":
            return [dict(p) for p in self.tenant_ports]
        if method == "POST" and path == "/tenant/ports":
            cp = body.get("campus_port")
            if cp is None:
                cp = self._next_campus_port
                self._next_campus_port += 1
            if any(p["campus_port"] == cp for p in self.tenant_ports):
                raise ApiError(409, f"campus port {cp} is taken")
            entry = {"campus_port": cp, "protocol": body.get("protocol", "tcp"), "target": body["target"],
                     "address": body["target"], "port": body["port"], "connect": f"<lab-pc>:{cp}"}
            self.tenant_ports.append(entry)
            return dict(entry)
        if method == "DELETE" and path.startswith("/tenant/ports/"):
            cp = int(path.rsplit("/", 1)[1])
            before = len(self.tenant_ports)
            self.tenant_ports = [p for p in self.tenant_ports if p["campus_port"] != cp]
            if len(self.tenant_ports) == before:
                raise ApiError(404, f"no campus port {cp}")
            return None
        raise AssertionError(f"unexpected api call: {method} {path}")

    def _free_mb(self, hname):
        used = sum(
            c["mem_mb"] for c in self.containers_db.values()
            if c["host"] == hname and c["status"] != "error"
        )
        return self.host_mem - self.reserve_mb - used

    def _pick_or_add_host(self, mem_mb):
        ready = [
            h for h in self.hosts.values()
            if h["status"] == "ready" and self._free_mb(h["name"]) >= mem_mb
        ]
        if ready:
            return min(ready, key=lambda h: self._free_mb(h["name"]))
        n = self._next_host_num
        self._next_host_num += 1
        hname = f"ctr-test-{n}"
        self.hosts[hname] = {
            "name": hname,
            "tenant": "test",
            "ip": f"10.100.20.{10 + n}",
            "mem_mb": self.host_mem,
            "status": "ready",
        }
        return self.hosts[hname]

    def _host_out(self, h):
        ctrs = [c["name"] for c in self.containers_db.values() if c["host"] == h["name"]]
        return dict(h, free_mb=max(0, self._free_mb(h["name"])), containers=ctrs, stacks=[])

    def _container_out(self, c, include_state=False):
        out = dict(c)
        if include_state:
            h = self.hosts.get(c["host"])
            if not h or h["status"] != "ready":
                out["state"] = "unknown"
            else:
                out["state"] = c.get("_live_state", "running")
        return out

    def wait(self, job, service):
        return job

    def containers(self, method, path="", body=None):
        if method == "GET":
            if path == "/hosts":
                return [self._host_out(h) for h in self.hosts.values()]
            if path in ("", "?state=true"):
                inc = path == "?state=true"
                return [self._container_out(c, inc) for c in self.containers_db.values()]
            if path.startswith("/") and "/logs" in path:
                return {"logs": self.router_logs}
            if path.startswith("/"):
                name = path[1:]
                if name not in self.containers_db:
                    raise ApiError(404, f"no container {name}")
                return self._container_out(self.containers_db[name])

        if method == "POST":
            if path == "":
                spec = dict(body)
                mem_mb = spec.get("mem_mb", 256)
                host = self._pick_or_add_host(mem_mb)
                ports = []
                for p in spec.get("ports", []):
                    hp = self._next_host_port
                    self._next_host_port += 1
                    entry = {"port": p, "protocol": "tcp", "host_port": hp}
                    if spec.get("expose") == "ports":
                        cp = self._next_campus_port
                        self._next_campus_port += 1
                        entry["campus_port"] = cp
                        entry["connect"] = f"<lab-pc>:{cp}"
                    ports.append(entry)
                self.containers_db[spec["name"]] = {
                    "name": spec["name"],
                    "host": host["name"],
                    "image": spec["image"],
                    "command": spec.get("command", []),
                    "env": spec.get("env", {}),
                    "mem_mb": mem_mb,
                    "ports": ports,
                    "expose": spec.get("expose", "internal"),
                    "address": host["ip"],
                    "status": "running",
                }
                return {"job": f"create-{spec['name']}", "status_url": "/jobs/1"}

            if path.endswith("/exec"):
                name = path[1:-len("/exec")]
                if name not in self.containers_db:
                    raise ApiError(404, f"no container {name}")
                c = self.containers_db[name]
                h = self.hosts.get(c["host"])
                if not h or h["status"] != "ready":
                    raise ApiError(502, "host unreachable")
                self.exec_calls.append((name, body["command"]))
                return {"exit_code": 0, "output": "syntax is ok\n"}

        if method == "DELETE":
            if path.startswith("/hosts/"):
                hname = path[len("/hosts/"):]
                if hname not in self.hosts:
                    raise ApiError(404, f"no host {hname}")
                if self._host_out(self.hosts[hname])["containers"]:
                    raise ApiError(409, "host not empty")
                ip = self.hosts[hname]["ip"]
                del self.hosts[hname]
                self.deleted_hosts.append(hname)
                # like the kit: a port is removed with its guest
                self.tenant_ports = [p for p in self.tenant_ports if p["address"] != ip]
                return {"job": f"del-host-{hname}", "status_url": "/jobs/2"}
            if path.startswith("/"):
                name = path[1:]
                if name not in self.containers_db:
                    raise ApiError(404, f"no container {name}")
                del self.containers_db[name]
                self.deleted_containers.append(name)
                return {"job": f"del-{name}", "status_url": "/jobs/3"}

        raise AssertionError(f"unexpected call: {method} {path}")


class RouterAndScalingTests(unittest.TestCase):
    def test_nginx_conf_preserves_metering_and_resilience(self):
        conf = router.nginx_conf(["10.100.20.11:20000", "10.100.20.12:20001"])
        self.assertIn("log_format paas 'paas $msec $status $paas_customer';", conf)
        self.assertIn("map $upstream_http_x_customer $paas_customer", conf)
        self.assertIn("server 10.100.20.11:20000 max_fails=1 fail_timeout=5s;", conf)
        self.assertIn("server 10.100.20.12:20001 max_fails=1 fail_timeout=5s;", conf)
        self.assertIn("proxy_next_upstream error timeout invalid_header http_502 http_503 http_504;", conf)
        self.assertIn("location = /_router_health", conf)
        self.assertIn("access_log off;", conf)

    def test_deploy_spreads_replicas_across_hosts_and_scale_keeps_campus_port(self):
        vdc = FakeVdc()
        addr1 = paas.deploy(vdc, "myapp", "nginx:alpine", 1, 80)
        self.assertEqual(addr1, "<lab-pc>:47000")
        self.assertEqual(vdc.containers_db["myapp-1"]["mem_mb"], 400)
        self.assertEqual(len(vdc.hosts), 1)

        changed = paas.scale(vdc, "myapp", 3)
        self.assertTrue(changed)
        # Campus port remains 47000 because router was reloaded in place via exec
        self.assertEqual(paas.campus_address(vdc, vdc.containers_db["myapp-router"]), "<lab-pc>:47000")
        self.assertNotIn("myapp-router", vdc.deleted_containers)
        self.assertEqual(len(vdc.exec_calls), 1)

        # Decode base64 config sent in exec and confirm all 3 replicas are present
        cmd_str = vdc.exec_calls[0][1][2]
        b64 = cmd_str.split("echo ")[1].split(" | base64")[0]
        decoded = base64.b64decode(b64).decode("utf-8")
        self.assertEqual(decoded.count("max_fails=1 fail_timeout=5s;"), 3)

        # Replicas 1..3 landed on 3 separate container hosts
        replica_hosts = {vdc.containers_db[f"myapp-{i}"]["host"] for i in (1, 2, 3)}
        self.assertEqual(len(replica_hosts), 3)

    def test_scale_down_reloads_before_deleting_and_removes_empty_hosts(self):
        vdc = FakeVdc()
        paas.deploy(vdc, "myapp", "nginx:alpine", 3, 80)
        self.assertEqual(len(vdc.hosts), 3)

        call_order = []
        orig = vdc.containers

        def spy(method, path="", body=None):
            if method == "POST" and path.endswith("/exec"):
                call_order.append(("reload", path))
            elif method == "DELETE" and not path.startswith("/hosts/"):
                call_order.append(("del_ctr", path))
            elif method == "DELETE" and path.startswith("/hosts/"):
                call_order.append(("del_host", path))
            return orig(method, path, body)

        vdc.containers = spy
        changed = paas.scale(vdc, "myapp", 1, scale_down_hosts=True)
        self.assertTrue(changed)
        self.assertEqual(paas.campus_address(vdc, vdc.containers_db["myapp-router"]), "<lab-pc>:47000")
        self.assertEqual(len(vdc.hosts), 1)
        self.assertEqual(len(vdc.deleted_hosts), 2)
        self.assertEqual(call_order[0][0], "reload")
        self.assertIn("del_ctr", [c[0] for c in call_order[1:]])
        self.assertIn("del_host", [c[0] for c in call_order[1:]])

    def test_heal_moves_lost_replica_off_dead_host(self):
        vdc = FakeVdc()
        paas.deploy(vdc, "myapp", "nginx:alpine", 2, 80)
        lost_host = vdc.containers_db["myapp-2"]["host"]
        # Simulate laptop pull on host 2
        vdc.hosts[lost_host]["status"] = "error"

        res = paas.heal(vdc, "myapp", retries=0)
        self.assertEqual(res["repaired_replicas"], [2])
        self.assertFalse(res["recreated_router"])
        self.assertEqual(res["deleted_hosts"], [lost_host])
        self.assertNotIn(lost_host, vdc.hosts)
        self.assertIn("myapp-2", vdc.containers_db)
        self.assertNotEqual(vdc.containers_db["myapp-2"]["host"], lost_host)
        self.assertEqual(paas.campus_address(vdc, vdc.containers_db["myapp-router"]), "<lab-pc>:47000")

    def test_heal_recreates_router_if_router_host_was_lost(self):
        vdc = FakeVdc()
        paas.deploy(vdc, "myapp", "nginx:alpine", 2, 80)
        router_host = vdc.containers_db["myapp-router"]["host"]
        vdc.hosts[router_host]["status"] = "error"

        res = paas.heal(vdc, "myapp", retries=0)
        self.assertTrue(res["recreated_router"])
        self.assertIn("myapp-router", vdc.containers_db)
        self.assertNotEqual(vdc.containers_db["myapp-router"]["host"], router_host)
        # the URL survives the move: the same campus port now leads to the new router
        self.assertEqual(paas.campus_address(vdc, vdc.containers_db["myapp-router"]), "<lab-pc>:47000")
        self.assertEqual(len(vdc.tenant_ports), 1)

    def test_internal_app_has_no_campus_port_and_lists_internal_address(self):
        vdc = FakeVdc()
        addr = paas.deploy(vdc, "db", "store:v1", 1, 80, internal=True)
        r = vdc.containers_db["db-router"]
        self.assertEqual(r["expose"], "internal")
        self.assertEqual(addr, f"{r['address']}:{r['ports'][0]['host_port']}")
        self.assertEqual(vdc.tenant_ports, [])
        paas.scale(vdc, "db", 1)          # unchanged, still no port
        self.assertEqual(vdc.tenant_ports, [])

    def test_delete_releases_campus_port(self):
        vdc = FakeVdc()
        paas.deploy(vdc, "myapp", "nginx:alpine", 1, 80)
        self.assertEqual(len(vdc.tenant_ports), 1)
        paas.remove(vdc, "myapp")
        self.assertEqual(vdc.tenant_ports, [])

    def test_autoscaler_rps_hysteresis_and_cooldown(self):
        logs = (
            "2026-12-13T10:00:01Z paas 1000.500 200 custA\n"
            "paas 1001.000 200 -\n"
            "2026-12-13T10:00:08Z paas 1008.250 200 custB\n"
            "invalid line\n"
        )
        ts = autoscaler.parse_paas_timestamps(logs)
        self.assertEqual(ts, [1000.5, 1001.0, 1008.25])
        self.assertAlmostEqual(autoscaler.compute_rps(ts, now=1010.0, window=10.0), 0.3)
        self.assertAlmostEqual(autoscaler.compute_rps(ts, now=1010.0, window=5.0), 0.2)

        st = autoscaler.ScalerState()
        # 1st high check -> hold (up_checks=2)
        self.assertEqual(
            autoscaler.decide_action(st, 15.0, 1, 100.0, scale_up_rps=10.0, scale_down_rps=2.0, up_checks=2),
            (1, "hold"),
        )
        # 2nd high check -> scale_up to 2
        self.assertEqual(
            autoscaler.decide_action(st, 15.0, 1, 105.0, scale_up_rps=10.0, scale_down_rps=2.0, up_checks=2, cooldown_up=15.0),
            (2, "scale_up"),
        )
        # Immediate high checks during cooldown -> hold
        self.assertEqual(
            autoscaler.decide_action(st, 20.0, 2, 110.0, scale_up_rps=10.0, scale_down_rps=2.0, up_checks=1, cooldown_up=15.0),
            (2, "hold"),
        )
        # Deadband resets streaks
        self.assertEqual(
            autoscaler.decide_action(st, 5.0, 2, 115.0, scale_up_rps=10.0, scale_down_rps=2.0),
            (2, "hold"),
        )
        self.assertEqual(st.up_streak, 0)
        self.assertEqual(st.down_streak, 0)

        # Low checks -> scale_down after down_checks=2
        self.assertEqual(
            autoscaler.decide_action(st, 0.5, 2, 120.0, scale_up_rps=10.0, scale_down_rps=2.0, down_checks=2, cooldown_down=10.0),
            (2, "hold"),
        )
        self.assertEqual(
            autoscaler.decide_action(st, 0.5, 2, 125.0, scale_up_rps=10.0, scale_down_rps=2.0, down_checks=2, cooldown_down=10.0),
            (1, "scale_down"),
        )

    def test_autoscaler_step_once_and_plot_svg(self):
        vdc = FakeVdc()
        paas.deploy(vdc, "myapp", "nginx:alpine", 1, 80)
        # Inject 60 requests within last 10s -> 6.0 RPS
        vdc.router_logs = "\n".join(f"paas {1000.0 + i * 0.1:.3f} 200 custA" for i in range(60))
        st = autoscaler.ScalerState()
        r1 = autoscaler.step_once(
            vdc, "myapp", st, window=10.0, scale_up_rps=4.0, scale_down_rps=1.0,
            up_checks=2, down_checks=2, cooldown_up=5.0, cooldown_down=5.0, now=1006.0, start_time=1000.0,
        )
        self.assertEqual(r1["action"], "hold")
        self.assertEqual(r1["replicas"], 1)

        r2 = autoscaler.step_once(
            vdc, "myapp", st, window=10.0, scale_up_rps=4.0, scale_down_rps=1.0,
            up_checks=2, down_checks=2, cooldown_up=5.0, cooldown_down=5.0, now=1007.0, start_time=1000.0,
        )
        self.assertEqual(r2["action"], "scale_up")
        self.assertEqual(r2["replicas"], 2)
        self.assertEqual(r2["container_hosts"], 2)

        with tempfile.TemporaryDirectory() as tmp:
            csv_path = os.path.join(tmp, "scale.csv")
            svg_path = os.path.join(tmp, "scale.svg")
            with open(csv_path, "w", newline="", encoding="utf-8") as f:
                w = csv.DictWriter(f, fieldnames=autoscaler.CSV_FIELDS)
                w.writeheader()
                w.writerow(r1)
                w.writerow(r2)
            plot_scaling.main([csv_path, "-o", svg_path])
            with open(svg_path, encoding="utf-8") as f:
                svg = f.read()
            self.assertIn("<svg", svg)
            self.assertIn("Replicas", svg)
            self.assertIn("Container Hosts", svg)


if __name__ == "__main__":
    unittest.main()
