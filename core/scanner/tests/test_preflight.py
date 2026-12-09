from __future__ import annotations

import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from preflight import build_preflight, http_status  # noqa: E402

GIB = 1024 ** 3


def model(**overrides):
    base = {
        "id": "demo",
        "verdict": "fits",
        "device": "gpu",
        "context": 16384,
        "ctx_min": 4096,
        "ctx_max": 21588,
        "need_bytes_min": 10 * GIB,
        "budget_bytes": 12 * GIB,
        "reason": "fits VRAM up to 21588 tokens",
        "reason_code": "fits_vram",
        "suggestions": [],
        "strategies": [
            {"device": "gpu", "budget_bytes": 12 * GIB, "fits": True},
            {"device": "cpu", "budget_bytes": 30 * GIB, "fits": True},
        ],
    }
    base.update(overrides)
    return base


class PreflightTests(unittest.TestCase):
    def test_ok(self) -> None:
        result = build_preflight(model(), "demo")
        self.assertTrue(result["ok"])
        self.assertEqual(result["code"], "ok")
        self.assertIn("gpu", result["message"])
        self.assertEqual(result["details"]["ctx_max"], 21588)

    def test_missing_model(self) -> None:
        result = build_preflight(None, "ghost")
        self.assertFalse(result["ok"])
        self.assertEqual(result["code"], "model_missing")
        self.assertTrue(result["suggestions"])

    def test_gguf_error(self) -> None:
        result = build_preflight(
            model(verdict="error", reason="bad header", suggestions=[]), "demo"
        )
        self.assertEqual(result["code"], "gguf_invalid")
        self.assertIn("bad header", result["message"])
        self.assertTrue(result["suggestions"])

    def test_vram_insufficient(self) -> None:
        result = build_preflight(
            model(
                verdict="too_big",
                context=4096,
                ctx_max=0,
                need_bytes_min=40 * GIB,
                budget_bytes=0,
                suggestions=["kv_cache: q4_0", "device: cpu"],
                strategies=[
                    {"device": "gpu", "budget_bytes": 12 * GIB, "fits": False},
                    {"device": "cpu", "budget_bytes": 30 * GIB, "fits": False},
                ],
            ),
            "demo",
        )
        self.assertEqual(result["code"], "vram_insufficient")
        self.assertEqual(result["details"]["vram_budget_bytes"], 12 * GIB)
        self.assertEqual(result["details"]["ram_budget_bytes"], 30 * GIB)
        self.assertIn("kv_cache: q4_0", result["suggestions"])

    def test_ram_insufficient_without_gpu(self) -> None:
        result = build_preflight(
            model(
                verdict="too_big",
                need_bytes_min=40 * GIB,
                strategies=[
                    {"device": "gpu", "budget_bytes": 0, "fits": False},
                    {"device": "cpu", "budget_bytes": 30 * GIB, "fits": False},
                ],
            ),
            "demo",
        )
        self.assertEqual(result["code"], "ram_insufficient")

    def test_engine_unavailable(self) -> None:
        result = build_preflight(model(), "demo", engine_ok=False)
        self.assertFalse(result["ok"])
        self.assertEqual(result["code"], "engine_unavailable")
        self.assertTrue(result["suggestions"])

    def test_streamed_model_is_ok(self) -> None:
        result = build_preflight(
            model(
                engine="strata",
                verdict="streamed",
                device="streamed",
                context=131072,
                ctx_max=131072,
                reason_code="fits_streamed_experts",
                strategies=[
                    {"device": "gpu", "budget_bytes": 15 * GIB, "fits": False},
                    {
                        "device": "streamed",
                        "budget_bytes": 15 * GIB,
                        "fits": True,
                        "expert_bytes": 56 * GIB,
                        "resident_bytes": 14 * GIB,
                    },
                    {"device": "cpu", "budget_bytes": 62 * GIB, "fits": False},
                ],
            ),
            "demo",
        )
        self.assertTrue(result["ok"])
        self.assertEqual(result["code"], "ok")
        self.assertEqual(result["details"]["engine"], "strata")
        self.assertIn("experts from RAM", result["message"])

    def test_unlaunchable_reports_the_reason(self) -> None:
        result = build_preflight(
            model(
                engine="strata",
                verdict="unlaunchable",
                device="unlaunchable",
                reason="engine: strata needs strata_cmd in config/defaults.yaml",
                reason_code="strata_cmd_unset",
                suggestions=["set strata_cmd in config/defaults.yaml"],
            ),
            "demo",
        )
        self.assertFalse(result["ok"])
        self.assertEqual(result["code"], "strata_cmd_unset")
        self.assertIn("strata_cmd", result["message"])
        self.assertEqual(http_status(result["code"]), 409)

    def test_streamed_refusal_reports_expert_bytes(self) -> None:
        result = build_preflight(
            model(
                engine="strata",
                verdict="too_big",
                need_bytes_min=150 * GIB,
                strategies=[
                    {"device": "gpu", "budget_bytes": 15 * GIB, "fits": False},
                    {
                        "device": "streamed",
                        "budget_bytes": 15 * GIB,
                        "fits": False,
                        "expert_bytes": 120 * GIB,
                        "resident_bytes": 30 * GIB,
                    },
                    {"device": "cpu", "budget_bytes": 62 * GIB, "fits": False},
                ],
            ),
            "demo",
        )
        self.assertEqual(result["code"], "vram_insufficient")
        self.assertEqual(result["details"]["expert_bytes"], 120 * GIB)
        self.assertIn("experts", result["message"])

    def test_http_status(self) -> None:
        self.assertEqual(http_status("ok"), 200)
        self.assertEqual(http_status("model_missing"), 404)
        self.assertEqual(http_status("vram_insufficient"), 409)


if __name__ == "__main__":
    unittest.main()
