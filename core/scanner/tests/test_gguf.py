from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from gguf_builder import build_gguf  # noqa: E402
from gguf_meta import GGUFFormatError, parse_gguf  # noqa: E402


class GgufMetaTests(unittest.TestCase):
    def test_parses_geometry_and_skips_large_arrays(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "model.gguf"
            build_gguf(path, vocab_size=5000)
            meta = parse_gguf(path)

        self.assertEqual(meta["architecture"], "llama")
        self.assertEqual(meta["layers"], 4)
        self.assertEqual(meta["heads"], 8)
        self.assertEqual(meta["kv_heads"], 2)
        self.assertEqual(meta["embedding_length"], 512)
        self.assertEqual(meta["head_dim"], 64)
        self.assertEqual(meta["context_length"], 8192)
        self.assertTrue(meta["has_chat_template"])

    def test_rejects_non_gguf(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "model.gguf"
            path.write_bytes(b"NOPE")
            with self.assertRaises(GGUFFormatError):
                parse_gguf(path)

    def test_counts_expert_tensor_elements(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "moe.gguf"
            build_gguf(
                path,
                expert_count=8,
                tensors=[
                    ("token_embd.weight", [1000, 8]),
                    ("blk.0.attn_q.weight", [16, 16]),
                    ("blk.0.ffn_gate_exps.weight", [8, 16, 4]),
                    ("blk.0.ffn_up_exps.weight", [8, 16, 4]),
                    ("blk.0.ffn_down_exps.weight", [8, 16, 4]),
                    ("blk.0.ffn_gate_inp.weight", [16, 8]),
                ],
            )
            meta = parse_gguf(path)

        # The element share ignores quantization on purpose: 8000 embedding +
        # 256 attention + 128 router elements, and three 512-element experts.
        self.assertEqual(meta["tensor_count"], 6)
        self.assertEqual(meta["expert_elements"], 3 * 512)
        self.assertEqual(meta["tensor_elements"], 8000 + 256 + 128 + 3 * 512)
        self.assertEqual(meta["expert_count"], 8)

    def test_counts_per_layer_token_embd(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "engram.gguf"
            build_gguf(
                path,
                tensors=[("per_layer_token_embd.weight", [100, 2])],
            )
            meta = parse_gguf(path)

        self.assertEqual(meta["per_layer_token_embd_elements"], 200)
        self.assertIn("per_layer_token_embd_bytes", meta)



if __name__ == "__main__":
    unittest.main()
