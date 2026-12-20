"""Unit tests for the Role 3 Service Catalog configuration, CLI, and verifier helpers."""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PROVIDER_DIR = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(PROVIDER_DIR, "catalog"))
sys.path.insert(0, PROVIDER_DIR)

import manage_catalog  # noqa: E402
import set_flavors  # noqa: E402
import verify_service_catalog  # noqa: E402


class FakeVdc:
    def __init__(self, flavors=None, images=None, tenants=None, ctr_config=None):
        self.bases = {"api": "http://127.0.0.1:36100", "containers": "http://127.0.0.1:8091"}
        self.flavors = flavors or []
        self.images = images or []
        self.tenants = tenants or {}
        self.ctr_config = ctr_config or {}
        self.calls = []

    def api(self, method, path, body=None):
        self.calls.append(("api", method, path, body))
        if method == "GET" and path == "/provider/flavors":
            return list(self.flavors)
        if method == "GET" and path == "/provider/images":
            return list(self.images)
        if method == "GET" and path == "/provider/tenants":
            return list(self.tenants.values())
        if method == "POST" and path == "/provider/tenants":
            self.tenants[body["name"]] = {"name": body["name"], "vni": 105, "subnet": "10.105.20.0/24", "quota": dict(body["quota"]), "usage": {}}
            return self.tenants[body["name"]]
        if method == "PUT" and path.startswith("/provider/tenants/") and path.endswith("/quota"):
            name = path.split("/")[3]
            self.tenants[name]["quota"] = dict(body)
            return self.tenants[name]
        raise AssertionError(f"unexpected api call: {method} {path}")

    def containers(self, method, path="", body=None):
        self.calls.append(("containers", method, path, body))
        if method == "GET" and path == "/config":
            return dict(self.ctr_config)
        raise AssertionError(f"unexpected containers call: {method} {path}")


class ServiceCatalogTests(unittest.TestCase):
    def test_catalog_and_pricing_consistent(self):
        catalog_path = os.path.join(PROVIDER_DIR, "catalog.json")
        catalog = manage_catalog.load_catalog(catalog_path)
        pricing_path = manage_catalog.resolve_pricing_path(catalog_path, catalog)
        flavors = {f["name"]: f for f in set_flavors.load_flavors(pricing_path)}

        self.assertEqual(set(flavors), {"tiny", "small", "medium", "container-host"})
        self.assertEqual(flavors["container-host"]["price_per_hour"], 0)
        self.assertEqual(catalog["container_service"]["host_flavor"], "container-host")
        self.assertEqual(catalog["container_service"]["host_image"], "alpine")
        self.assertEqual(set(catalog["quota_tiers"]), {"standard", "pipeline", "dev", "paas"})

    def test_check_catalog_passes_when_matching(self):
        catalog_path = os.path.join(PROVIDER_DIR, "catalog.json")
        catalog = manage_catalog.load_catalog(catalog_path)
        pricing_path = manage_catalog.resolve_pricing_path(catalog_path, catalog)
        flavors = set_flavors.load_flavors(pricing_path)
        images = [
            {"name": "cirros", "type": "cirros", "mem_mb": 192, "disk": "1G", "user": "cirros", "size_mb": 20},
            {"name": "alpine", "type": "cloud-init", "mem_mb": 512, "disk": "10G", "user": "alpine", "size_mb": 154},
        ]
        vdc = FakeVdc(flavors=flavors, images=images, ctr_config=catalog["container_service"])

        def fake_fetch(url):
            if url.endswith("/config.json"):
                return 200, {"api": "http://lab:36100"}
            if url.endswith("/addon/addons"):
                return 200, ["containers"]
            raise AssertionError(url)

        checks = manage_catalog.check_catalog(vdc, catalog, pricing_path, "http://lab:8080", fetch_url=fake_fetch)
        self.assertTrue(all(ok for _, ok, _ in checks), checks)

    def test_check_catalog_detects_drift(self):
        catalog_path = os.path.join(PROVIDER_DIR, "catalog.json")
        catalog = manage_catalog.load_catalog(catalog_path)
        pricing_path = manage_catalog.resolve_pricing_path(catalog_path, catalog)
        vdc = FakeVdc(flavors=[], images=[], ctr_config={"host_image": "ubuntu"})

        checks = manage_catalog.check_catalog(
            vdc, catalog, pricing_path, "http://lab:8080", fetch_url=lambda _u: (200, {})
        )
        self.assertTrue(all(not ok for _, ok, _ in checks), checks)

    def test_onboard_is_idempotent(self):
        catalog = manage_catalog.load_catalog(os.path.join(PROVIDER_DIR, "catalog.json"))
        q_std = manage_catalog.quota_for_tier(catalog, "standard")
        q_dev = manage_catalog.quota_for_tier(catalog, "dev")
        vdc = FakeVdc()

        self.assertEqual(manage_catalog.ensure_tenant(vdc, "acme", "acme-adm", "Secret1234", q_std), "created")
        self.assertEqual(manage_catalog.ensure_tenant(vdc, "acme", "acme-adm", "Secret1234", q_std), "unchanged")
        self.assertEqual(manage_catalog.ensure_tenant(vdc, "acme", "acme-adm", "Secret1234", q_dev), "updated")

    def test_verify_helpers_name_lengths_and_masking(self):
        names = verify_service_catalog.build_names("a1b2")
        for val in names.values():
            self.assertLessEqual(len(val), 15)
        masked = verify_service_catalog.mask_text("http://10.99.88.77:8080", "10.99.88.77", True)
        self.assertEqual(masked, "http://<lab-pc>:8080")


if __name__ == "__main__":
    unittest.main()
