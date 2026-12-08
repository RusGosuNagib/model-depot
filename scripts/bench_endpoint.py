#!/usr/bin/env python3
"""Measure prefill, time-to-first-token and decode on an OpenAI endpoint.

The same script talks to llama.cpp (through llama-swap) and to Strata, so the
two runs differ only in the engine. It sends a prompt of the requested size,
streams the reply and records the timings of the first and last content chunk.

Usage:
    python3 scripts/bench_endpoint.py --label llamacpp --model qwen4 \
        --contexts 4096,32768,65536,131072 --reps 3
    python3 scripts/bench_endpoint.py --label strata --model iq3_s \
        --base-url http://127.0.0.1:8080/v1 --api-key "$KEY" --csv strata.csv

Prompt size is approximate: the script sizes the text, then reports the real
``prompt_tokens`` from the response. Compare engines by that number, not by the
requested one. ``--contexts`` is the context budget per request: the script
leaves room for the reply. Every request starts with a random tag so prefix
caching cannot hide the prefill cost. Run one engine per invocation; nothing
else should use the GPU.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
import urllib.error
import urllib.request
import uuid

FILLER = (
    "The quick brown fox jumps over the lazy dog while the depot serves one "
    "model at a time. "
)


def build_text(tokens: int) -> str:
    # English text is roughly four characters per token; the exact count is
    # read back from the response. A unique tag at the front defeats prefix
    # caching, which would otherwise make repeated prefill look free.
    target = max(1, tokens) * 4
    body = (FILLER * (target // len(FILLER) + 1))[:target]
    return f"[run {uuid.uuid4().hex}] {body}"


def post(url: str, body: dict, key: str | None, timeout: float):
    data = json.dumps(body).encode("utf-8")
    request = urllib.request.Request(url, data=data, method="POST")
    request.add_header("Content-Type", "application/json")
    if key:
        request.add_header("Authorization", f"Bearer {key}")
    return urllib.request.urlopen(request, timeout=timeout)


def one_run(args, tokens: int) -> dict:
    url = args.base_url.rstrip("/") + "/chat/completions"
    body = {
        "model": args.model,
        "messages": [
            {
                "role": "user",
                "content": build_text(max(1, tokens - args.max_tokens))
                + "\n\nReply with the single word OK.",
            }
        ],
        "max_tokens": args.max_tokens,
        "temperature": 0,
        "stream": True,
        "stream_options": {"include_usage": True},
    }

    row = {
        "label": args.label,
        "model": args.model,
        "requested_tokens": tokens,
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "ttft_s": 0.0,
        "prefill_tps": 0.0,
        "decode_tps": 0.0,
        "total_s": 0.0,
        "ok": False,
        "error": "",
    }

    started = time.perf_counter()
    first = None
    last = None
    chunks = 0
    usage = {}
    try:
        with post(url, body, args.api_key, args.timeout) as response:
            for raw in response:
                line = raw.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                payload = line[5:].strip()
                if payload == "[DONE]":
                    break
                try:
                    chunk = json.loads(payload)
                except json.JSONDecodeError:
                    continue
                if chunk.get("usage"):
                    usage = chunk["usage"]
                for choice in chunk.get("choices") or []:
                    if (choice.get("delta") or {}).get("content"):
                        now = time.perf_counter()
                        if first is None:
                            first = now
                        last = now
                        chunks += 1
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        row["error"] = str(exc)
        row["total_s"] = round(time.perf_counter() - started, 3)
        return row

    total = time.perf_counter() - started
    row["total_s"] = round(total, 3)
    row["prompt_tokens"] = int(usage.get("prompt_tokens") or 0)
    # Some servers do not send usage with a stream; count content chunks then.
    row["completion_tokens"] = int(usage.get("completion_tokens") or chunks)

    if first is None:
        row["error"] = "no content in the stream"
        return row

    row["ok"] = True
    row["ttft_s"] = round(first - started, 3)
    if row["prompt_tokens"] and row["ttft_s"] > 0:
        row["prefill_tps"] = round(row["prompt_tokens"] / row["ttft_s"], 1)

    generated = max(0, row["completion_tokens"] - 1)
    window = (last - first) if last is not None else 0.0
    if generated and window > 0:
        row["decode_tps"] = round(generated / window, 1)
    return row


def median(rows: list[dict], field: str) -> float:
    values = [row[field] for row in rows if row["ok"]]
    return round(statistics.median(values), 1) if values else 0.0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8080/v1")
    parser.add_argument("--api-key", default=None)
    parser.add_argument("--model", required=True)
    parser.add_argument("--label", default="engine", help="name for the CSV rows")
    parser.add_argument("--contexts", default="4096,32768,65536,131072")
    parser.add_argument("--reps", type=int, default=3)
    parser.add_argument("--warmup", type=int, default=1)
    parser.add_argument("--max-tokens", type=int, default=128)
    parser.add_argument("--timeout", type=float, default=1800.0)
    parser.add_argument("--csv", default=None)
    args = parser.parse_args()

    sizes = [int(piece) for piece in args.contexts.split(",") if piece.strip()]
    rows: list[dict] = []
    handle = open(args.csv, "w", encoding="utf-8") if args.csv else None
    columns = [
        "label",
        "model",
        "requested_tokens",
        "prompt_tokens",
        "completion_tokens",
        "ttft_s",
        "prefill_tps",
        "decode_tps",
        "total_s",
        "ok",
        "error",
    ]
    if handle:
        handle.write(",".join(columns) + "\n")

    try:
        for tokens in sizes:
            for _ in range(max(0, args.warmup)):
                one_run(args, tokens)
            current = [one_run(args, tokens) for _ in range(max(1, args.reps))]
            rows.extend(current)
            if handle:
                for row in current:
                    handle.write(",".join(str(row[key]) for key in columns) + "\n")
                    handle.flush()
            good = [row for row in current if row["ok"]]
            failed = len(current) - len(good)
            print(
                f"{tokens:>7} requested | {median(good, 'prompt_tokens'):>7.0f} prompt | "
                f"ttft {median(good, 'ttft_s'):>7.2f}s | "
                f"prefill {median(good, 'prefill_tps'):>7.1f} t/s | "
                f"decode {median(good, 'decode_tps'):>6.1f} t/s"
                + (f" | {failed} failed" if failed else ""),
                flush=True,
            )
    finally:
        if handle:
            handle.close()

    failures = sum(1 for row in rows if not row["ok"])
    print(f"\n{len(rows) - failures}/{len(rows)} runs ok")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
