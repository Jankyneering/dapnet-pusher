from __future__ import annotations

import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from dapnet_pusher.state import StateStore

NOW = datetime.now(timezone.utc)


def ago(**kwargs) -> datetime:
    return NOW - timedelta(**kwargs)


class StateStoreTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="dapnet-pusher-state-")
        self.path = os.path.join(self.dir, "state.json")

    def test_round_trip(self):
        store = StateStore(self.path)
        store.advance_watermark(ago(minutes=5))
        store.mark_seen("fp1", ago(minutes=4))
        store.mark_seen("fp2", ago(minutes=3))
        store.save()

        loaded = StateStore(self.path)
        loaded.load()
        self.assertEqual(loaded.watermark, ago(minutes=5))
        self.assertTrue(loaded.is_seen("fp1"))
        self.assertTrue(loaded.is_seen("fp2"))
        self.assertFalse(loaded.is_seen("fp3"))

    def test_missing_file_starts_fresh(self):
        store = StateStore(self.path)
        store.load()
        self.assertIsNone(store.watermark)
        self.assertEqual(len(store), 0)

    def test_corrupt_file_starts_fresh(self):
        with open(self.path, "w", encoding="utf-8") as handle:
            handle.write("{not json")
        store = StateStore(self.path)
        store.load()
        self.assertIsNone(store.watermark)
        self.assertEqual(len(store), 0)

    def test_watermark_never_moves_backwards(self):
        store = StateStore(self.path)
        store.advance_watermark(ago(minutes=5))
        store.advance_watermark(ago(hours=1))
        self.assertEqual(store.watermark, ago(minutes=5))
        store.advance_watermark(None)
        self.assertEqual(store.watermark, ago(minutes=5))
        store.advance_watermark(NOW)
        self.assertEqual(store.watermark, NOW)

    def test_save_creates_parent_directories(self):
        path = os.path.join(self.dir, "nested", "deep", "state.json")
        store = StateStore(path)
        store.mark_seen("fp", NOW)
        store.save()
        self.assertTrue(os.path.exists(path))

    def test_prune_by_ttl(self):
        store = StateStore(self.path, ttl_seconds=60)
        store.mark_seen("old", ago(seconds=3600))
        store.mark_seen("new", NOW)
        store.save()
        self.assertFalse(store.is_seen("old"))
        self.assertTrue(store.is_seen("new"))

    def test_prune_caps_size(self):
        store = StateStore(self.path, max_seen=2)
        for index in range(5):
            store.mark_seen(f"fp{index}", NOW + timedelta(seconds=index))
        store.save()
        self.assertEqual(len(store), 2)
        self.assertTrue(store.is_seen("fp4"))
        self.assertTrue(store.is_seen("fp3"))
        self.assertFalse(store.is_seen("fp0"))

    def test_seen_recently_window(self):
        store = StateStore(self.path)
        store.mark_seen("fp", ago(seconds=30))
        self.assertTrue(store.seen_recently("fp", NOW, window_seconds=60))
        self.assertFalse(store.seen_recently("fp", NOW, window_seconds=10))
        self.assertFalse(store.seen_recently("unknown", NOW, window_seconds=60))

    def test_save_is_atomic_no_tmp_left(self):
        store = StateStore(self.path)
        store.mark_seen("fp", NOW)
        store.save()
        self.assertFalse(os.path.exists(self.path + ".tmp"))
        with open(self.path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        self.assertIn("fp", data["seen"])


if __name__ == "__main__":
    unittest.main()
