from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import lifecycle  # noqa: E402

MODEL = {"id": "m", "verdict": "fits", "reason_code": "fits_vram"}


class LifecycleTrackerTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "state.json"

    def tracker(self, **kwargs) -> lifecycle.LifecycleTracker:
        return lifecycle.LifecycleTracker(self.path, hot_window_seconds=300, **kwargs)

    def refresh(
        self,
        tracker,
        running=None,
        engine_ok=True,
        activity=None,
        wall=1000.0,
        mono=0.0,
        models=None,
    ):
        return tracker.refresh(
            models or [MODEL],
            running or {},
            engine_ok,
            activity or {},
            now_wall=wall,
            now_mono=mono,
        )

    def test_cold_loading_hot_warm_and_unloading(self) -> None:
        tracker = self.tracker(now_wall=1000, now_mono=0)

        states = self.refresh(tracker, wall=1000, mono=0)
        self.assertEqual(states["m"]["state"], lifecycle.COLD)
        cold_since = states["m"]["state_since"]

        states = self.refresh(tracker, running={"m": "starting"}, wall=1001, mono=1)
        self.assertEqual(states["m"]["state"], lifecycle.LOADING)

        states = self.refresh(tracker, running={"m": "ready"}, wall=1002, mono=2)
        self.assertEqual(states["m"]["state"], lifecycle.HOT)
        hot_since = states["m"]["state_since"]
        self.assertEqual(states["m"]["ready_since"], hot_since)

        states = self.refresh(tracker, running={"m": "ready"}, wall=1100, mono=100)
        self.assertEqual(states["m"]["state"], lifecycle.HOT)
        self.assertEqual(states["m"]["state_since"], hot_since)

        states = self.refresh(tracker, running={"m": "ready"}, wall=1303, mono=303)
        self.assertEqual(states["m"]["state"], lifecycle.WARM)
        self.assertNotEqual(states["m"]["state_since"], hot_since)

        states = self.refresh(tracker, running={"m": "stopping"}, wall=1304, mono=304)
        self.assertEqual(states["m"]["state"], lifecycle.UNLOADING)
        self.assertEqual(states["m"]["ready_since"], "")

        states = self.refresh(tracker, wall=1305, mono=305)
        self.assertEqual(states["m"]["state"], lifecycle.COLD)
        self.assertNotEqual(states["m"]["state_since"], cold_since)

    def test_recent_activity_resets_hot_window(self) -> None:
        tracker = self.tracker(now_wall=1000, now_mono=0)
        self.refresh(tracker, running={"m": "ready"}, wall=1000, mono=0)
        self.refresh(tracker, running={"m": "ready"}, wall=1301, mono=301)
        self.assertEqual(tracker.snapshot()["m"]["state"], lifecycle.WARM)

        activity = {"m": {"id": 1, "ts_created": 1301, "status": 200, "error": ""}}
        states = self.refresh(
            tracker, running={"m": "ready"}, activity=activity, wall=1301, mono=301
        )
        self.assertEqual(states["m"]["state"], lifecycle.HOT)
        self.assertEqual(states["m"]["last_activity_unix"], 1301)

        states = self.refresh(
            tracker, running={"m": "ready"}, activity=activity, wall=1602, mono=602
        )
        self.assertEqual(states["m"]["state"], lifecycle.WARM)

    def test_engine_down_and_non_runnable_models_are_unavailable(self) -> None:
        tracker = self.tracker(now_wall=1000, now_mono=0)

        states = self.refresh(tracker, running={"m": "ready"}, wall=1000, mono=0)
        self.assertEqual(states["m"]["state"], lifecycle.HOT)

        states = self.refresh(tracker, engine_ok=False, wall=1001, mono=1)
        self.assertEqual(states["m"]["state"], lifecycle.UNAVAILABLE)
        self.assertEqual(states["m"]["last_error"], "engine_unavailable")

        states = self.refresh(
            tracker,
            models=[{"id": "big", "verdict": "too_big", "reason_code": "insufficient_memory"}],
            wall=1002,
            mono=2,
        )
        self.assertEqual(states["big"]["state"], lifecycle.UNAVAILABLE)
        self.assertEqual(states["big"]["last_error"], "insufficient_memory")

    def test_failed_state_is_persisted_and_cleared_by_success(self) -> None:
        tracker = self.tracker(now_wall=1000, now_mono=0)
        self.refresh(tracker, wall=1000, mono=0)

        failed_row = {
            "m": {
                "id": 1,
                "ts_created": 1001,
                "status": 503,
                "error": "starting m failed: out of memory",
            }
        }
        states = self.refresh(tracker, activity=failed_row, wall=1001, mono=1)
        self.assertEqual(states["m"]["state"], lifecycle.FAILED)
        self.assertIn("out of memory", states["m"]["last_error"])

        saved = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(saved["models"]["m"]["state"], lifecycle.FAILED)
        self.assertIn("out of memory", saved["models"]["m"]["last_error"])

        # A restart keeps the failure even though the engine stays silent.
        restarted = self.tracker(now_wall=1002, now_mono=0)
        states = self.refresh(
            restarted, activity=failed_row, wall=1002, mono=1
        )
        self.assertEqual(states["m"]["state"], lifecycle.FAILED)
        self.assertIn("out of memory", states["m"]["last_error"])

        success_row = {
            "m": {"id": 2, "ts_created": 1003, "status": 200, "error": ""}
        }
        states = self.refresh(restarted, activity=success_row, wall=1003, mono=2)
        self.assertEqual(states["m"]["state"], lifecycle.COLD)
        self.assertEqual(states["m"]["last_error"], "")

    def test_ready_since_survives_restart(self) -> None:
        tracker = self.tracker(now_wall=1000, now_mono=0)
        states = self.refresh(tracker, running={"m": "ready"}, wall=1000, mono=0)
        ready_since = states["m"]["ready_since"]
        self.assertTrue(ready_since)

        restarted = self.tracker(now_wall=1002, now_mono=0)
        states = self.refresh(
            restarted, running={"m": "ready"}, wall=1002, mono=1
        )
        self.assertEqual(states["m"]["state"], lifecycle.HOT)
        self.assertEqual(states["m"]["ready_since"], ready_since)

        states = self.refresh(
            restarted, running={"m": "ready"}, wall=1301, mono=300
        )
        self.assertEqual(states["m"]["state"], lifecycle.WARM)

    def test_older_refresh_cannot_overwrite_newer_state(self) -> None:
        tracker = self.tracker(now_wall=1000, now_mono=0)
        self.refresh(tracker, running={"m": "starting"}, wall=1000, mono=10)
        states = self.refresh(tracker, running={"m": "starting"}, wall=999, mono=5)
        self.assertEqual(states["m"]["state"], lifecycle.LOADING)
        self.assertEqual(states["m"]["state_since"], "1970-01-01T00:16:40Z")

    def test_corrupt_state_file_is_ignored(self) -> None:
        self.path.write_text("not json", encoding="utf-8")
        tracker = self.tracker(now_wall=1000, now_mono=0)
        states = self.refresh(tracker, wall=1000, mono=0)
        self.assertEqual(states["m"]["state"], lifecycle.COLD)


if __name__ == "__main__":
    unittest.main()
