#!/usr/bin/env python3
"""Quality checks for the Strata vs llama.cpp comparison.

Runs the five tests from docs/STRATA-TEST.md section 5 against an
OpenAI-compatible endpoint: a single tool call, two tool calls in one turn,
a needle at 64k/128k, a small coding task and a Russian answer without CJK
characters. Each test is repeated and the pass count is printed.

Usage:
    python3 scripts/quality_check.py --base-url http://127.0.0.1:8080/v1 \
        --model qwen4 --reps 3 --needle 65536,131072
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import urllib.error
import urllib.request

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "get_weather",
            "description": "Current weather for one city",
            "parameters": {
                "type": "object",
                "properties": {"city": {"type": "string"}},
                "required": ["city"],
            },
        },
    }
]

FILLER = (
    "The depot keeps one model loaded at a time and swaps on demand. "
    "Requests arrive from agents, dashboards and the playground. "
    "Preflight refuses a model that cannot fit the current hardware. "
)

CJK = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]")
CODE_BLOCK = re.compile(r"```(?:python)?\s*(.*?)```", re.S)


def post(base: str, key: str | None, body: dict, timeout: float = 1800.0) -> dict:
    data = json.dumps(body).encode("utf-8")
    request = urllib.request.Request(base.rstrip("/") + "/chat/completions", data=data)
    request.add_header("Content-Type", "application/json")
    if key:
        request.add_header("Authorization", f"Bearer {key}")
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8", "replace"))


def message(result: dict) -> dict:
    choices = result.get("choices") or []
    return (choices[0].get("message") or {}) if choices else {}


def text_of(result: dict) -> str:
    msg = message(result)
    return msg.get("content") or ""


def tool_calls(result: dict) -> list[dict]:
    return message(result).get("tool_calls") or []


def arg_text(call: dict) -> str:
    function = call.get("function") or {}
    return str(function.get("arguments") or "")


def filler(chars: int) -> str:
    return (FILLER * (chars // len(FILLER) + 1))[:chars]


def needle_prompt(tokens: int, code: str) -> str:
    body = filler(max(1, tokens) * 4)
    half = len(body) // 2
    return (
        body[:half]
        + f"\nThe access code is {code}.\n"
        + body[half:]
        + "\n\nWhat is the access code? Reply with the number only."
    )


def run_code(source: str) -> tuple[bool, str]:
    """Execute generated code in a child process with a time limit."""
    try:
        completed = subprocess.run(
            [sys.executable, "-c", source],
            capture_output=True,
            text=True,
            timeout=20,
        )
    except subprocess.TimeoutExpired:
        return False, "timeout"
    if completed.returncode != 0:
        lines = (completed.stderr or "").strip().splitlines()
        return False, lines[-1] if lines else "failed"
    return True, ""


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8080/v1")
    parser.add_argument("--api-key", default=None)
    parser.add_argument("--model", required=True)
    parser.add_argument("--reps", type=int, default=3)
    parser.add_argument("--needle", default="65536,131072")
    parser.add_argument("--max-tokens", type=int, default=1024)
    parser.add_argument(
        "--needle-max-tokens",
        type=int,
        default=256,
        help="output budget for the needle; 64 is too small when the model thinks first",
    )
    args = parser.parse_args()

    def ask(content: str, tools: list | None = None, max_tokens: int | None = None) -> dict:
        body = {
            "model": args.model,
            "messages": [{"role": "user", "content": content}],
            "temperature": 0,
            "max_tokens": max_tokens or args.max_tokens,
        }
        if tools:
            body["tools"] = tools
        return post(args.base_url, args.api_key, body)

    results: list[tuple[str, bool, str]] = []

    def record(name: str, ok: bool, note: str = "") -> None:
        results.append((name, ok, note))
        print(f"  {'PASS' if ok else 'FAIL'}  {name}{('  ' + note) if note else ''}", flush=True)

    print("tool call", flush=True)
    for _ in range(args.reps):
        try:
            calls = tool_calls(ask(
                "What is the weather in Berlin? Use the get_weather tool.", TOOLS
            ))
            ok = bool(calls) and any(
                (c.get("function") or {}).get("name") == "get_weather"
                and "berlin" in arg_text(c).lower()
                for c in calls
            )
            record("tool call", ok, f"{len(calls)} calls")
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            record("tool call", False, str(exc))

    print("parallel tools", flush=True)
    for _ in range(args.reps):
        try:
            calls = tool_calls(ask(
                "Get the weather in Berlin and in Lisbon in one turn.", TOOLS
            ))
            joined = " ".join(arg_text(c).lower() for c in calls)
            ok = len(calls) >= 2 and "berlin" in joined and "lisbon" in joined
            record("parallel tools", ok, f"{len(calls)} calls")
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            record("parallel tools", False, str(exc))

    print("code", flush=True)
    for _ in range(args.reps):
        try:
            answer = text_of(ask(
                "Write a Python function kth_prime(k) with three asserts and no imports.",
                max_tokens=1200,
            ))
            blocks = CODE_BLOCK.findall(answer)
            source = blocks[0] if blocks else answer
            ok, note = run_code(source)
            record("code", ok, note)
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            record("code", False, str(exc))

    print("language", flush=True)
    for _ in range(args.reps):
        try:
            answer = text_of(ask("Answer in Russian: list three uses of a local LLM."))
            ok = bool(answer) and not CJK.search(answer) and bool(
                re.search(r"[\u0400-\u04ff]", answer)
            )
            record("language", ok, "cjk" if CJK.search(answer) else "")
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            record("language", False, str(exc))

    code = "4815162342"
    for tokens in [int(p) for p in args.needle.split(",") if p.strip()]:
        name = f"needle {tokens}"
        print(name, flush=True)
        for _ in range(args.reps):
            try:
                answer = text_of(ask(needle_prompt(tokens, code), max_tokens=args.needle_max_tokens))
                record(name, code in answer, answer.strip()[:40])
            except (urllib.error.URLError, OSError, TimeoutError) as exc:
                record(name, False, str(exc))

    total = len(results)
    passed = sum(1 for _, ok, _ in results if ok)
    print(f"\n{passed}/{total} passed")
    summary = {}
    for name, ok, _ in results:
        entry = summary.setdefault(name, [0, 0])
        entry[1] += 1
        if ok:
            entry[0] += 1
    print(json.dumps({k: f"{v[0]}/{v[1]}" for k, v in summary.items()}, ensure_ascii=False))
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())
