#!/usr/bin/env python3
"""Print the GGUF header facts the comparison needs.

Reads only the metadata section (no tensors, no tokenizer rows are decoded
past their length) and prints the architecture, trained context, layer and
expert counts. Usage:

    python3 scripts/gguf_info.py model.gguf
"""

from __future__ import annotations

import struct
import sys

SCALAR = {0: 1, 1: 1, 2: 2, 3: 2, 4: 4, 5: 4, 6: 4, 7: 1, 10: 8, 11: 8, 12: 8}
INTERESTING = (
    "general.architecture",
    "general.name",
    ".context_length",
    ".block_count",
    ".expert_count",
    ".expert_used_count",
    ".embedding_length",
    ".attention.head_count",
    ".attention.head_count_kv",
    ".rope.freq_base",
)


def read_string(handle) -> str:
    (length,) = struct.unpack("<Q", handle.read(8))
    return handle.read(length).decode("utf-8", "replace")


def skip_value(handle, value_type: int) -> None:
    if value_type in SCALAR:
        handle.seek(SCALAR[value_type], 1)
    elif value_type == 8:
        (length,) = struct.unpack("<Q", handle.read(8))
        handle.seek(length, 1)
    elif value_type == 9:
        (element_type,) = struct.unpack("<I", handle.read(4))
        (count,) = struct.unpack("<Q", handle.read(8))
        if element_type in SCALAR:
            handle.seek(SCALAR[element_type] * count, 1)
        elif element_type == 8:
            for _ in range(count):
                (length,) = struct.unpack("<Q", handle.read(8))
                handle.seek(length, 1)
        else:
            raise ValueError(f"unsupported array element type {element_type}")
    else:
        raise ValueError(f"unknown value type {value_type}")


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    with open(sys.argv[1], "rb") as handle:
        magic = handle.read(4)
        if magic != b"GGUF":
            print(f"not a GGUF file: {magic!r}")
            return 1
        (version,) = struct.unpack("<I", handle.read(4))
        tensor_count, kv_count = struct.unpack("<QQ", handle.read(16))
        print(f"gguf version {version}, tensors {tensor_count}, kv {kv_count}")
        for _ in range(kv_count):
            key = read_string(handle)
            (value_type,) = struct.unpack("<I", handle.read(4))
            if value_type == 8:
                value = read_string(handle)
            elif value_type in (4, 5, 6):
                raw = handle.read(4)
                value = struct.unpack("<I", raw)[0]
            elif value_type == 10:
                value = struct.unpack("<Q", handle.read(8))[0]
            elif value_type == 0:
                value = handle.read(1)[0]
            else:
                skip_value(handle, value_type)
                continue
            if any(key.endswith(part) or key == part for part in INTERESTING):
                print(f"{key} = {value}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
