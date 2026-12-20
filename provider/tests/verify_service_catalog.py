#!/usr/bin/env python3
"""End-to-end self-cleaning verification of Role 3 (Service Catalog & On-demand self-service).

Runs from <campus-pc> (outside the cluster) using only the Cloud API, Web Portal, and Container
Service API. Provisions a temporary tenant, exercises self-service VM + container workflows
through the Portal origin, tests quota refusal and isolation, and cleans up all temporary state.

Required env:
    VDC_API     e.g. http://<lab-pc>:36100
    VDC_USER    provider username (e.g. admin)
    VDC_PASS    provider password
Optional env:
    VDC_PORTAL  default: <scheme>://<host-of-VDC_API>:8080
"""
import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
PROVIDER_DIR = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(PROVIDER_DIR, "catalog"))
sys.path.insert(0, PROVIDER_DIR)

from manage_catalog import default_portal_url  # noqa: E402
from vdc_client import ApiError, Vdc  # noqa: E402


def build_names(suffix):
    """Build valid cluster identifiers (all <= 15 chars to satisfy NAME schema)."""
    return {
        "tenant": f"catv{suffix}",
        "admin": f"catadm{suffix}",
        "member": f"catusr{suffix}",
        "vm": f"catvm{suffix}",
        "vm_over": f"catov{suffix}",
        "container": f"catweb{suffix}",
    }


def mask_text(text, host, mask_host):
    if not mask_host or not host:
        return text
    return text.replace(host, "<lab-pc>")


def http_get(url, headers=None, timeout=20):
    req = urllib.request.Request(url, headers=headers or {}, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, dict(r.headers), r.read().decode(errors="replace")
    except urllib.error.HTTPError as e:
        with e:
            return e.code, dict(e.headers), e.read().decode(errors="replace")


def wait_portal_job(portal_vdc, service, job_reply, timeout=480, interval=3):
    deadline = time.time() + timeout
    status_url = job_reply["status_url"]
    while True:
        job = portal_vdc._call(service, "GET", status_url)
        if job["state"] == "finished":
            return job
        if job["state"] in ("failed", "unknown"):
            raise ApiError(409, job.get("error") or f"job {job['state']}")
        if time.time() >= deadline:
            raise TimeoutError(f"timed out waiting for job {status_url}")
        time.sleep(interval)


def run_verification(api_url, portal_url, admin_user, admin_pass, mask_host=False):
    parsed_api = urllib.parse.urlsplit(api_url)
    host = parsed_api.hostname
    suffix = uuid.uuid4().hex[:4]
    names = build_names(suffix)
    tenant_pass = f"CatPass_{suffix}!"

    provider = Vdc(api_url, f"{parsed_api.scheme}://{host}:8091", admin_user, admin_pass)
    portal_admin = Vdc(portal_url, portal_url, admin_user, admin_pass)
    portal_tenant = Vdc(portal_url, portal_url, names["admin"], tenant_pass)

    results = []
    foreign_vm = None
    try:
        # 1. D1: /docs, Portal /, /config.json, /addon/addons
        st_docs, _, _ = http_get(api_url.rstrip("/") + "/docs")
        st_portal, _, _ = http_get(portal_url.rstrip("/") + "/")
        st_cfg, _, body_cfg = http_get(portal_url.rstrip("/") + "/config.json")
        st_add, _, body_add = http_get(portal_url.rstrip("/") + "/addon/addons")
        cfg_json = json.loads(body_cfg)
        addons_json = json.loads(body_add)
        assert st_docs == 200 and st_portal == 200, f"docs={st_docs} portal={st_portal}"
        assert st_cfg == 200 and cfg_json.get("api"), f"bad /config.json: {body_cfg}"
        assert st_add == 200 and "containers" in addons_json, f"missing containers addon: {addons_json}"
        results.append(("D1 endpoints (/docs, portal, addons)", f"docs={st_docs} portal={st_portal} addons={addons_json}"))

        # 2. Catalog flavors, images, and container config
        flavors = {f["name"]: f for f in provider.api("GET", "/provider/flavors")}
        images = {i["name"]: i for i in provider.api("GET", "/provider/images")}
        ctr_cfg = portal_admin.containers("GET", "/config")
        existing_vms = provider.api("GET", "/provider/vms")
        if existing_vms:
            foreign_vm = existing_vms[0]["name"]
        assert {"tiny", "small", "medium", "container-host"}.issubset(flavors), f"flavors={list(flavors)}"
        assert flavors["container-host"]["price_per_hour"] == 0, "container-host must be $0/hr"
        assert "alpine" in images and images["alpine"]["mem_mb"] <= 512, f"images={images}"
        assert ctr_cfg["host_image"] == "alpine" and ctr_cfg["host_flavor"] == "container-host", ctr_cfg
        results.append((
            "Catalog (flavors, images, CaaS config)",
            f"flavors={sorted(flavors)} images={sorted(images)} caas={ctr_cfg['host_image']}/{ctr_cfg['host_flavor']}/max={ctr_cfg['max_hosts']}",
        ))

        # 3. Onboard temporary tenant with standard quota
        standard_quota = {
            "max_vms": 4, "max_vcpus": 4, "max_mem_mb": 2048, "max_disk_gb": 40,
            "max_tunnels": 2, "max_ips": 2, "max_ports": 5, "max_floating_ips": 1,
        }
        provider.api("POST", "/provider/tenants", {
            "name": names["tenant"],
            "display_name": "Catalog Verification",
            "admin_username": names["admin"],
            "admin_password": tenant_pass,
            "internet": True,
            "quota": standard_quota,
        })
        results.append(("Provider onboard", f"tenant={names['tenant']} quota=4vm/4vcpu/2048MB"))

        # 4. Tenant self-service catalog read via Portal
        me = portal_tenant.api("GET", "/tenant/me")
        t_flavors = portal_tenant.api("GET", "/tenant/flavors")
        t_images = portal_tenant.api("GET", "/tenant/images")
        assert me["name"] == names["tenant"] and len(t_flavors) >= 4 and len(t_images) >= 2
        results.append(("Tenant catalog view via Portal", f"flavors={len(t_flavors)} images={len(t_images)}"))

        # 5. Tenant admin creates member account and member logs in
        portal_tenant.api("POST", "/tenant/users", {"username": names["member"], "password": tenant_pass})
        portal_member = Vdc(portal_url, portal_url, names["member"], tenant_pass)
        member_me = portal_member.api("GET", "/auth/me")
        assert member_me["username"] == names["member"] and member_me["tenant"] == names["tenant"]
        results.append(("Tenant member self-service", f"created and authenticated {names['member']}"))

        # 6. RBAC & isolation checks
        try:
            portal_tenant.api("GET", "/provider/tenants")
            raise AssertionError("tenant was able to access /provider/tenants")
        except ApiError as e:
            assert e.status == 403, f"expected 403, got {e.status}"
        if foreign_vm:
            try:
                portal_tenant.api("GET", f"/tenant/vms/{foreign_vm}")
                raise AssertionError(f"tenant saw foreign VM {foreign_vm}")
            except ApiError as e:
                assert e.status == 404, f"expected 404, got {e.status}"
        results.append(("Role & tenant isolation", f"provider_route=403 foreign_vm={404 if foreign_vm else 'skipped'}"))

        # 7. IaaS self-service: create Alpine VM via Portal
        vm_job = portal_tenant.api("POST", "/tenant/vms", {"name": names["vm"], "flavor": "small", "image": "alpine"})
        wait_portal_job(portal_tenant, "api", vm_job, timeout=300)
        access = portal_tenant.api("GET", "/tenant/access")
        guest = next(g for g in access["guests"] if g["name"] == names["vm"])
        assert guest["ssh_port"], f"no ssh_port assigned: {guest}"
        results.append(("IaaS VM via Portal", f"{names['vm']} (small/alpine) ssh_port={guest['ssh_port']}"))

        # 8. CaaS self-service via Portal: run nginx:alpine on campus port (Phase 3 done criterion)
        ctr_job = portal_tenant.containers("POST", body={
            "name": names["container"],
            "image": "nginx:alpine",
            "ports": [80],
            "expose": "ports",
        })
        wait_portal_job(portal_tenant, "containers", ctr_job, timeout=480)
        hosts = portal_tenant.containers("GET", "/hosts")
        ctr_info = portal_tenant.containers("GET", f"/{names['container']}?state=true")
        assert len(hosts) == 1 and hosts[0]["flavor"] == "container-host" and hosts[0]["status"] == "ready", hosts
        cport = ctr_info["ports"][0]["campus_port"]
        connect = ctr_info["ports"][0]["connect"]

        # Fetch nginx page over campus port with short retry
        http_ok = False
        last_status, last_hdrs = None, {}
        for _ in range(10):
            last_status, last_hdrs, _ = http_get(f"http://{host}:{cport}/", timeout=10)
            if last_status == 200:
                http_ok = True
                break
            time.sleep(2)
        assert http_ok, f"campus port {cport} returned {last_status}"
        logs = portal_tenant.containers("GET", f"/{names['container']}/logs?tail=20")["logs"]
        assert "200" in logs, f"expected HTTP 200 in container logs: {logs}"
        results.append((
            "CaaS nginx:alpine via Portal",
            f"host={hosts[0]['name']} ({hosts[0]['flavor']}) connect={connect} http={last_status} server={last_hdrs.get('Server', '-')}",
        ))

        # 9. Quota enforcement (512 MB VM + 1024 MB container-host = 1536 MB used; medium 1024 MB -> 2560 > 2048 MB)
        try:
            portal_tenant.api("POST", "/tenant/vms", {"name": names["vm_over"], "flavor": "medium", "image": "alpine"})
            raise AssertionError("quota overflow VM unexpectedly accepted")
        except ApiError as e:
            assert e.status in (403, 409), f"expected 403/409 quota denial, got {e.status} {e.detail}"
            denial_detail = e.detail
        denied_events = provider.api("GET", f"/audit/events?tenant={names['tenant']}&result=denied")
        assert denied_events, "expected denied audit event for quota refusal"
        results.append(("Quota enforcement & audit", f"denied ({denial_detail}); audit_events={len(denied_events)}"))

        return results, host
    finally:
        # Clean up all temporary resources in strict reverse dependency order
        for action in (
            lambda: _delete_container_and_wait(portal_tenant, names["container"]),
            lambda: _delete_tenant_hosts_and_wait(portal_tenant),
            lambda: _delete_vm_and_wait(portal_tenant, names["vm"]),
            lambda: _delete_vm_and_wait(provider, names["vm_over"]),
            lambda: _safe_delete(provider, "DELETE", f"/provider/users/{names['member']}"),
            lambda: _safe_delete(provider, "DELETE", f"/provider/tenants/{names['tenant']}"),
        ):
            try:
                action()
            except Exception as cleanup_err:
                print(f"cleanup warning: {cleanup_err}", file=sys.stderr)


def _safe_delete(vdc, method, path):
    try:
        return vdc.api(method, path)
    except ApiError as e:
        if e.status != 404:
            raise
    return None


def _delete_and_wait(fn, wait_fn=None):
    try:
        res = fn()
        if wait_fn is not None:
            wait_fn(res)
    except ApiError as e:
        if e.status != 404:
            raise


def _delete_vm_and_wait(vdc, vm_name):
    prefix = "/tenant/vms" if vdc.user != "admin" else "/provider/vms"
    _delete_and_wait(lambda: vdc.api("DELETE", f"{prefix}/{vm_name}"), lambda j: vdc.wait(j, "api"))


def _delete_container_and_wait(tenant_vdc, ctr_name):
    _delete_and_wait(
        lambda: tenant_vdc.containers("DELETE", f"/{ctr_name}"),
        lambda j: tenant_vdc.wait(j, "containers"),
    )


def _delete_tenant_hosts_and_wait(tenant_vdc):
    for h in tenant_vdc.containers("GET", "/hosts"):
        _delete_and_wait(
            lambda name=h["name"]: tenant_vdc.containers("DELETE", f"/hosts/{name}"),
            lambda j: tenant_vdc.wait(j, "containers"),
        )


def main(argv=None):
    ap = argparse.ArgumentParser(description="Verify Service Catalog end-to-end from campus")
    ap.add_argument("--mask-host", action="store_true", help="replace lab host IP with <lab-pc> in output")
    args = ap.parse_args(argv)
    try:
        api_url = os.environ["VDC_API"].rstrip("/")
        portal_url = default_portal_url(api_url)
        user = os.environ["VDC_USER"]
        password = os.environ["VDC_PASS"]
        results, host = run_verification(api_url, portal_url, user, password, mask_host=args.mask_host)
    except KeyError as e:
        print(f"verify_service_catalog: missing {e.args[0]}", file=sys.stderr)
        return 1
    except (ApiError, AssertionError, OSError, TimeoutError, ValueError) as e:
        print(f"verify_service_catalog: FAIL: {e}", file=sys.stderr)
        return 1

    for label, detail in results:
        print(mask_text(f"[PASS] {label}: {detail}", host, args.mask_host))
    print("All Service Catalog checks passed and temporary resources cleaned up.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
