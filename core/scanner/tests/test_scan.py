from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from gguf_builder import build_gguf  # noqa: E402
import scan  # noqa: E402

DEFAULTS = {
    "ttl_seconds": 3600,
    "max_context": 32768,
    "min_context": 4096,
    "kv_cache": "q8_0",
    "vram_reserve_bytes": 512 * 1024 * 1024,
    "ram_reserve_bytes": 2 * 1024 ** 3,
    "gpu_overhead_bytes": 512 * 1024 * 1024,
    "threads": 4,
    "extra_flags": [],
}


class ScanTests(unittest.TestCase):
    def test_scans_directory_and_renders_config(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            models = root / "models"
            config = root / "config"
            build_gguf(models / "qwen-test" / "Qwen3-14B-Q4_K_M.gguf")
            config.mkdir()

            resources = {
                "memory_model": "discrete",
                "system_memory_total_bytes": 32 * 1024 ** 3,
                "system_memory_budget_bytes": 30 * 1024 ** 3,
                "accelerator": {
                    "vendor": "nvidia",
                    "name": "test",
                    "memory_total_bytes": 12 * 1024 ** 3,
                    "memory_free_bytes": 12 * 1024 ** 3,
                },
            }
            inventory = scan.scan_once(
                models_dir=models,
                config_dir=config,
                defaults=DEFAULTS,
                resources=resources,
                cache_path=None,
                mount="/models",
                binary="llama-server",
                api_key=None,
                store_path=None,
            )

            self.assertEqual(len(inventory["models"]), 1)
            model = inventory["models"][0]
            self.assertEqual(model["id"], "qwen-test")
            self.assertEqual(model["device"], "gpu")
            self.assertIn("Q4_K_M", model["quant"])
            self.assertEqual(model["reason_code"], "fits_vram")
            self.assertGreaterEqual(model["ctx_max"], model["ctx_min"])
            self.assertEqual(len(model["strategies"]), 3)
            self.assertIn("suggestions", model)
            self.assertIn("(", model["description"])

            rendered = (config / "llama-swap.yaml").read_text(encoding="utf-8")
            self.assertIn("qwen-test:", rendered)
            self.assertIn("--metrics", rendered)
            self.assertIn("/models/qwen-test/Qwen3-14B-Q4_K_M.gguf", rendered)

            rendered_data = yaml.safe_load(rendered)
            self.assertEqual(rendered_data["captureBuffer"], 0)
            self.assertEqual(rendered_data["logToStdout"], "proxy,http")

            on_disk = json.loads((config / "inventory.json").read_text(encoding="utf-8"))
            self.assertEqual(on_disk["models"][0]["id"], "qwen-test")

    def test_overrides_force_cpu_and_tools(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            models = root / "models"
            config = root / "config"
            model_dir = models / "heavy"
            build_gguf(model_dir / "heavy.gguf")
            (model_dir / "overrides.yaml").write_text(
                "device: cpu\ntools: true\ncontext: 8192\n", encoding="utf-8"
            )
            config.mkdir()

            resources = {
                "memory_model": "discrete",
                "system_memory_total_bytes": 32 * 1024 ** 3,
                "system_memory_budget_bytes": 28 * 1024 ** 3,
                "accelerator": {
                    "vendor": "nvidia",
                    "name": "test",
                    "memory_total_bytes": 12 * 1024 ** 3,
                    "memory_free_bytes": 12 * 1024 ** 3,
                },
            }
            scan.scan_once(
                models_dir=models,
                config_dir=config,
                defaults=DEFAULTS,
                resources=resources,
                cache_path=None,
                mount="/models",
                binary="llama-server",
                api_key=None,
                store_path=None,
            )
            rendered = (config / "llama-swap.yaml").read_text(encoding="utf-8")
            rendered_data = yaml.safe_load(rendered)
            cmd = rendered_data["models"]["heavy"]["cmd"]
            self.assertIn("-ngl 0", cmd)
            self.assertIn("--jinja", cmd)
            self.assertIn("-c 8192", cmd)
            self.assertNotIn("--no-mmap", cmd)

    def test_no_mmap_is_opt_in(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            models = root / "models"
            config = root / "config"
            model_dir = models / "old-cpu"
            build_gguf(model_dir / "old-cpu.gguf")
            (model_dir / "overrides.yaml").write_text(
                "device: cpu\nno_mmap: true\n", encoding="utf-8"
            )
            config.mkdir()

            scan.scan_once(
                models_dir=models,
                config_dir=config,
                defaults=DEFAULTS,
                resources={
                    "memory_model": "discrete",
                    "system_memory_total_bytes": 32 * 1024 ** 3,
                    "system_memory_budget_bytes": 28 * 1024 ** 3,
                    "accelerator": None,
                },
                cache_path=None,
                mount="/models",
                binary="llama-server",
                api_key=None,
                store_path=None,
            )
            rendered = (config / "llama-swap.yaml").read_text(encoding="utf-8")
            self.assertIn("--no-mmap", rendered)

    def test_capture_settings_are_off_by_default_and_opt_in(self) -> None:
        default = scan.render_config([], DEFAULTS, None, "/data/metrics.db")
        self.assertEqual(default["captureBuffer"], 0)
        self.assertNotIn("persistCaptures", default["store"])

        enabled = scan.render_config(
            [], DEFAULTS, None, "/data/metrics.db", capture_buffer_mb=32
        )
        self.assertEqual(enabled["captureBuffer"], 32)
        self.assertTrue(enabled["store"]["persistCaptures"])

    def test_scan_once_writes_capture_flag(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "models").mkdir()
            (root / "config").mkdir()
            scan.scan_once(
                models_dir=root / "models",
                config_dir=root / "config",
                defaults=DEFAULTS,
                resources={
                    "memory_model": "discrete",
                    "system_memory_total_bytes": 8 * 1024 ** 3,
                    "system_memory_budget_bytes": 8 * 1024 ** 3,
                    "accelerator": None,
                },
                cache_path=None,
                mount="/models",
                binary="llama-server",
                api_key=None,
                store_path="/data/metrics.db",
                capture_buffer_mb=16,
            )
            rendered = yaml.safe_load(
                (root / "config" / "llama-swap.yaml").read_text(encoding="utf-8")
            )
            self.assertEqual(rendered["captureBuffer"], 16)
            self.assertTrue(rendered["store"]["persistCaptures"])

    def test_capture_policy_requires_retention_when_enabled(self) -> None:
        default = scan.capture_policy({})
        self.assertEqual(
            default,
            {
                "enabled": False,
                "buffer_mb": 0,
                "retention_hours": 24,
                "reason": "",
            },
        )

        enabled = scan.capture_policy(
            {"CAPTURE_BUFFER_MB": "32", "CAPTURE_RETENTION_HOURS": "6"}
        )
        self.assertTrue(enabled["enabled"])
        self.assertEqual(enabled["buffer_mb"], 32)
        self.assertEqual(enabled["retention_hours"], 6)

        refused = scan.capture_policy(
            {"CAPTURE_BUFFER_MB": "32", "CAPTURE_RETENTION_HOURS": "0"}
        )
        self.assertFalse(refused["enabled"])
        self.assertEqual(refused["reason"], "retention_missing")

        invalid = scan.capture_policy({"CAPTURE_BUFFER_MB": "lots"})
        self.assertFalse(invalid["enabled"])
        self.assertEqual(invalid["buffer_mb"], 0)

    def test_captures_path_matches_llama_swap(self) -> None:
        self.assertEqual(
            scan.captures_path("/data/metrics.db"), Path("/data/metrics_captures.db")
        )
        self.assertEqual(
            scan.captures_path("/data/metrics"), Path("/data/metrics_captures")
        )
        self.assertEqual(
            scan.captures_path("/data/llama.swap.sqlite"),
            Path("/data/llama.swap_captures.sqlite"),
        )

    def test_prune_captures_deletes_only_old_rows(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "metrics_captures.db"
            con = sqlite3.connect(path)
            con.execute(
                "CREATE TABLE captures (id TEXT PRIMARY KEY, ts_created INTEGER NOT NULL,"
                " compressed_bytes INTEGER NOT NULL, uncompressed_bytes INTEGER NOT NULL,"
                " data BLOB NOT NULL)"
            )
            now = time.time()
            con.executemany(
                "INSERT INTO captures VALUES (?, ?, ?, ?, ?)",
                [
                    ("old", int(now - 3 * 3600), 10, 20, b"old"),
                    ("fresh", int(now - 60), 10, 20, b"fresh"),
                ],
            )
            con.commit()
            con.close()

            deleted = scan.prune_captures(path, retention_hours=2, now=now)

            self.assertEqual(deleted, 1)
            con = sqlite3.connect(path)
            ids = [row[0] for row in con.execute("SELECT id FROM captures")]
            con.close()
            self.assertEqual(ids, ["fresh"])

    def test_prune_captures_ignores_missing_file_and_table(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(scan.prune_captures(root / "missing.db", 24), 0)

            empty = root / "empty.db"
            sqlite3.connect(empty).close()
            self.assertEqual(scan.prune_captures(empty, 24), 0)

    def test_activity_latest_returns_newest_row_per_model(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "metrics.db"
            con = sqlite3.connect(path)
            con.execute(
                "CREATE TABLE activity (id INTEGER PRIMARY KEY, model_id TEXT NOT NULL,"
                " ts_created INTEGER NOT NULL, resp_status_code INTEGER NOT NULL,"
                " error_msg TEXT NOT NULL)"
            )
            con.executemany(
                "INSERT INTO activity VALUES (?, ?, ?, ?, ?)",
                [
                    (1, "a", 100, 200, ""),
                    (2, "a", 200, 503, "starting a failed"),
                    (3, "b", 150, 200, ""),
                ],
            )
            con.commit()
            con.close()

            latest = scan.ActivityMetrics(str(path)).latest()

            self.assertEqual(latest["a"]["id"], 2)
            self.assertEqual(latest["a"]["status"], 503)
            self.assertIn("starting a failed", latest["a"]["error"])
            self.assertEqual(latest["b"]["id"], 3)


if __name__ == "__main__":
    unittest.main()
