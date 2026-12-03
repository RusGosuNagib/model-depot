from __future__ import annotations

import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from fit import GIB, fit_model, kv_bytes  # noqa: E402

META = {
    "layers": 40,
    "heads": 40,
    "kv_heads": 8,
    "embedding_length": 5120,
    "head_dim": 128,
    "context_length": 32768,
}

DEFAULTS = {
    "max_context": 32768,
    "min_context": 4096,
    "kv_cache": "q8_0",
    "vram_reserve_bytes": 768 * 1024 * 1024,
    "ram_reserve_bytes": 2 * GIB,
    "gpu_overhead_bytes": 512 * 1024 * 1024,
}


def resources(vram_gib: float, ram_gib: float) -> dict:
    return {
        "memory_model": "discrete",
        "system_memory_total_bytes": int(ram_gib * GIB),
        "system_memory_budget_bytes": int(ram_gib * GIB),
        "accelerator": {
            "vendor": "nvidia",
            "name": "test",
            "memory_total_bytes": int(vram_gib * GIB),
            "memory_free_bytes": int(vram_gib * GIB),
        },
    }


class FitTests(unittest.TestCase):
    def test_kv_cache_grows_with_context(self) -> None:
        small = kv_bytes(META, 8192, "q8_0")
        large = kv_bytes(META, 32768, "q8_0")
        self.assertGreater(large, small)
        self.assertGreater(small, 0)

    def test_fits_gpu(self) -> None:
        decision = fit_model(META, int(9 * GIB), resources(12, 32), DEFAULTS, {})
        self.assertEqual(decision["device"], "gpu")
        self.assertEqual(decision["verdict"], "fits")

    def test_falls_back_to_cpu(self) -> None:
        decision = fit_model(META, int(20 * GIB), resources(12, 32), DEFAULTS, {})
        self.assertEqual(decision["device"], "cpu")
        self.assertLessEqual(decision["context"], 32768)

    def test_too_big(self) -> None:
        decision = fit_model(META, int(200 * GIB), resources(12, 32), DEFAULTS, {})
        self.assertEqual(decision["device"], "too_big")
        self.assertEqual(decision["verdict"], "too_big")

    def test_forced_cpu(self) -> None:
        decision = fit_model(
            META, int(4 * GIB), resources(24, 32), DEFAULTS, {"device": "cpu"}
        )
        self.assertEqual(decision["device"], "cpu")


if __name__ == "__main__":
    unittest.main()
