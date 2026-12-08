#!/usr/bin/env python3
"""Run the repository checks on this machine.

The project has no hosted CI. This script is the check to run before a pull
request. It mirrors the steps that used to live in GitHub Actions: unit tests,
byte-compilation, YAML/JSON validation, JavaScript syntax, shell syntax,
compose config, PowerShell parsing and, with ``--image``, the control image
build. A step whose tool is not installed is skipped and listed at the end.

Usage:
    python3 scripts/check.py
    python3 scripts/check.py --base origin/main
    python3 scripts/check.py --image
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

COMPILE_FILES = [
    "core/scanner/scan.py",
    "core/scanner/webui.py",
    "core/scanner/gateway.py",
    "core/scanner/fit.py",
    "core/scanner/preflight.py",
    "core/scanner/gguf_meta.py",
    "core/scanner/health.py",
    "core/scanner/logutil.py",
    "core/scanner/lifecycle.py",
    "scripts/check.py",
    "scripts/bench_endpoint.py",
]

YAML_FILES = [
    "compose.yaml",
    "config/defaults.yaml",
    "core/monitoring/prometheus/prometheus.yml",
    "core/monitoring/loki/loki-config.yml",
    "core/monitoring/grafana/provisioning/datasources/datasources.yml",
    "core/monitoring/grafana/provisioning/dashboards/dashboards.yml",
]

JSON_FILES = ["core/monitoring/grafana/dashboards/overview.json"]

JS_FILES = [
    "core/scanner/static/app.js",
    "evals/run.mjs",
    "evals/acceptance/3d-print-quote.mjs",
]

POWERSHELL_FILES = [
    "platforms/windows/bootstrap.ps1",
    "platforms/windows/server.ps1",
]

failures: list[str] = []
skipped: list[str] = []


def which(*names: str) -> str | None:
    for name in names:
        found = shutil.which(name)
        if found:
            return found
    return None


def run(name: str, cmd: list[str]) -> None:
    """Run one external command and record a failure."""
    print(f"\n== {name}", flush=True)
    result = subprocess.run(cmd, cwd=ROOT)
    if result.returncode != 0:
        failures.append(name)


def compile_python() -> None:
    print("\n== compile check", flush=True)
    try:
        for name in COMPILE_FILES:
            source = (ROOT / name).read_text(encoding="utf-8")
            compile(source, name, "exec")
    except (OSError, SyntaxError) as exc:
        failures.append("compile check")
        print(exc)


def validate_yaml_json() -> None:
    print("\n== validate YAML and JSON", flush=True)
    try:
        import yaml
    except ImportError:
        failures.append("validate YAML and JSON")
        print("PyYAML is missing: python -m pip install -r core/scanner/requirements.txt")
        return
    try:
        for name in YAML_FILES:
            yaml.safe_load((ROOT / name).read_text(encoding="utf-8"))
            print("yaml ok", name)
        for name in JSON_FILES:
            json.loads((ROOT / name).read_text(encoding="utf-8"))
            print("json ok", name)
    except (OSError, ValueError) as exc:
        failures.append("validate YAML and JSON")
        print(exc)


def java_script() -> None:
    if which("node") is None:
        skipped.append("check JavaScript (node not found)")
        return
    for name in JS_FILES:
        run(f"node --check {name}", ["node", "--check", name])


def shell_scripts() -> None:
    scripts = sorted(
        str(path.relative_to(ROOT)) for path in (ROOT / "platforms/linux").glob("*.sh")
    )
    if which("bash") is not None:
        for name in scripts:
            run(f"bash -n {name}", ["bash", "-n", name])
    elif scripts:
        skipped.append("bash syntax (bash not found)")
    if which("shellcheck") is None:
        skipped.append("shellcheck (not found)")
    elif scripts:
        run("shellcheck", ["shellcheck", *scripts])


def compose_config() -> None:
    if which("docker") is None:
        skipped.append("compose config (docker not found)")
        return
    run(
        "compose config (compose.yaml)",
        ["docker", "compose", "--env-file", ".env.example", "-f", "compose.yaml", "config"],
    )
    for extra in ("compose.nvidia.yaml", "compose.amd.yaml"):
        run(
            f"compose config ({extra})",
            [
                "docker",
                "compose",
                "--env-file",
                ".env.example",
                "-f",
                "compose.yaml",
                "-f",
                extra,
                "config",
            ],
        )


def powershell() -> None:
    if sys.platform != "win32":
        return
    shell = which("powershell", "pwsh")
    if shell is None:
        skipped.append("PowerShell parsing (powershell not found)")
        return
    files = ", ".join(f"'{name}'" for name in POWERSHELL_FILES)
    script = (
        "$failed = $false; "
        f"foreach ($f in @({files})) {{ "
        "$tokens = $null; $errors = $null; "
        "[System.Management.Automation.Language.Parser]::ParseFile("
        "(Resolve-Path $f), [ref]$tokens, [ref]$errors) | Out-Null; "
        "if ($errors.Count -gt 0) { "
        '$errors | ForEach-Object { Write-Host "ERROR $f : $_" }; $failed = $true } }; '
        "if ($failed) { exit 1 }"
    )
    run("PowerShell parsing", [shell, "-NoProfile", "-Command", script])


def version_bump(base: str | None) -> None:
    name = "version bump"
    if not base:
        skipped.append("version bump (use --base origin/main)")
        return
    print(f"\n== {name} (base {base})", flush=True)
    current = (ROOT / "VERSION").read_text(encoding="utf-8").strip()

    def show(ref: str) -> str | None:
        result = subprocess.run(
            ["git", "show", f"{ref}:VERSION"],
            cwd=ROOT,
            capture_output=True,
            text=True,
        )
        return result.stdout.strip() if result.returncode == 0 else None

    previous = show(base)
    if previous is None:
        print(f"{base} has no VERSION; treating this as the first release")
        return

    def parts(value: str) -> tuple[int, ...]:
        try:
            return tuple(int(piece) for piece in value.split("."))
        except ValueError:
            raise SystemExit(f"VERSION is not SemVer: {value!r}") from None

    if parts(current) <= parts(previous):
        failures.append(name)
        print(f"VERSION must increase: base {previous}, current {current}")
        return
    print(f"version {previous} -> {current}")


def control_image() -> None:
    if which("docker") is None:
        skipped.append("control image build (docker not found)")
        return
    run(
        "control image build",
        ["docker", "build", "-t", "model-depot-control", "core/scanner"],
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--base",
        metavar="REF",
        help="git ref to compare VERSION with, for example origin/main",
    )
    parser.add_argument(
        "--image",
        action="store_true",
        help="also build the control image (slow, needs Docker)",
    )
    args = parser.parse_args()

    run(
        "unit tests",
        [
            sys.executable,
            "-m",
            "unittest",
            "discover",
            "-s",
            "core/scanner/tests",
            "-t",
            "core/scanner",
            "-v",
        ],
    )
    compile_python()
    validate_yaml_json()
    java_script()
    shell_scripts()
    compose_config()
    powershell()
    version_bump(args.base)
    if args.image:
        control_image()

    print()
    if skipped:
        print("skipped:")
        for item in skipped:
            print(f"  - {item}")
    if failures:
        print("failed:")
        for item in failures:
            print(f"  - {item}")
        return 1
    print("all checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
