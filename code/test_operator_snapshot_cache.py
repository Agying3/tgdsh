"""Concurrency and failure tests for the operator snapshot cache."""
import threading
import time
import unittest

from operator_snapshot_cache import SnapshotCache


class SnapshotCacheTests(unittest.TestCase):
    def wait_ready(self, cache, key, revision, factory, timeout=2.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            result = cache.get(key, revision, factory)
            if result["_cache"]["ready"] and not result["_cache"]["stale"]:
                return result
            time.sleep(0.005)
        self.fail(f"snapshot {key!r} did not become ready")

    def test_cold_read_runs_in_background_and_same_revision_hits_cache(self):
        cache = SnapshotCache()
        calls = []
        def build():
            calls.append(1)
            return {"count": 7}

        first = cache.get("stats", "rev-1", build)
        self.assertFalse(first["_cache"]["ready"])
        result = self.wait_ready(cache, "stats", "rev-1", build)
        self.assertEqual(result["count"], 7)
        self.assertFalse(result["_cache"]["stale"])
        self.assertEqual(cache.get("stats", "rev-1", build)["count"], 7)
        self.assertEqual(len(calls), 1)

    def test_changed_revision_returns_last_complete_result_and_refreshes_once(self):
        cache = SnapshotCache()
        self.wait_ready(cache, "rank", "rev-1", lambda: {"value": "old"})
        entered, release = threading.Event(), threading.Event()
        calls = []
        def slow():
            calls.append(1)
            entered.set()
            self.assertTrue(release.wait(2))
            return {"value": "new"}

        first = cache.get("rank", "rev-2", slow)
        self.assertEqual(first["value"], "old")
        self.assertTrue(first["_cache"]["stale"])
        self.assertTrue(entered.wait(2))
        repeated = cache.get("rank", "rev-2", slow)
        self.assertEqual(repeated["value"], "old")
        self.assertEqual(len(calls), 1)
        release.set()
        result = self.wait_ready(cache, "rank", "rev-2", slow)
        self.assertEqual(result["value"], "new")

    def test_failed_refresh_uses_backoff_then_recovers(self):
        cache = SnapshotCache(retry_base=0.08, retry_max=0.2)
        self.wait_ready(cache, "stats", "rev-1", lambda: {"value": 1})
        calls = []
        def fail():
            calls.append(1)
            raise RuntimeError("database busy")

        self.assertEqual(cache.get("stats", "rev-2", fail)["value"], 1)
        deadline = time.monotonic() + 2
        failed = None
        while time.monotonic() < deadline:
            failed = cache.get("stats", "rev-2", fail)
            if failed["_cache"]["refreshFailed"]:
                break
            time.sleep(0.005)
        self.assertTrue(failed["_cache"]["refreshFailed"])
        self.assertGreater(failed["_cache"]["retryAfterMs"], 0)
        cache.get("stats", "rev-2", fail)
        self.assertEqual(len(calls), 1)
        time.sleep(0.09)
        result = self.wait_ready(cache, "stats", "rev-2", lambda: {"value": 2})
        self.assertEqual(result["value"], 2)
        self.assertFalse(result["_cache"]["refreshFailed"])

    def test_invalidation_fences_off_old_inflight_result(self):
        cache = SnapshotCache()
        self.wait_ready(cache, "rank", "rev-1", lambda: {"value": "initial"})
        entered, release = threading.Event(), threading.Event()
        def old_build():
            entered.set()
            self.assertTrue(release.wait(2))
            return {"value": "obsolete"}

        cache.get("rank", "rev-2", old_build)
        self.assertTrue(entered.wait(2))
        cache.invalidate("rank")
        cache.get("rank", "rev-3", lambda: {"value": "current"})
        release.set()
        result = self.wait_ready(cache, "rank", "rev-3", lambda: {"value": "current"})
        self.assertEqual(result["value"], "current")

    def test_invalidation_with_same_revision_rebuilds_after_old_refresh(self):
        cache = SnapshotCache()
        entered, release = threading.Event(), threading.Event()

        def obsolete():
            entered.set()
            self.assertTrue(release.wait(2))
            return {"value": "obsolete"}

        first = cache.get("rank", "same-revision", obsolete)
        self.assertFalse(first["_cache"]["ready"])
        self.assertTrue(entered.wait(2))
        cache.invalidate("rank")
        cache.get("rank", "same-revision", lambda: {"value": "current"})
        release.set()
        result = self.wait_ready(cache, "rank", "same-revision", lambda: {"value": "current"})
        self.assertEqual(result["value"], "current")

    def test_snapshot_failure_is_visible_without_discarding_last_good_value(self):
        cache = SnapshotCache(retry_base=0.1, retry_max=0.2)
        self.wait_ready(cache, "stats", "rev-1", lambda: {"value": 1})
        def fail():
            raise RuntimeError("database busy")

        result = cache.get("stats", "rev-2", fail)
        self.assertEqual(result["value"], 1)
        self.assertTrue(result["_cache"]["stale"])
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            result = cache.get("stats", "rev-2", fail)
            if result["_cache"]["refreshFailed"]:
                break
            time.sleep(0.005)
        self.assertTrue(result["_cache"]["refreshFailed"])
        self.assertEqual(result["value"], 1)

    def test_cache_capacity_is_bounded(self):
        cache = SnapshotCache(capacity=2)
        for key in ("a", "b", "c"):
            self.wait_ready(cache, key, "v1", lambda key=key: {"key": key})
        self.assertLessEqual(len(cache._values), 2)


if __name__ == "__main__":
    unittest.main()
