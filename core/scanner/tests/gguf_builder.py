"""Build tiny valid GGUF files for tests.

The scanner only reads the header and metadata, so a file with zero tensors is
enough. This keeps the repository free of binary fixtures.
"""

from __future__ import annotations

import struct
from pathlib import Path

UINT32 = 4
STRING = 8
ARRAY = 9


def _string(value: str) -> bytes:
    data = value.encode("utf-8")
    return struct.pack("<Q", len(data)) + data


def _kv_string(key: str, value: str) -> bytes:
    return _string(key) + struct.pack("<I", STRING) + _string(value)


def _kv_u32(key: str, value: int) -> bytes:
    return _string(key) + struct.pack("<I", UINT32) + struct.pack("<I", value)


def _kv_string_array(key: str, values: list[str]) -> bytes:
    body = _string(key) + struct.pack("<I", ARRAY)
    body += struct.pack("<I", STRING) + struct.pack("<Q", len(values))
    for value in values:
        body += _string(value)
    return body


def _tensor_info(name: str, dims: list[int]) -> bytes:
    """One GGUF v3 tensor descriptor: name, rank, dimensions, type, offset."""
    body = _string(name) + struct.pack("<I", len(dims))
    for dim in dims:
        body += struct.pack("<Q", dim)
    body += struct.pack("<I", 0)  # ggml type, unused by the scanner
    body += struct.pack("<Q", 0)  # data offset
    return body


def build_gguf(
    path: Path,
    *,
    architecture: str = "llama",
    layers: int = 4,
    heads: int = 8,
    kv_heads: int = 2,
    embedding: int = 512,
    context: int = 8192,
    chat_template: bool = True,
    vocab_size: int = 3000,
    tensors: list[tuple[str, list[int]]] | None = None,
    expert_count: int | None = None,
    expert_used_count: int | None = None,
) -> None:
    tensor_list = list(tensors or [])
    parts: list[bytes] = []
    parts.append(_kv_string("general.architecture", architecture))
    parts.append(_kv_string("general.name", "Test Model"))
    parts.append(_kv_u32(f"{architecture}.block_count", layers))
    parts.append(_kv_u32(f"{architecture}.attention.head_count", heads))
    parts.append(_kv_u32(f"{architecture}.attention.head_count_kv", kv_heads))
    parts.append(_kv_u32(f"{architecture}.embedding_length", embedding))
    parts.append(_kv_u32(f"{architecture}.context_length", context))
    if expert_count is not None:
        parts.append(_kv_u32(f"{architecture}.expert_count", expert_count))
    if expert_used_count is not None:
        parts.append(_kv_u32(f"{architecture}.expert_used_count", expert_used_count))
    if chat_template:
        parts.append(_kv_string("tokenizer.chat_template", "{{ messages }}"))
    # A deliberately large array: the parser must skip it with seeks.
    parts.append(
        _kv_string_array(
            "tokenizer.ggml.tokens", [f"token-{index}" for index in range(vocab_size)]
        )
    )

    descriptors = b"".join(_tensor_info(name, dims) for name, dims in tensor_list)
    header = b"GGUF" + struct.pack("<I", 3)
    header += struct.pack("<Q", len(tensor_list))  # tensor count
    header += struct.pack("<Q", len(parts))  # metadata count

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(header + b"".join(parts) + descriptors)
