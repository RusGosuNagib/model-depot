#!/usr/bin/env python3
"""Keep English and Russian documentation in sync.

The manifest records the SHA-256 of every English source at the moment its
Russian counterpart was last updated. `--check` fails when a source changed
without the pair being re-recorded, or when the structural shape (heading and
code-fence counts) drifted.

Workflow:
  1. Edit the English source.
  2. Update the Russian translation.
  3. python scripts/docs_sync.py --update
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = ROOT / "docs" / "translations.json"

PAIRS = [
    ("README.md", "README.ru.md"),
    ("AGENTS.md", "AGENTS.ru.md"),
    ("docs/PLATFORMS.md", "docs/PLATFORMS.ru.md"),
    ("docs/ADDING-A-MODEL.md", "docs/ADDING-A-MODEL.ru.md"),
    ("docs/MONITORING.md", "docs/MONITORING.ru.md"),
    ("docs/TROUBLESHOOTING.md", "docs/TROUBLESHOOTING.ru.md"),
    ("docs/BACKLOG.md", "docs/BACKLOG.ru.md"),
    ("docs/INSTALL.md", "docs/INSTALL.ru.md"),
    ("platforms/macos/README.md", "platforms/macos/README.ru.md"),
]

HEADING_RE = re.compile(r"^#{1,6}\s", re.MULTILINE)
FENCE_RE = re.compile(r"^```", re.MULTILINE)


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def shape(path: Path) -> tuple[int, int]:
    text = path.read_text(encoding="utf-8")
    return len(HEADING_RE.findall(text)), len(FENCE_RE.findall(text))


def load_manifest() -> dict[str, dict]:
    if not MANIFEST.exists():
        return {}
    try:
        data = json.loads(MANIFEST.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        print(f"error: {MANIFEST.relative_to(ROOT)} is not valid JSON: {exc}", file=sys.stderr)
        raise SystemExit(2)
    return {item.get("source"): item for item in data.get("pairs", []) if item.get("source")}


def write_manifest(pairs: list[dict]) -> None:
    MANIFEST.parent.mkdir(parents=True, exist_ok=True)
    MANIFEST.write_text(
        json.dumps({"version": 1, "pairs": pairs}, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )


def update() -> int:
    pairs = []
    failures = 0
    for source, translation in PAIRS:
        src = ROOT / source
        dst = ROOT / translation
        if not src.exists():
            print(f"[MISSING] {source}")
            failures += 1
            continue
        if not dst.exists():
            print(f"[MISSING] {translation} (translation of {source})")
            failures += 1
            continue
        source_shape = shape(src)
        translation_shape = shape(dst)
        if source_shape != translation_shape:
            print(
                f"[STRUCTURE] {translation}: headings/fences {translation_shape} "
                f"!= {source_shape} in {source}; finish the translation first"
            )
            failures += 1
            continue
        pairs.append(
            {
                "source": source,
                "translation": translation,
                "source_sha256": sha256(src),
            }
        )
    if failures:
        print(f"docs_sync: {failures} pair(s) need attention; manifest not updated", file=sys.stderr)
        return 1
    write_manifest(pairs)
    print(f"docs_sync: recorded {len(pairs)} pair(s) in {MANIFEST.relative_to(ROOT)}")
    return 0


def check() -> int:
    manifest = load_manifest()
    failures = 0
    for source, translation in PAIRS:
        src = ROOT / source
        dst = ROOT / translation
        if not src.exists():
            print(f"[FAIL] missing source: {source}")
            failures += 1
            continue
        if not dst.exists():
            print(f"[FAIL] missing translation: {translation}")
            failures += 1
            continue
        item = manifest.get(source)
        if not item:
            print(f"[FAIL] {source} is not in {MANIFEST.relative_to(ROOT)}; run --update")
            failures += 1
            continue
        if item.get("translation") != translation:
            print(
                f"[FAIL] {source}: manifest points at {item.get('translation')}, "
                f"expected {translation}"
            )
            failures += 1
        if sha256(src) != item.get("source_sha256"):
            print(
                f"[STALE] {source} changed; update {translation}, then run "
                f"python scripts/docs_sync.py --update"
            )
            failures += 1
        source_shape = shape(src)
        translation_shape = shape(dst)
        if source_shape != translation_shape:
            print(
                f"[STRUCTURE] {translation}: headings/fences {translation_shape} "
                f"!= {source_shape} in {source}"
            )
            failures += 1
    if failures:
        print(f"docs_sync: {failures} problem(s)", file=sys.stderr)
        return 1
    print(f"docs_sync: {len(PAIRS)} pair(s) in sync")
    return 0


def status() -> int:
    manifest = load_manifest()
    for source, translation in PAIRS:
        src = ROOT / source
        dst = ROOT / translation
        if not src.exists() or not dst.exists():
            state = "MISSING"
        else:
            item = manifest.get(source)
            state = "OK" if item and item.get("source_sha256") == sha256(src) else "STALE"
        print(f"{state:7} {source} -> {translation}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--check", action="store_true", help="fail when a translation is stale")
    group.add_argument("--update", action="store_true", help="record current source hashes")
    group.add_argument("--status", action="store_true", help="show pair status")
    args = parser.parse_args()
    if args.check:
        return check()
    if args.update:
        return update()
    return status()


if __name__ == "__main__":
    raise SystemExit(main())
