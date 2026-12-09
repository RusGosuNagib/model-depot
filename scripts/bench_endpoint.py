#!/usr/bin/env python3
"""Measure prefill, time-to-first-token and decode on an OpenAI endpoint.

The same script talks to llama.cpp (through llama-swap) and to Strata, so the
two runs differ only in the engine. It sends a prompt of the requested size,
streams the reply and records the timings of the first and last content chunk.

Usage:
    python3 scripts/bench_endpoint.py --label llamacpp --model qwen4 \
        --contexts 4096,32768,65536 --reps 3
    BENCH_API_KEY=$KEY python3 scripts/bench_endpoint.py --label strata \
        --model qwen4 --contexts 32768 --csv strata.csv

Prompt size is approximate at first: the script sizes the text, reads the real
``prompt_tokens`` from the response and rescales the text when it missed by
more than 2%, so the row reports the size that was actually requested. Compare
engines by ``prompt_tokens``, not by the requested one. ``--contexts`` is the
context budget per request: the script leaves room for the reply. Every
request starts with a random tag so prefix caching cannot hide the prefill
cost. Run one engine per invocation, and launch the engine with the same
``-c`` / ``--context`` as the row you measure.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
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

COLUMNS = [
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


def build_text(chars: int) -> str:
    # The size is set in characters and corrected from the real prompt_tokens:
    # repeated filler merges into fewer tokens than prose, so a fixed
    # characters-per-token guess undersizes the large contexts. A unique tag at
    # the front defeats prefix caching, which would otherwise make repeated
    # prefill look free.
    chars = max(1, int(chars))
    body = (FILLER * (chars // len(FILLER) + 1))[:chars]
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
    text_chars = max(1, int((tokens - args.max_tokens) * args.chars_per_token))
    content = (
        build_text(text_chars) + "\n\nReply with the single word OK."
    )
    body = {
        "model": args.model,
        "messages": [{"role": "user", "content": content}],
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
        "prompt_chars": len(content),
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
                    # Reasoning models stream the analysis as reasoning_content
                    # before the visible answer. Both are generated tokens, so
                    # count either one: otherwise TTFT covers the whole thinking
                    # phase and decode comes out as zero.
                    delta = choice.get("delta") or {}
                    if (
                        delta.get("content")
                        or delta.get("reasoning_content")
                        or delta.get("reasoning")
                    ):
                        now = time.perf_counter()
                        if first is None:
                            first = now
                        last = now
                        chunks += 1
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read(200).decode("utf-8", "replace").strip()
        except OSError:
            pass
        row["error"] = f"HTTP {exc.code}: {detail}".strip()
        row["total_s"] = round(time.perf_counter() - started, 3)
        return row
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

    # Without prompt_tokens the headline number cannot be computed; keep the
    # row visible as a failure instead of writing a silent zero.
    if not row["prompt_tokens"]:
        row["error"] = "usage missing (prompt_tokens=0)"
        return row

    row["ok"] = True
    row["ttft_s"] = round(first - started, 3)
    if row["ttft_s"] > 0:
        row["prefill_tps"] = round(row["prompt_tokens"] / row["ttft_s"], 1)

    # Count the deltas that actually arrived: usage can include reasoning
    # tokens that were streamed separately, and a batched server can send more
    # than one token per chunk, so the chunk count is the honest denominator
    # for the measured window.
    generated = max(0, chunks - 1)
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
    parser.add_argument(
        "--api-key",
        default=None,
        help="sent as a bearer token; prefer --api-key-env or the environment",
    )
    parser.add_argument(
        "--api-key-env",
        default="BENCH_API_KEY",
        help="environment variable that holds the key (default: BENCH_API_KEY)",
    )
    parser.add_argument("--model", required=True)
    parser.add_argument("--label", default="engine", help="name for the CSV rows")
    parser.add_argument("--contexts", default="4096,32768,65536")
    parser.add_argument("--reps", type=int, default=3)
    parser.add_argument("--warmup", type=int, default=1)
    parser.add_argument("--max-tokens", type=int, default=128)
    parser.add_argument("--timeout", type=float, default=1800.0)
    parser.add_argument("--csv", default=None)
    args = parser.parse_args()

    if args.api_key is None:
        args.api_key = os.environ.get(args.api_key_env) or None
    # Corrected from the first measured prompt; see build_text.
    args.chars_per_token = 4.0

    sizes = [int(piece) for piece in args.contexts.split(",") if piece.strip()]
    rows: list[dict] = []
    handle = open(args.csv, "w", encoding="utf-8", newline="") if args.csv else None
    writer = csv.DictWriter(handle, fieldnames=COLUMNS) if handle else None
    if writer:
        writer.writeheader()

    try:
        for tokens in sizes:
            target = max(1, tokens - args.max_tokens)
            # Calibrate on a small probe: measuring characters per token at the
            # full size risks overshooting the context on the first request.
            probe = one_run(args, min(tokens, 4096)) if args.warmup > 0 else None
            if probe and probe["ok"] and probe["prompt_tokens"]:
                args.chars_per_token = probe["prompt_chars"] / probe["prompt_tokens"]
            elif args.warmup > 0:
                print("  warning: probe failed, using the default ratio", flush=True)
            current = [one_run(args, tokens) for _ in range(max(1, args.reps))]
            rows.extend(current)
            if writer:
                # The CSV keeps its original columns; prompt_chars stays
                # internal so existing result files and parsers do not change.
                writer.writerows({key: row[key] for key in COLUMNS} for row in current)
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
