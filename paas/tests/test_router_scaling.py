import base64
import csv
import os
import sys
import tempfile
import unittest

PAAS_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PAAS_DIR)
sys.path.insert(0, os.path.join(PAAS_DIR, "..", "provider"))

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
        self.max_hosts = None                # like a cluster with no spoke left for a new container host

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

    def pull(self, hname):
        """a laptop pulled: the service still lists the host as ready, but cannot reach it"""
        self.hosts[hname]["_unreachable"] = True

    def _pick_or_add_host(self, mem_mb):
        ready = [
            h for h in self.hosts.values()
            if h["status"] == "ready" and self._free_mb(h["name"]) >= mem_mb
        ]
        if ready:
            return min(ready, key=lambda h: self._free_mb(h["name"]))
        if self.max_hosts is not None and len(self.hosts) >= self.max_hosts:
            return None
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
            if not h or h["status"] != "ready" or h.get("_unreachable"):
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
                if spec["name"] in self.containers_db:
                    raise ApiError(409, f"{spec['name']} exists")
                host = self._pick_or_add_host(mem_mb)
                if host is None:                 # the real service keeps the failed record (status error)
                    self.containers_db[spec["name"]] = {"name": spec["name"], "host": None, "image": spec["image"],
                                                        "command": [], "env": {}, "mem_mb": mem_mb, "ports": [],
                                                        "expose": "internal", "address": None, "status": "error"}
                    raise ApiError(409, "placement policy: no node fits")
                if host.get("_unreachable"):
                    raise ApiError(409, f"job failed: {host['name']} did not answer SSH")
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
                if not h or h["status"] != "ready" or h.get("_unreachable"):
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

    def test_internal_app_has_no_router_and_no_campus_port(self):
        vdc = FakeVdc()
        addr = paas.deploy(vdc, "db", "store:v1", 1, 80, internal=True)
        self.assertNotIn("db-router", vdc.containers_db)
        r = vdc.containers_db["db-1"]
        self.assertEqual(r["env"]["PAAS_INTERNAL"], "1")
        self.assertEqual(addr, f"{r['address']}:{r['ports'][0]['host_port']}")
        self.assertEqual(vdc.tenant_ports, [])
        paas.set_env(vdc, "db", updates={"K": "v"})      # rolling update: still no router, no port
        self.assertNotIn("db-router", vdc.containers_db)
        self.assertEqual(vdc.tenant_ports, [])
        with self.assertRaises(paas.AppError):
            paas.deploy(vdc, "db2", "store:v1", 2, 80, internal=True)

    def test_link_points_app_at_internal_app(self):
        vdc = FakeVdc()
        db_addr = paas.deploy(vdc, "db", "store:v1", 1, 80, internal=True, mem_mb=200)
        paas.deploy(vdc, "web", "app:v1", 2, 80, links={"STORE_URL": "db"})
        env = vdc.containers_db["web-1"]["env"]
        self.assertEqual(env["STORE_URL"], f"http://{db_addr}")
        self.assertEqual(env["PAAS_LINKS"], "STORE_URL=db")
        self.assertEqual(paas.resolve_links(vdc), {})               # nothing changed
        with self.assertRaises(paas.AppError):
            paas.deploy(vdc, "other", "app:v1", 1, 80, links={"X": "nope"})

    def test_list_and_links_tolerate_a_container_still_creating(self):
        vdc = FakeVdc()
        paas.deploy(vdc, "db", "store:v1", 1, 80, internal=True, mem_mb=200)
        vdc.containers_db["db-1"]["ports"] = [{"port": 80, "protocol": "tcp"}]   # creating: no host port yet
        self.assertIsNone(paas.app_internal_address(paas.app_containers(vdc, "db")))
        self.assertEqual(paas.resolve_links(vdc), {})
        out = __import__("io").StringIO()
        with __import__("contextlib").redirect_stdout(out):
            self.assertEqual(paas.main(["list"], vdc=vdc), 0)
        self.assertIn("db\treplicas=1", out.getvalue())

    def test_heal_after_pull_recovers_every_app_on_the_lost_host(self):
        """yesterday's drill: one host carried the app's router and the store; heal must not place new
        containers on the lost host (the service still calls it ready), must keep the campus port and
        re-point the app at the moved store."""
        vdc = FakeVdc()
        paas.deploy(vdc, "web", "app:v1", 2, 80)                    # web-1, web-2 on two hosts, router
        lost = vdc.containers_db["web-router"]["host"]
        paas.deploy(vdc, "db", "store:v1", 1, 80, internal=True, mem_mb=200)
        vdc.containers_db["db-1"]["host"] = lost                    # the store sits on the same host
        vdc.containers_db["db-1"]["address"] = vdc.hosts[lost]["ip"]
        paas.set_env(vdc, "web", updates={"PAAS_LINKS": "STORE_URL=db"})
        paas.resolve_links(vdc)
        port_before = paas.campus_address(vdc, vdc.containers_db["web-router"])
        vdc.pull(lost)

        res = paas.heal(vdc, "web", retries=0)
        self.assertIn(lost, res["deleted_hosts"])
        self.assertNotIn(lost, vdc.hosts)
        self.assertIn("db", res["also_healed"])
        for name, c in vdc.containers_db.items():
            self.assertNotEqual(c["host"], lost, name)
        self.assertEqual(paas.campus_address(vdc, vdc.containers_db["web-router"]), port_before)
        db = vdc.containers_db["db-1"]
        self.assertEqual(vdc.containers_db["web-1"]["env"]["STORE_URL"],
                         f"http://{db['address']}:{db['ports'][0]['host_port']}")

    def test_heal_without_room_runs_degraded_and_clears_failed_records(self):
        """today's drill: the pulled laptop held the router and one replica, and no spoke had room for a
        new container host. heal must still bring the app back (router in front of the surviving replica)
        and clear the failed create record, so the next heal is not stuck on '409 exists'."""
        vdc = FakeVdc()
        paas.deploy(vdc, "web", "app:v1", 2, 80)
        lost = vdc.containers_db["web-router"]["host"]
        survivor = next(n for n, c in vdc.containers_db.items()
                        if n.startswith("web-") and n != "web-router" and c["host"] != lost)
        port_before = paas.campus_address(vdc, vdc.containers_db["web-router"])
        vdc.pull(lost)
        vdc.max_hosts = len(vdc.hosts) - 1      # the lost host goes; no room for a replacement

        res = paas.heal(vdc, "web", retries=0)
        self.assertTrue(res["recreated_router"])
        self.assertEqual(len(res.get("unplaced", [])), 1)
        router = vdc.containers_db["web-router"]
        self.assertNotEqual(router["host"], lost)
        self.assertEqual(paas.campus_address(vdc, router), port_before)
        self.assertIn(survivor, vdc.containers_db)
        self.assertFalse([n for n, c in vdc.containers_db.items() if c["status"] == "error"])

        vdc.max_hosts = None                    # room again (the laptop is back): a plain scale restores it
        paas.scale(vdc, "web", 2)
        self.assertEqual(len(paas.app_containers(vdc, "web")["replicas"]), 2)

    def test_failed_create_record_does_not_break_list(self):
        """a create that failed (no host) left a record without host_port: list and deploy must still work"""
        vdc = FakeVdc()
        paas.deploy(vdc, "db", "store:v1", 1, 80, internal=True)
        vdc.containers_db["db2-1"] = {"name": "db2-1", "host": None, "image": "store:v1", "command": [], "env": {},
                                      "mem_mb": 400, "ports": [{"port": 80, "protocol": "tcp"}],
                                      "expose": "internal", "address": None, "status": "error"}
        listed = paas.apps(vdc)
        self.assertNotIn("db2", listed)
        self.assertIn("db", listed)
        paas.heal(vdc, "db", retries=0)                     # heal clears the failed record
        self.assertNotIn("db2-1", vdc.containers_db)

    def test_start_link_follows_peer_on_heal_but_never_rolls_a_store(self):
        """two store copies point at each other with start links: when one copy's laptop is pulled, heal
        recreates it with its peer's current address, and the surviving copy is not rolled (that would
        start it empty)"""
        vdc = FakeVdc()
        paas.deploy(vdc, "dba", "store:v1", 1, 80, internal=True, mem_mb=400)
        paas.deploy(vdc, "dbb", "store:v1", 1, 80, internal=True, mem_mb=400, start_links={"PEER": "dba"})
        a_addr = paas.app_internal_address(paas.app_containers(vdc, "dba"))
        self.assertEqual(vdc.containers_db["dbb-1"]["env"]["PEER"], f"http://{a_addr}")
        self.assertNotEqual(vdc.containers_db["dba-1"]["host"], vdc.containers_db["dbb-1"]["host"])
        # dba is recreated elsewhere (its laptop was pulled earlier): its address changes
        lost_a = vdc.containers_db["dba-1"]["host"]
        vdc.pull(lost_a)
        paas.heal(vdc, "dba", retries=0)
        new_a = paas.app_internal_address(paas.app_containers(vdc, "dba"))
        self.assertNotEqual(new_a, a_addr)
        # the running copy dbb is NOT rolled for its start link (resolve_links ignores start links)
        self.assertEqual(vdc.containers_db["dbb-1"]["env"]["PEER"], f"http://{a_addr}")
        self.assertEqual(paas.resolve_links(vdc), {})
        # now dbb's laptop is pulled: heal recreates dbb with its peer's CURRENT address
        vdc.pull(vdc.containers_db["dbb-1"]["host"])
        paas.heal(vdc, "dbb", retries=0)
        self.assertEqual(vdc.containers_db["dbb-1"]["env"]["PEER"], f"http://{new_a}")

    def test_heal_rebuilds_an_app_whose_records_are_all_gone(self):
        """drill 5: a first heal deleted the app's containers on the lost laptop and failed before
        recreating them, so the next heal said "no app saas", and a later one gave the router a NEW
        campus port. With the spec the app comes back whole, on the same campus port."""
        vdc = FakeVdc()
        paas.deploy(vdc, "web", "app:v1", 2, 80, env={"K": "v"})
        port_before = paas.campus_address(vdc, vdc.containers_db["web-router"])
        lost = vdc.containers_db["web-router"]["host"]
        for name in [n for n in vdc.containers_db if n.startswith("web-")]:
            del vdc.containers_db[name]                     # the half-finished heal
        ip = vdc.hosts[lost]["ip"]
        vdc.tenant_ports = [p for p in vdc.tenant_ports if p["address"] != ip]
        paas.deploy(vdc, "other", "app:v1", 1, 80)          # someone else books the next free port

        res = paas.heal(vdc, "web", retries=0)
        self.assertEqual(res["repaired_replicas"], [1, 2])
        self.assertTrue(res["recreated_router"])
        self.assertEqual(vdc.containers_db["web-1"]["env"]["K"], "v")
        self.assertEqual(paas.campus_address(vdc, vdc.containers_db["web-router"]), port_before)
        self.assertEqual(paas.heal(vdc, "web", retries=0)["repaired_replicas"], [])   # converged: no-op

    def test_heal_waits_for_a_running_job_instead_of_409(self):
        vdc = FakeVdc()
        paas.deploy(vdc, "web", "app:v1", 2, 80)
        vdc.pull(vdc.containers_db["web-2"]["host"])
        vdc.containers_db["web-1"]["status"] = "creating"   # a job from an earlier heal is still running
        waits = []

        def job_finishes(_seconds):
            waits.append(_seconds)
            vdc.containers_db["web-1"]["status"] = "running"
        orig = paas.time.sleep
        paas.time.sleep = job_finishes
        try:
            res = paas.heal(vdc, "web", retries=0, settle_s=60)
        finally:
            paas.time.sleep = orig
        self.assertEqual(len(waits), 1)
        self.assertEqual(res["repaired_replicas"], [2])
        self.assertEqual(sorted(paas.app_containers(vdc, "web")["replicas"]), [1, 2])

    def test_create_retry_clears_the_failed_record_first(self):
        """drill 6: the first create failed mid-job (the host lost its address) and left its record in
        error; every retry then got "409 exists" and the replica was given up"""
        vdc = FakeVdc()
        real_post = vdc.containers
        state = {"failed": False}

        def flaky(method, path="", body=None):
            if method == "POST" and path == "" and not state["failed"]:
                state["failed"] = True
                real_post(method, path, body)
                vdc.containers_db[body["name"]]["status"] = "error"
                raise ApiError(409, "ctr-test-1: client_loop: send disconnect: Broken pipe")
            return real_post(method, path, body)
        vdc.containers = flaky
        orig, paas.time.sleep = paas.time.sleep, lambda s: None
        try:
            paas._create_with_retry(vdc, paas.replica_spec("web", 1, "app:v1", None, 80), retries=2, retry_wait=0)
        finally:
            paas.time.sleep = orig
        self.assertEqual(vdc.containers_db["web-1"]["status"], "running")

    def test_deleted_app_is_not_brought_back_by_heal(self):
        vdc = FakeVdc()
        paas.deploy(vdc, "web", "app:v1", 1, 80)
        paas.deploy(vdc, "gone", "app:v1", 1, 80)
        paas.remove(vdc, "gone")
        paas.heal(vdc, "web", retries=0)
        self.assertNotIn("gone", paas.apps(vdc))
        with self.assertRaises(paas.AppError):
            paas.heal(vdc, "gone", retries=0)

    def test_spec_file_survives_the_process_and_scale_updates_it(self):
        path = os.path.join(tempfile.mkdtemp(), "apps.json")
        old, paas.SPEC_FILE = paas.SPEC_FILE, path
        try:
            vdc = FakeVdc()
            paas.deploy(vdc, "web", "app:v1", 2, 80, mem_mb=300)
            paas.scale(vdc, "web", 3)
            spec = paas.SpecStore(path).get("web")      # a new process reads the file
            self.assertEqual((spec["image"], spec["replicas"], spec["mem_mb"], spec["port"]), ("app:v1", 3, 300, 80))
            self.assertEqual(spec["campus_port"], 47000)
            self.assertFalse(spec["internal"])
            paas.remove(vdc, "web")
            self.assertIsNone(paas.SpecStore(path).get("web"))
        finally:
            paas.SPEC_FILE = old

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

    def test_router_rps_ignores_clock_offset_of_the_campus_pc(self):
        """the router's clock is 15 s behind this PC's: the rate must still be measured"""
        st = autoscaler.ScalerState()
        router_now = 5000.0
        ts = [router_now - 0.5 * i for i in range(20)]            # 2 req/s over the last 10 s
        self.assertAlmostEqual(autoscaler.router_rps(st, ts, 10.0), 2.0)
        self.assertEqual(autoscaler.router_rps(st, ts, 10.0), 0.0)  # nothing new since: no traffic
        self.assertAlmostEqual(autoscaler.router_rps(st, ts + [router_now + 1], 10.0), 1.9)  # window slides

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

        # load continues: the router log grows by another second of requests before the next poll
        vdc.router_logs += "\n" + "\n".join(f"paas {1006.0 + i * 0.1:.3f} 200 custA" for i in range(10))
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

    def test_autoscaler_restores_min_replicas_after_degraded_heal(self):
        st = autoscaler.ScalerState()
        target, action = autoscaler.decide_action(
            st, rps=0.0, current_replicas=1, now=100.0,
            min_replicas=2, max_replicas=3, scale_up_rps=8.0, scale_down_rps=1.0,
            cooldown_up=15.0,
        )
        self.assertEqual((target, action), (2, "scale_up"))
        # respects cooldown before retrying if placement failed
        target2, action2 = autoscaler.decide_action(
            st, rps=0.0, current_replicas=1, now=105.0,
            min_replicas=2, max_replicas=3, scale_up_rps=8.0, scale_down_rps=1.0,
            cooldown_up=15.0,
        )
        self.assertEqual((target2, action2), (1, "hold"))


if __name__ == "__main__":
    unittest.main()
