"""Minimal GGUF metadata reader.

Reads the header, metadata key/value pairs and tensor descriptors. Tensor data
is never touched. Large arrays (tokenizer vocabularies, merges) are skipped
with seeks, so parsing a 20 GB model takes milliseconds and constant memory.

Only the fields the scanner needs are extracted: architecture, layer/head
counts, context length, expert count, chat template presence, pooling, and the
share of tensor elements that belong to MoE experts. The element share is
quantization-agnostic: it is used as an estimate of how much of a file can stay
in RAM while the rest is paged, not as an exact byte count.
"""

from __future__ import annotations

import struct
from pathlib import Path
from typing import Any

GGUF_MAGIC = b"GGUF"
SUPPORTED_VERSIONS = {2, 3}

# GGUF metadata value types.
T_UINT8, T_INT8, T_UINT16, T_INT16 = 0, 1, 2, 3
T_UINT32, T_INT32, T_FLOAT32, T_BOOL = 4, 5, 6, 7
T_STRING, T_ARRAY = 8, 9
T_UINT64, T_INT64, T_FLOAT64 = 10, 11, 12

_SCALAR_FORMATS = {
    T_UINT8: "<B",
    T_INT8: "<b",
    T_UINT16: "<H",
    T_INT16: "<h",
    T_UINT32: "<I",
    T_INT32: "<i",
    T_FLOAT32: "<f",
    T_BOOL: "<?",
    T_UINT64: "<Q",
    T_INT64: "<q",
    T_FLOAT64: "<d",
}

_FIXED_SIZE = {
    T_UINT8: 1,
    T_INT8: 1,
    T_UINT16: 2,
    T_INT16: 2,
    T_UINT32: 4,
    T_INT32: 4,
    T_FLOAT32: 4,
    T_BOOL: 1,
    T_UINT64: 8,
    T_INT64: 8,
    T_FLOAT64: 8,
}

MAX_STRING_BYTES = 64 * 1024 * 1024
MAX_KV_COUNT = 1_000_000
MAX_TENSOR_COUNT = 200_000
MAX_TENSOR_DIMS = 8
# llama.cpp names MoE expert tensors blk.<n>.ffn_{gate,up,down}_exps.weight.
EXPERT_TENSOR_MARKERS = ("_exps",)
# Qwen4 keeps a large engram on the SSD; Strata pages it separately from VRAM
# and RAM. The scanner needs its byte size to keep the fit honest.
PER_LAYER_TOKEN_EMBD_MARKER = "per_layer_token_embd"
_SKIPPED = object()


class GGUFFormatError(ValueError):
    """Raised when a file is not a readable GGUF."""


class _Reader:
    def __init__(self, f):
        self.f = f

    def read(self, n: int) -> bytes:
        data = self.f.read(n)
        if len(data) != n:
            raise GGUFFormatError("truncated GGUF file")
        return data

    def u32(self) -> int:
        return struct.unpack("<I", self.read(4))[0]

    def u64(self) -> int:
        return struct.unpack("<Q", self.read(8))[0]

    def string(self) -> str:
        n = self.u64()
        if n > MAX_STRING_BYTES:
            raise GGUFFormatError(f"string too large: {n} bytes")
        return self.read(n).decode("utf-8", "replace")

    def skip(self, n: int) -> None:
        self.f.seek(n, 1)


def _read_scalar(r: _Reader, vtype: int) -> Any:
    fmt = _SCALAR_FORMATS.get(vtype)
    if fmt is None:
        raise GGUFFormatError(f"unsupported scalar type {vtype}")
    size = struct.calcsize(fmt)
    return struct.unpack(fmt, r.read(size))[0]


def _skip_array(r: _Reader, element_type: int, count: int) -> None:
    if element_type in _FIXED_SIZE:
        r.skip(_FIXED_SIZE[element_type] * count)
    elif element_type == T_STRING:
        for _ in range(count):
            r.skip(r.u64())
    elif element_type == T_ARRAY:
        for _ in range(count):
            nested_type = r.u32()
            nested_count = r.u64()
            _skip_array(r, nested_type, nested_count)
    else:
        raise GGUFFormatError(f"unsupported array element type {element_type}")


def _read_value(r: _Reader, vtype: int, key: str) -> Any:
    if vtype in _SCALAR_FORMATS:
        return _read_scalar(r, vtype)
    if vtype == T_STRING:
        return r.string()
    if vtype == T_ARRAY:
        element_type = r.u32()
        count = r.u64()
        # Per-layer arrays such as attention.head_count_kv are small. Read
        # those; skip vocabularies, merges and other multi-megabyte arrays.
        if count <= 2048 and element_type in _SCALAR_FORMATS:
            return [_read_scalar(r, element_type) for _ in range(count)]
        if count <= 64 and element_type == T_STRING:
            return [r.string() for _ in range(count)]
        _skip_array(r, element_type, count)
        return _SKIPPED
    raise GGUFFormatError(f"unsupported metadata type {vtype} for {key!r}")


def _first(meta: dict[str, Any], suffix: str, arch: str) -> Any:
    if arch:
        exact = meta.get(f"{arch}.{suffix}")
        if exact is not None:
            return exact
    for key, value in meta.items():
        if key.endswith("." + suffix):
            return value
    return None


def _as_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float)):
        return int(value)
    return None


def extract(
    meta: dict[str, Any],
    tensor_count: int = 0,
    tensor_elements: int = 0,
    expert_elements: int = 0,
    per_layer_token_embd_elements: int = 0,
    per_layer_token_embd_bytes: int = 0,
) -> dict[str, Any]:
    arch = str(meta.get("general.architecture") or "")
    layers = _as_int(_first(meta, "block_count", arch))
    heads = _as_int(_first(meta, "attention.head_count", arch))
    embedding = _as_int(_first(meta, "embedding_length", arch))
    context = _as_int(_first(meta, "context_length", arch))
    experts = _as_int(_first(meta, "expert_count", arch))
    experts_used = _as_int(_first(meta, "expert_used_count", arch))
    key_length = _as_int(_first(meta, "attention.key_length", arch))
    sliding_window = _as_int(_first(meta, "attention.sliding_window", arch))
    pooling = _first(meta, "pooling_type", arch)

    kv_heads = _first(meta, "attention.head_count_kv", arch)
    if isinstance(kv_heads, list):
        kv_heads = [_as_int(v) for v in kv_heads if _as_int(v) is not None]
    else:
        kv_heads = _as_int(kv_heads)

    if key_length is None and embedding and heads:
        key_length = embedding // heads

    chat_template = meta.get("tokenizer.chat_template")
    if chat_template is None:
        chat_template = meta.get("tokenizer.chat_template.default")
    if chat_template is None and meta.get("tokenizer.chat_templates"):
        chat_template = "present"

    return {
        "architecture": arch or None,
        "name": meta.get("general.name"),
        "layers": layers,
        "heads": heads,
        "kv_heads": kv_heads,
        "embedding_length": embedding,
        "head_dim": key_length,
        "context_length": context,
        "expert_count": experts,
        "expert_used_count": experts_used,
        "sliding_window": sliding_window,
        "pooling_type": pooling,
        "has_chat_template": chat_template is not None,
        "file_type": meta.get("general.file_type"),
        "metadata_keys": len(meta),
        "tensor_count": tensor_count,
        "tensor_elements": tensor_elements,
        "expert_elements": expert_elements,
        "per_layer_token_embd_elements": per_layer_token_embd_elements,
        "per_layer_token_embd_bytes": per_layer_token_embd_bytes,
    }


def parse_gguf(path: str | Path) -> dict[str, Any]:
    """Parse a GGUF file and return the fields the scanner uses."""
    with open(path, "rb") as f:
        r = _Reader(f)
        if r.read(4) != GGUF_MAGIC:
            raise GGUFFormatError("not a GGUF file (bad magic)")
        version = r.u32()
        if version not in SUPPORTED_VERSIONS:
            raise GGUFFormatError(f"unsupported GGUF version {version}")
        tensor_count = r.u64()
        if tensor_count > MAX_TENSOR_COUNT:
            raise GGUFFormatError(f"unreasonable tensor count: {tensor_count}")
        kv_count = r.u64()
        if kv_count > MAX_KV_COUNT:
            raise GGUFFormatError(f"unreasonable metadata count: {kv_count}")

        meta: dict[str, Any] = {}
        for _ in range(kv_count):
            key = r.string()
            vtype = r.u32()
            value = _read_value(r, vtype, key)
            if value is not _SKIPPED:
                meta[key] = value

        tensor_elements = 0
        expert_elements = 0
        per_layer_token_embd_elements = 0
        descriptors: list[tuple[str, int]] = []
        for _ in range(tensor_count):
            name = r.string()
            n_dims = r.u32()
            if n_dims > MAX_TENSOR_DIMS:
                raise GGUFFormatError(f"unreasonable tensor rank: {n_dims}")
            elements = 1
            for _ in range(n_dims):
                elements *= r.u64()
            r.u32()  # ggml type, unused for the element share
            offset = r.u64()  # data offset, relative to the tensor data section
            tensor_elements += elements
            if any(marker in name for marker in EXPERT_TENSOR_MARKERS):
                expert_elements += elements
            if PER_LAYER_TOKEN_EMBD_MARKER in name:
                per_layer_token_embd_elements += elements
            descriptors.append((name, offset))

        # The tensor data section starts after the descriptor table, aligned to
        # general.alignment (32 by default). Deriving byte sizes from offsets
        # keeps this parser independent of the ggml type table.
        alignment = int(meta.get("general.alignment") or 32)
        data_start = r.f.tell()
        if alignment > 1:
            data_start = (data_start + alignment - 1) // alignment * alignment
        file_size = Path(path).stat().st_size
        per_layer_token_embd_bytes = 0
        previous_offset = 0
        previous_name = ""
        # Offsets are relative to data_start and should be monotonic. Sorting
        # makes the calculation robust to unusual descriptor order.
        for name, offset in sorted(descriptors, key=lambda item: item[1]):
            if previous_name and PER_LAYER_TOKEN_EMBD_MARKER in previous_name:
                per_layer_token_embd_bytes += max(0, offset - previous_offset)
            previous_name = name
            previous_offset = offset
        if previous_name and PER_LAYER_TOKEN_EMBD_MARKER in previous_name:
            end = max(0, file_size - data_start)
            per_layer_token_embd_bytes += max(0, end - previous_offset)

    return extract(
        meta,
        tensor_count,
        tensor_elements,
        expert_elements,
        per_layer_token_embd_elements,
        per_layer_token_embd_bytes,
    )

