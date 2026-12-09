from __future__ import annotations

import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from fit import GIB, expert_share, fit_model, kv_bytes  # noqa: E402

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

    def test_gpu_reports_context_range(self) -> None:
        decision = fit_model(META, int(9 * GIB), resources(12, 32), DEFAULTS, {})
        self.assertEqual(decision["device"], "gpu")
        self.assertEqual(decision["reason_code"], "fits_vram")
        self.assertEqual(decision["ctx_min"], 4096)
        self.assertGreaterEqual(decision["context"], decision["ctx_min"])
        self.assertLessEqual(decision["context"], decision["ctx_max"])
        self.assertLess(decision["ctx_max"], 32768)
        self.assertGreaterEqual(decision["need_bytes_max"], decision["need_bytes_min"])

    def test_ctx_max_is_the_largest_fitting_context(self) -> None:
        size = int(9 * GIB)
        budget = int(12 * GIB) - DEFAULTS["vram_reserve_bytes"]
        overhead = DEFAULTS["gpu_overhead_bytes"]

        decision = fit_model(META, size, resources(12, 32), DEFAULTS, {})
        ctx_max = decision["ctx_max"]
        self.assertLessEqual(
            size + kv_bytes(META, ctx_max, "q8_0") + overhead, budget
        )
        self.assertGreater(
            size + kv_bytes(META, ctx_max + 1, "q8_0") + overhead, budget
        )
        self.assertLessEqual(decision["context"], ctx_max)
        self.assertEqual(
            decision["need_bytes_max"],
            size + kv_bytes(META, ctx_max, "q8_0") + overhead,
        )

    def test_strategies_are_ordered(self) -> None:
        decision = fit_model(META, int(9 * GIB), resources(12, 32), DEFAULTS, {})
        self.assertEqual(
            [item["device"] for item in decision["strategies"]],
            ["gpu", "hybrid", "cpu"],
        )
        gpu, hybrid, cpu = decision["strategies"]
        self.assertTrue(gpu["fits"])
        self.assertTrue(cpu["fits"])
        self.assertFalse(hybrid["auto"])
        self.assertEqual(gpu["reason_code"], "fits")

    def test_cpu_fallback_explains_vram_refusal(self) -> None:
        decision = fit_model(META, int(20 * GIB), resources(12, 32), DEFAULTS, {})
        self.assertEqual(decision["device"], "cpu")
        self.assertEqual(decision["verdict"], "slow")
        self.assertEqual(decision["reason_code"], "fits_ram_only")
        gpu = decision["strategies"][0]
        self.assertFalse(gpu["fits"])
        self.assertEqual(gpu["reason_code"], "insufficient_vram")

    def test_too_big_is_machine_readable(self) -> None:
        decision = fit_model(META, int(200 * GIB), resources(12, 32), DEFAULTS, {})
        self.assertEqual(decision["verdict"], "too_big")
        self.assertEqual(decision["reason_code"], "insufficient_memory")
        self.assertEqual(decision["ctx_max"], 0)
        self.assertGreater(decision["need_bytes_min"], 0)
        self.assertTrue(all(not item["fits"] for item in decision["strategies"]))

    def test_forced_cpu_has_its_own_code(self) -> None:
        decision = fit_model(
            META, int(4 * GIB), resources(24, 32), DEFAULTS, {"device": "cpu"}
        )
        self.assertEqual(decision["reason_code"], "forced_cpu")

    def test_no_accelerator_marks_gpu_strategy(self) -> None:
        decision = fit_model(META, int(4 * GIB), resources(0, 32), DEFAULTS, {})
        self.assertEqual(decision["device"], "cpu")
        self.assertEqual(decision["reason_code"], "fits_ram_only")
        self.assertEqual(
            decision["strategies"][0]["reason_code"], "no_accelerator"
        )

    def test_forced_hybrid(self) -> None:
        decision = fit_model(
            META, int(30 * GIB), resources(12, 32), DEFAULTS, {"device": "hybrid"}
        )
        self.assertEqual(decision["device"], "hybrid")
        self.assertEqual(decision["reason_code"], "forced_hybrid")

    def test_too_big_suggests_q4_cache_and_cpu(self) -> None:
        decision = fit_model(META, int(29.25 * GIB), resources(12, 32), DEFAULTS, {})
        self.assertEqual(decision["verdict"], "too_big")
        self.assertIn("kv_cache: q4_0", decision["suggestions"])
        self.assertIn("device: cpu", decision["suggestions"])

    def test_forced_gpu_suggests_cpu(self) -> None:
        decision = fit_model(
            META, int(20 * GIB), resources(12, 32), DEFAULTS, {"device": "gpu"}
        )
        self.assertEqual(decision["verdict"], "too_big")
        self.assertIn("device: cpu", decision["suggestions"])


MOE_META = {
    **META,
    "expert_count": 64,
    "expert_used_count": 4,
    "tensor_count": 100,
    "tensor_elements": 1000,
    "expert_elements": 800,
}


class StrataFitTests(unittest.TestCase):
    def test_streams_experts_from_ram(self) -> None:
        decision = fit_model(
            MOE_META, int(70 * GIB), resources(16, 64), DEFAULTS, {"engine": "strata"}
        )
        self.assertEqual(decision["engine"], "strata")
        self.assertEqual(decision["device"], "streamed")
        self.assertEqual(decision["verdict"], "streamed")
        self.assertEqual(decision["reason_code"], "fits_streamed_experts")
        self.assertEqual(
            [item["device"] for item in decision["strategies"]],
            ["gpu", "streamed", "cpu"],
        )
        streamed = decision["strategies"][1]
        self.assertTrue(streamed["fits"])
        self.assertEqual(streamed["expert_bytes"], int(70 * GIB * 0.8))
        self.assertLess(decision["vram_need_bytes"], decision["ram_need_bytes"])
        self.assertEqual(decision["ram_need_bytes"], streamed["expert_bytes"])

    def test_streamed_context_stays_inside_vram(self) -> None:
        size = int(70 * GIB)
        decision = fit_model(
            MOE_META, size, resources(16, 64), DEFAULTS, {"engine": "strata"}
        )
        streamed = decision["strategies"][1]
        budget = int(16 * GIB) - DEFAULTS["vram_reserve_bytes"]
        resident = size - streamed["expert_bytes"]
        ctx_max = decision["ctx_max"]
        self.assertLessEqual(
            resident + kv_bytes(MOE_META, ctx_max, "q8_0") + DEFAULTS["gpu_overhead_bytes"],
            budget,
        )
        self.assertGreater(
            resident
            + kv_bytes(MOE_META, ctx_max + 1, "q8_0")
            + DEFAULTS["gpu_overhead_bytes"],
            budget,
        )

    def test_streamed_engram_is_excluded_from_weights_and_total(self) -> None:
        metadata = {
            **MOE_META,
            "context_length": 131072,
            "per_layer_token_embd_elements": 200,
            "per_layer_token_embd_bytes": int(10 * GIB),
        }
        decision = fit_model(
            metadata,
            int(70 * GIB),
            resources(16, 64),
            DEFAULTS,
            {"engine": "strata", "context": 131072},
        )
        self.assertEqual(decision["device"], "streamed")
        streamed = decision["strategies"][1]
        self.assertEqual(streamed["streamed_bytes"], int(10 * GIB))
        self.assertEqual(streamed["expert_bytes"], int(60 * GIB))
        self.assertEqual(streamed["resident_bytes"], 0)
        self.assertEqual(decision["context"], 131072)
        self.assertEqual(expert_share(metadata), 1.0)

    def test_dense_model_is_unlaunchable_on_strata(self) -> None:
        decision = fit_model(
            META, int(9 * GIB), resources(16, 64), DEFAULTS, {"engine": "strata"}
        )
        self.assertEqual(decision["verdict"], "unlaunchable")
        self.assertEqual(decision["reason_code"], "strata_requires_moe")
        self.assertTrue(decision["suggestions"])

    def test_moe_that_still_fits_vram_uses_gpu(self) -> None:
        decision = fit_model(
            MOE_META, int(9 * GIB), resources(16, 64), DEFAULTS, {"engine": "strata"}
        )
        self.assertEqual(decision["device"], "gpu")
        self.assertEqual(decision["reason_code"], "fits_vram")

    def test_moe_larger_than_total_memory_is_too_big(self) -> None:
        decision = fit_model(
            MOE_META, int(150 * GIB), resources(16, 64), DEFAULTS, {"engine": "strata"}
        )
        self.assertEqual(decision["verdict"], "too_big")
        streamed = decision["strategies"][1]
        self.assertFalse(streamed["fits"])
        self.assertEqual(streamed["reason_code"], "insufficient_total_memory")

    def test_streamed_is_not_offered_to_llama_cpp(self) -> None:
        decision = fit_model(MOE_META, int(70 * GIB), resources(16, 64), DEFAULTS, {})
        self.assertEqual(decision["engine"], "llama")
        self.assertNotIn("streamed", [item["device"] for item in decision["strategies"]])

    def test_strata_ignores_a_forced_device(self) -> None:
        decision = fit_model(
            MOE_META,
            int(70 * GIB),
            resources(16, 64),
            DEFAULTS,
            {"engine": "strata", "device": "cpu"},
        )
        self.assertEqual(decision["device"], "streamed")


if __name__ == "__main__":
    unittest.main()
