from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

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
            self.assertIn("-ngl 0", rendered)
            self.assertIn("--jinja", rendered)
            self.assertIn("-c 8192", rendered)


if __name__ == "__main__":
    unittest.main()
