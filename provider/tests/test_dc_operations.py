"""Unit tests for provider/tests/verify_dc_operations.py."""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PROVIDER_DIR = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, PROVIDER_DIR)

import verify_dc_operations as dc  # noqa: E402


class FakeProviderVdc:
    def __init__(self, nodes):
        self.bases = {"api": "http://198.51.100.10:36100", "containers": "http://198.51.100.10:8091"}
        self._nodes = nodes

    def api(self, method, path, body=None):
        if method == "GET" and path == "/provider/nodes":
            return list(self._nodes)
        raise AssertionError(f"unexpected {method} {path}")


class DcOperationsTests(unittest.TestCase):
    def test_host_id_for_node(self):
        self.assertEqual(dc.host_id_for_node("hub"), 1)
        self.assertEqual(dc.host_id_for_node("hv101"), 1)
        self.assertEqual(dc.host_id_for_node("hv202"), 2)
        self.assertEqual(dc.host_id_for_node("hv501"), 5)
        self.assertIsNone(dc.host_id_for_node("baremetal1"))

    def test_summarize_pool_all_five_hosts_ready(self):
        nodes = [
            {"name": "hub", "status": "Ready", "mem_free_mb": 1209, "mem_total_mb": 1977, "guests": 1},
            {"name": "hv101", "status": "Ready", "mem_free_mb": 3414, "mem_total_mb": 3926, "guests": 0},
            {"name": "hv201", "status": "Ready", "mem_free_mb": 1465, "mem_total_mb": 1977, "guests": 0},
            {"name": "hv202", "status": "Ready", "mem_free_mb": 1465, "mem_total_mb": 1977, "guests": 0},
            {"name": "hv301", "status": "Ready", "mem_free_mb": 1465, "mem_total_mb": 1977, "guests": 0},
            {"name": "hv302", "status": "Ready", "mem_free_mb": 1465, "mem_total_mb": 1977, "guests": 0},
            {"name": "hv401", "status": "Ready", "mem_free_mb": 1465, "mem_total_mb": 1977, "guests": 0},
            {"name": "hv402", "status": "Ready", "mem_free_mb": 1465, "mem_total_mb": 1977, "guests": 0},
            {"name": "hv501", "status": "Ready", "mem_free_mb": 1465, "mem_total_mb": 1977, "guests": 0},
            {"name": "hv502", "status": "Ready", "mem_free_mb": 1465, "mem_total_mb": 1977, "guests": 0},
        ]
        summary = dc.summarize_pool(nodes)
        self.assertEqual(summary["total_nodes"], 10)
        self.assertEqual(len(summary["ready_nodes"]), 10)
        self.assertEqual(summary["not_ready"], [])
        self.assertEqual(summary["missing_hosts"], [])
        self.assertEqual(summary["by_host"][1], ["hub", "hv101"])
        self.assertEqual(summary["by_host"][5], ["hv501", "hv502"])
        self.assertEqual(summary["total_mem_mb"], 21719)

    def test_check_cluster_fails_on_not_ready_node(self):
        nodes = [
            {"name": "hub", "status": "Ready"},
            {"name": "hv201", "status": "NotReady"},
        ]
        with self.assertRaises(AssertionError):
            dc.check_cluster(FakeProviderVdc(nodes), expected_hosts=(1, 2))

    def test_mask_text(self):
        self.assertEqual(dc.mask_text("http://198.51.100.10:36100", "198.51.100.10", True), "http://<lab-pc>:36100")
        self.assertEqual(dc.mask_text("http://198.51.100.10:36100", "198.51.100.10", False), "http://198.51.100.10:36100")


if __name__ == "__main__":
    unittest.main()
