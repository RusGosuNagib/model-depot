#!/usr/bin/env python3
"""Model Depot scanner.

Walks the models directory, reads GGUF metadata, fits each model against the
machine's real memory, renders llama-swap's config and serves inventory and
Prometheus metrics.

No model list is ever hand-written. The filesystem is the source of truth.
"""

from __future__ import annotations

import argparse
import copy
import json
import math
import os
import re
import shutil
import signal
import sqlite3
import sys
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import yaml

from fit import GIB, fit_model
from health import (
    Readiness,
    model_readiness,
    model_readiness_status,
    readiness_status,
)
from lifecycle import DEFAULT_HOT_WINDOW_SECONDS, READY_STATES, LifecycleTracker
from logutil import clean_request_id, log_event
from preflight import build_preflight, http_status
from gguf_meta import GGUFFormatError, parse_gguf
import gateway
import webui

SHARD_RE = re.compile(r"^(?P<stem>.+?)-(?P<index>\d{5})-of-(?P<total>\d{5})\.gguf$", re.I)
QUANT_RE = re.compile(
    r"(IQ\d+_[A-Z0-9]+|Q\d+_K_[A-Z]+|Q\d+_[A-Z0-9]+|F16|BF16|F32)", re.I
)

DEFAULT_RESOURCES_FILE = "/config/resources.json"
DEFAULT_ACTIVITY_DB = "/data/metrics.db"
DEFAULT_CACHE_FILE = "/data/scan_cache.json"

# Bump when parse_gguf starts returning new fields: cached metadata from an
# older scanner lacks them and would silently disable MoE placement.
META_VERSION = 3

# The first Strata start prepares a pack and can take minutes; llama-swap's
# default health check timeout is 120 s and would fail it. The value is only
# added to the config when a Strata model is present.
STRATA_HEALTH_CHECK_TIMEOUT = 1800

# Request/response captures store prompt and completion text. They are opt-in
# through CAPTURE_BUFFER_MB; a persisted capture database is pruned after
# CAPTURE_RETENTION_HOURS even if captures were later disabled.
DEFAULT_CAPTURE_RETENTION_HOURS = 24
DEFAULT_LOG_TO_STDOUT = "proxy,http"

# Dashboard chart ranges map to (seconds, Prometheus step seconds).
CHART_RANGES = {
    "15m": (900, 15),
    "1h": (3600, 60),
    "6h": (21600, 300),
    "24h": (86400, 600),
}

# Each query is (PromQL, fixed label or None to use the model/instance label).
# A query that fails or has no series simply leaves its panel empty.
CHART_PANELS = [
    {
        "id": "gpu_memory",
        "title": "GPU memory",
        "unit": "bytes",
        "queries": [
            ("llamaswap_gpu_memory_used_bytes", "used"),
            ("llamaswap_gpu_memory_total_bytes", "total"),
        ],
    },
    {
        "id": "gpu_util",
        "title": "GPU utilization",
        "unit": "percent",
        "queries": [("llamaswap_gpu_util_percent", None)],
    },
    {
        "id": "gpu_temp",
        "title": "GPU temperature",
        "unit": "celsius",
        "queries": [("llamaswap_gpu_temperature_celsius", None)],
    },
    {
        "id": "requests",
        "title": "Requests per second",
        "unit": "per_second",
        "queries": [("sum by (model) (rate(llm_requests_total[5m]))", None)],
    },
    {
        "id": "decode",
        "title": "Decode tokens per second",
        "unit": "per_second",
        "queries": [("llm_decode_tokens_per_second", None)],
    },
    {
        "id": "duration",
        "title": "Average request duration",
        "unit": "ms",
        "queries": [
            (
                "sum by (model) (rate(llm_request_duration_ms_sum[5m])) "
                "/ sum by (model) (rate(llm_request_duration_ms_count[5m]))",
                None,
            )
        ],
    },
    {
        "id": "host_cpu",
        "title": "Host CPU",
        "unit": "percent",
        "queries": [
            (
                '100 - (avg by (instance) (rate(node_cpu_seconds_total{mode="idle"}[5m])) * 100)',
                "node_exporter",
            ),
            (
                '100 - (avg by (instance) (rate({__name__=~"windows_cpu_time(_seconds)?_total",mode="idle"}[5m])) * 100)',
                "windows_exporter",
            ),
        ],
        "hint": "No host exporter target. Install windows_exporter or node_exporter and check the Prometheus 'host' target.",
    },
    {
        "id": "host_memory",
        "title": "Host memory used",
        "unit": "percent",
        "queries": [
            (
                "100 * (1 - (node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes))",
                "node_exporter",
            ),
            (
                "100 * (1 - (windows_memory_available_bytes / "
                "(windows_memory_physical_total_bytes or windows_cs_physical_memory_bytes)))",
                "windows_exporter",
            ),
        ],
        "hint": "No host exporter target. Install windows_exporter or node_exporter and check the Prometheus 'host' target.",
    },
    {
        "id": "container_cpu",
        "title": "Container CPU",
        "unit": "percent",
        "queries": [
            (
                'sum by (name) (rate(container_cpu_usage_seconds_total{name!=""}[5m])) * 100',
                None,
            )
        ],
        "hint": "cAdvisor is not running. Start the cadvisor profile or set CONTAINER_METRICS=cadvisor (Linux).",
    },
    {
        "id": "container_memory",
        "title": "Container memory",
        "unit": "bytes",
        "queries": [
            (
                'sum by (name) (container_memory_working_set_bytes{name!=""})',
                None,
            )
        ],
        "hint": "cAdvisor is not running. Start the cadvisor profile or set CONTAINER_METRICS=cadvisor (Linux).",
    },
    {
        "id": "container_rx",
        "title": "Container network receive",
        "unit": "bytes_per_second",
        "queries": [
            (
                'sum by (name) (rate(container_network_receive_bytes_total{name!=""}[5m]))',
                None,
            )
        ],
        "hint": "cAdvisor is not running. Start the cadvisor profile or set CONTAINER_METRICS=cadvisor (Linux).",
    },
    {
        "id": "container_tx",
        "title": "Container network transmit",
        "unit": "bytes_per_second",
        "queries": [
            (
                'sum by (name) (rate(container_network_transmit_bytes_total{name!=""}[5m]))',
                None,
            )
        ],
        "hint": "cAdvisor is not running. Start the cadvisor profile or set CONTAINER_METRICS=cadvisor (Linux).",
    },
    {
        "id": "engine_cpu",
        "title": "llama-swap CPU",
        "unit": "percent",
        "queries": [("avg(llamaswap_cpu_util_percent)", "average")],
    },
    {
        "id": "engine_memory",
        "title": "llama-swap memory",
        "unit": "bytes",
        "queries": [
            ("llamaswap_memory_used_bytes", "used"),
            ("llamaswap_memory_total_bytes", "total"),
        ],
    },
]

LOG_SERVICES = frozenset(
    {"all", "control", "llama-swap", "prometheus", "grafana", "loki", "alloy", "cadvisor"}
)


def _escape_label(value: Any) -> str:
    return str(value).replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def _quote(value: str) -> str:
    return '"' + str(value).replace('"', '\\"') + '"'


def _writable_dir(path: Path) -> bool:
    try:
        return path.is_dir() and os.access(path, os.W_OK)
    except OSError:
        return False


def _sanitize_id(value: str) -> str:
    value = value.strip().lower()
    value = re.sub(r"[^a-z0-9._-]+", "-", value)
    value = re.sub(r"-{2,}", "-", value).strip("-._")
    return value or "model"


def _env_nonnegative_int(env: dict[str, str], name: str, default: int) -> int:
    raw = env.get(name)
    if raw is None or str(raw).strip() == "":
        return default
    try:
        value = int(str(raw).strip())
    except ValueError:
        return default
    return value if value >= 0 else default


def capture_policy(env: dict[str, str] | None = None) -> dict[str, Any]:
    """Read the opt-in capture settings from the environment.

    A non-zero buffer is the explicit enable flag. Captures are time-limited:
    an enabled capture without a positive retention is refused instead of
    silently keeping prompt text forever.
    """
    source = os.environ if env is None else env
    buffer_mb = _env_nonnegative_int(source, "CAPTURE_BUFFER_MB", 0)
    retention_hours = _env_nonnegative_int(
        source, "CAPTURE_RETENTION_HOURS", DEFAULT_CAPTURE_RETENTION_HOURS
    )
    reason = ""
    if buffer_mb > 0 and retention_hours <= 0:
        buffer_mb = 0
        reason = "retention_missing"
    return {
        "enabled": buffer_mb > 0,
        "buffer_mb": buffer_mb,
        "retention_hours": retention_hours,
        "reason": reason,
    }


def captures_path(store_path: str | Path) -> Path:
    """The capture database llama-swap derives from ``store.path``."""
    path = Path(store_path)
    if path.suffix:
        return path.with_name(path.stem + "_captures" + path.suffix)
    return path.with_name(path.name + "_captures")


def prune_captures(
    path: Path, retention_hours: int, now: float | None = None
) -> int:
    """Delete persisted captures older than ``retention_hours``.

    llama-swap stores captures in ``<store>_captures.db``, one row per request
    with a ``ts_created`` Unix timestamp. Its own ``captureBuffer`` caps the
    total size; this adds the time-based retention the depot promises.
    """
    if retention_hours <= 0 or not path.is_file():
        return 0
    cutoff = int((time.time() if now is None else now) - retention_hours * 3600)
    try:
        con = sqlite3.connect(str(path), timeout=3)
        try:
            con.execute("PRAGMA busy_timeout = 3000")
            cursor = con.execute("DELETE FROM captures WHERE ts_created < ?", (cutoff,))
            deleted = max(0, cursor.rowcount)
            con.commit()
        finally:
            con.close()
    except sqlite3.OperationalError as exc:
        # A newly created database has no table yet; any other error is worth
        # a warning but must not stop the scan loop.
        if "no such table" not in str(exc).lower():
            log_event("warning", "control", "capture_prune_failed", error=str(exc))
        return 0
    except sqlite3.Error as exc:
        log_event("warning", "control", "capture_prune_failed", error=str(exc))
        return 0
    return deleted


def load_yaml(path: Path, default: Any) -> Any:
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f)
        return data if data is not None else default
    except FileNotFoundError:
        return default
    except Exception as exc:  # noqa: BLE001 - config errors must not kill the loop
        log_event("warning", "scan", "config_read_failed", path=str(path), error=str(exc))
        return default


def load_defaults(path: Path) -> dict[str, Any]:
    data = load_yaml(path, {})
    if not isinstance(data, dict):
        data = {}
    data.setdefault("ttl_seconds", 3600)
    data.setdefault("max_context", 32768)
    data.setdefault("min_context", 4096)
    data.setdefault("kv_cache", "q8_0")
    data.setdefault("vram_reserve_bytes", 0)
    data.setdefault("ram_reserve_bytes", 2 * GIB)
    data.setdefault("gpu_overhead_bytes", 512 * 1024 * 1024)
    data.setdefault("scan_interval_seconds", 60)
    data.setdefault("hot_window_seconds", DEFAULT_HOT_WINDOW_SECONDS)
    data.setdefault("threads", "auto")
    data.setdefault("extra_flags", [])
    if not isinstance(data.get("strata_cmd"), str):
        data["strata_cmd"] = ""
    data.setdefault("strata_cmd", "")
    return data


def default_resources() -> dict[str, Any]:
    total = 0
    try:
        total = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    except (AttributeError, ValueError, OSError):
        pass
    return {
        "platform": sys.platform,
        "memory_model": "discrete",
        "system_memory_total_bytes": total,
        "system_memory_budget_bytes": total,
        "accelerator": None,
    }


def load_resources(path: Path) -> dict[str, Any]:
    data = load_yaml(path, None)
    if not isinstance(data, dict):
        log_event("warning", "scan", "resources_missing", fallback="cpu-only fit")
        return default_resources()
    data.setdefault("memory_model", "discrete")
    data.setdefault("system_memory_total_bytes", 0)
    data.setdefault("system_memory_budget_bytes", data.get("system_memory_total_bytes", 0))
    return data


def discover(models_dir: Path) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    if not models_dir.exists():
        return entries

    for dirpath, dirnames, filenames in os.walk(models_dir):
        dirnames.sort()
        directory = Path(dirpath)
        ggufs = sorted(f for f in filenames if f.lower().endswith(".gguf"))
        if not ggufs:
            continue

        mmprojs = [f for f in ggufs if "mmproj" in f.lower()]
        mains = [f for f in ggufs if f not in mmprojs]
        if not mains:
            continue

        groups: dict[str, list[str]] = {}
        for name in mains:
            match = SHARD_RE.match(name)
            stem = match.group("stem") if match else Path(name).stem
            groups.setdefault(stem, []).append(name)

        for stem, files in groups.items():
            files.sort(
                key=lambda name: (
                    int(SHARD_RE.match(name).group("index")) if SHARD_RE.match(name) else 0,
                    name,
                )
            )
            if directory == models_dir:
                model_id = stem
            elif len(groups) > 1:
                model_id = f"{directory.name}--{stem}"
            else:
                model_id = directory.name

            entries.append(
                {
                    "id": _sanitize_id(model_id),
                    "directory": directory,
                    "stem": stem,
                    "files": [directory / name for name in files],
                    "main": directory / files[0],
                    "mmproj": (directory / mmprojs[0]) if mmprojs else None,
                }
            )
    return entries


def load_overrides(directory: Path, stem: str) -> dict[str, Any]:
    merged: dict[str, Any] = {}
    for candidate in (directory / "overrides.yaml", directory / f"{stem}.yaml"):
        data = load_yaml(candidate, {})
        if isinstance(data, dict):
            merged.update(data)
    return merged


def detect_quant(name: str) -> str | None:
    match = QUANT_RE.search(name)
    return match.group(1).upper() if match else None


def path_size(files: list[Path]) -> tuple[int, int]:
    size = 0
    mtime = 0
    for path in files:
        stat = path.stat()
        size += stat.st_size
        mtime = max(mtime, stat.st_mtime_ns)
    return size, mtime


STRATA_CMD_FAILURES = {
    "strata_cmd_unset": (
        "engine: strata needs strata_cmd in config/defaults.yaml",
        ["set strata_cmd in config/defaults.yaml"],
    ),
    "strata_family_missing": (
        "the strata_cmd template uses {family}, but overrides.yaml has no family",
        ["add family: qwen (or another Strata family) to overrides.yaml"],
    ),
    "strata_model_missing": (
        "the strata_cmd template uses {strata_model}, but overrides.yaml has no strata_model",
        ["add strata_model: UD-IQ4_XS (a Strata size for this family) to overrides.yaml"],
    ),
    "strata_cmd_invalid": (
        "the strata_cmd template uses an unsupported placeholder or brace",
        ["fix the strata_cmd template in config/defaults.yaml"],
    ),
}


def build_strata_cmd(
    entry: dict[str, Any],
    models_root: Path,
    mount: str,
    decision: dict[str, Any],
    override: dict[str, Any],
    defaults: dict[str, Any],
) -> tuple[str, str]:
    """Render the operator-provided Strata command template.

    Returns ``(cmd, error_code)``. The template is opt-in: llama-swap can only
    spawn what exists in its own container, so the depot does not guess how
    Strata is installed. Empty or incomplete configuration keeps the model in
    the inventory as ``unlaunchable`` instead of starting something broken.
    """
    template = str(defaults.get("strata_cmd") or "").strip()
    if not template:
        return "", "strata_cmd_unset"

    def container_path(path: Path) -> str:
        root = str(mount).rstrip("/\\")
        try:
            rel = path.relative_to(models_root).as_posix()
        except ValueError:
            return root
        return root if rel == "." else f"{root}/{rel}"

    values = {
        "id": entry["id"],
        "port": "${PORT}",
        "context": str(decision["context"]),
        "family": str(override.get("family") or "").strip(),
        "model": container_path(entry["main"]),
        "model_dir": container_path(entry["directory"]),
        "strata_model": str(override.get("strata_model") or "").strip(),
    }
    if "{family}" in template and not values["family"]:
        return "", "strata_family_missing"
    if "{strata_model}" in template and not values["strata_model"]:
        return "", "strata_model_missing"
    try:
        return template.format_map(values), ""
    except (KeyError, IndexError, ValueError) as exc:
        log_event(
            "warning",
            "scan",
            "strata_cmd_invalid",
            model=entry["id"],
            error=str(exc),
        )
        return "", "strata_cmd_invalid"


def build_cmd(
    entry: dict[str, Any],
    models_root: Path,
    mount: str,
    binary: str,
    decision: dict[str, Any],
    override: dict[str, Any],
    defaults: dict[str, Any],
) -> tuple[str, str]:
    if str(override.get("engine") or "llama").lower() == "strata":
        return build_strata_cmd(entry, models_root, mount, decision, override, defaults)

    main_rel = entry["main"].relative_to(models_root).as_posix()
    model_path = f"{str(mount).rstrip('/\\')}/{main_rel}"

    parts = [binary, "--port", "${PORT}", "-m", _quote(model_path)]

    device = decision["device"]
    if device == "gpu":
        parts += ["-ngl", str(override.get("gpu_layers", 999))]
    elif device == "cpu":
        parts += ["-ngl", "0"]
        threads = override.get("threads", defaults.get("threads", "auto"))
        if threads in (None, "auto"):
            threads = max(1, os.cpu_count() or 4)
        parts += ["-t", str(threads)]
        # Current llama.cpp builds removed --no-mmap in favour of --load-mode.
        # Keep mmap enabled unless an operator explicitly opts in for an older
        # binary; adding the removed flag makes every CPU model exit at start.
        if override.get("no_mmap", False):
            parts.append("--no-mmap")
    elif device == "hybrid":
        parts += ["-ngl", str(override.get("gpu_layers", 999))]
        if override.get("n_cpu_moe") is not None:
            parts += ["--n-cpu-moe", str(override["n_cpu_moe"])]
        elif override.get("cpu_moe"):
            parts.append("--cpu-moe")

    parts += ["-c", str(decision["context"])]

    kv_cache = str(override.get("kv_cache", defaults.get("kv_cache") or "f16")).lower()
    if kv_cache and kv_cache != "f16":
        parts += ["-ctk", kv_cache, "-ctv", kv_cache]

    if entry.get("mmproj"):
        mmproj_rel = entry["mmproj"].relative_to(models_root).as_posix()
        parts += ["--mmproj", _quote(f"{str(mount).rstrip('/\\')}/{mmproj_rel}")]

    if override.get("tools"):
        parts.append("--jinja")
    if override.get("embeddings"):
        parts.append("--embeddings")
    if override.get("rerank"):
        parts.append("--reranking")

    for flag in list(defaults.get("extra_flags") or []):
        parts.append(str(flag))
    for flag in list(override.get("flags") or []):
        parts.append(str(flag))

    # Required for per-model Prometheus metrics through /upstream/<id>/metrics.
    parts.append("--metrics")
    return " ".join(parts), ""


def render_config(
    models: list[dict[str, Any]],
    defaults: dict[str, Any],
    api_key: str | None,
    store_path: str | None,
    capture_buffer_mb: int = 0,
) -> dict[str, Any]:
    capture_buffer_mb = max(0, int(capture_buffer_mb))
    config: dict[str, Any] = {
        # Proxy and access logs stay readable; a copy of the upstream engine
        # output is not needed by default and may contain request text.
        "logToStdout": DEFAULT_LOG_TO_STDOUT,
        # llama-swap defaults to a 5 MB in-memory capture buffer. Prompt and
        # completion text stay off unless CAPTURE_BUFFER_MB is set.
        "captureBuffer": capture_buffer_mb,
        "metricsMaxInMemory": 1000,
        "models": {},
    }
    if store_path:
        store: dict[str, Any] = {"path": store_path}
        if capture_buffer_mb > 0:
            store["persistCaptures"] = True
        config["store"] = store
    if api_key:
        config["apiKeys"] = ["${env.API_KEY}"]
    # Let llama-swap auto-detect monitors: sysmon plus nvidia-smi / sysfs /
    # mactop depending on the platform.
    config["performance"] = {"every": "5s"}

    if any(model.get("engine") == "strata" for model in models):
        config["healthCheckTimeout"] = STRATA_HEALTH_CHECK_TIMEOUT

    for model in models:
        if model["verdict"] in {"too_big", "error"} or not model.get("cmd"):
            continue
        record: dict[str, Any] = {
            "cmd": model["cmd"],
            "ttl": model["ttl"],
            "name": model["name"],
            "description": model["description"],
            "metadata": {
                "model_depot": {
                    "device": model["device"],
                    "engine": model.get("engine", "llama"),
                    "context": model["context"],
                    "ctx_min": model.get("ctx_min", 0),
                    "ctx_max": model.get("ctx_max", 0),
                    "reason_code": model.get("reason_code", ""),
                    "quant": model["quant"],
                    "size_bytes": model["size_bytes"],
                    "verdict": model["verdict"],
                    "source": str(model["source"]),
                }
            },
        }
        if model["tools"]:
            record["capabilities"] = {"tools": True}
        config["models"][model["id"]] = record
    return config


def write_yaml_if_changed(path: Path, data: dict[str, Any]) -> bool:
    text = yaml.safe_dump(data, sort_keys=False, allow_unicode=True, default_flow_style=False)
    if path.exists():
        try:
            if path.read_text(encoding="utf-8") == text:
                return False
        except OSError:
            pass
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)
    return True


def write_json_if_changed(path: Path, data: dict[str, Any]) -> bool:
    text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    if path.exists():
        try:
            if path.read_text(encoding="utf-8") == text:
                return False
        except OSError:
            pass
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)
    return True


def scan_once(
    models_dir: Path,
    config_dir: Path,
    defaults: dict[str, Any],
    resources: dict[str, Any],
    cache_path: Path,
    mount: str,
    binary: str,
    api_key: str | None,
    store_path: str | None,
    capture_buffer_mb: int = 0,
) -> dict[str, Any]:
    started = time.time()
    models_root = models_dir.resolve()
    cache: dict[str, Any] = load_yaml(cache_path, {}) if cache_path else {}
    if not isinstance(cache, dict):
        cache = {}

    entries = discover(models_root)
    cache_next: dict[str, Any] = {}
    used_ids: set[str] = set()
    models: list[dict[str, Any]] = []

    for entry in entries:
        size, mtime = path_size(entry["files"])
        cache_key = str(entry["main"])
        cached = cache.get(cache_key) or {}
        if (
            cached.get("v") == META_VERSION
            and cached.get("mtime") == mtime
            and cached.get("size") == size
        ):
            meta = cached.get("meta") or {}
            meta_error = cached.get("error")
        else:
            meta_error = None
            try:
                meta = parse_gguf(entry["main"])
                # Split models can keep a large non-expert tensor (Qwen4's
                # per_layer_token_embd engram) in its own shard. Merge the
                # tensor totals so the fit sees the whole model, not just the
                # first shard.
                for shard in entry["files"]:
                    if shard == entry["main"]:
                        continue
                    extra = parse_gguf(shard)
                    for key in (
                        "tensor_count",
                        "tensor_elements",
                        "expert_elements",
                        "per_layer_token_embd_elements",
                        "per_layer_token_embd_bytes",
                    ):
                        meta[key] = int(meta.get(key) or 0) + int(extra.get(key) or 0)
            except (GGUFFormatError, OSError) as exc:
                meta = {}
                meta_error = str(exc)
                log_event(
                    "warning",
                    "scan",
                    "gguf_unreadable",
                    model=entry["id"],
                    path=str(entry["main"]),
                    error=str(exc),
                )
        cache_next[cache_key] = {
            "v": META_VERSION,
            "mtime": mtime,
            "size": size,
            "meta": meta,
            "error": meta_error,
        }

        model_id = entry["id"]
        if model_id in used_ids:
            suffix = 2
            while f"{model_id}-{suffix}" in used_ids:
                suffix += 1
            model_id = f"{model_id}-{suffix}"
        used_ids.add(model_id)

        override = load_overrides(entry["directory"], entry["stem"])
        quant = detect_quant(entry["main"].name) or detect_quant(entry["stem"])
        name = str(override.get("name") or meta.get("name") or model_id)
        tools = bool(override.get("tools", False))
        ttl = int(override.get("ttl", defaults.get("ttl_seconds", 3600)))

        if meta_error:
            decision = {
                "engine": "llama",
                "device": "error",
                "context": 0,
                "kv_bytes": 0,
                "vram_need_bytes": 0,
                "ram_need_bytes": 0,
                "verdict": "error",
                "reason": meta_error,
                "reason_code": "gguf_unreadable",
                "ctx_min": 0,
                "ctx_max": 0,
                "need_bytes_min": 0,
                "need_bytes_max": 0,
                "budget_bytes": 0,
                "suggestions": ["re-download the model file and verify its checksum"],
                "strategies": [],
            }
            cmd = ""
        else:
            decision = fit_model(meta, size, resources, defaults, override)
            cmd, cmd_error = ("", "")
            if decision["verdict"] not in {"too_big", "error", "unlaunchable"}:
                cmd, cmd_error = build_cmd(
                    entry, models_root, mount, binary, decision, override, defaults
                )
                if cmd_error:
                    reason, suggestions = STRATA_CMD_FAILURES.get(
                        cmd_error, (cmd_error, [])
                    )
                    decision = {
                        **decision,
                        "device": "unlaunchable",
                        "verdict": "unlaunchable",
                        "reason": reason,
                        "reason_code": cmd_error,
                        "suggestions": suggestions,
                    }

        range_text = (
            f" ({decision['ctx_min']}-{decision['ctx_max']})"
            if decision["ctx_max"]
            else ""
        )
        engine = str(decision.get("engine") or "llama")
        engine_text = " | strata" if engine == "strata" else ""
        description = (
            f"{quant or '?'} | {size / GIB:.1f} GiB | {decision['device']} | "
            f"ctx {decision['context']}{range_text} | {decision['verdict']}{engine_text}"
        )
        models.append(
            {
                "id": model_id,
                "name": name,
                "description": description,
                "engine": engine,
                "source": str(entry["main"]),
                "size_bytes": size,
                "quant": quant,
                "context": decision["context"],
                "device": decision["device"],
                "verdict": decision["verdict"],
                "reason": decision["reason"],
                "reason_code": decision["reason_code"],
                "ctx_min": decision["ctx_min"],
                "ctx_max": decision["ctx_max"],
                "need_bytes_min": decision["need_bytes_min"],
                "need_bytes_max": decision["need_bytes_max"],
                "budget_bytes": decision["budget_bytes"],
                "suggestions": decision["suggestions"],
                "kv_bytes": decision["kv_bytes"],
                "vram_need_bytes": decision["vram_need_bytes"],
                "ram_need_bytes": decision["ram_need_bytes"],
                "strategies": decision["strategies"],
                "tools": tools,
                "ttl": ttl,
                "cmd": cmd,
                "meta": meta,
                "error": meta_error,
            }
        )

    config = render_config(
        models, defaults, api_key, store_path, capture_buffer_mb=capture_buffer_mb
    )
    write_yaml_if_changed(config_dir / "llama-swap.yaml", config)

    inventory = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "models": [
            {key: value for key, value in model.items() if key not in {"cmd", "meta"}}
            for model in models
        ],
        "resources": resources,
    }
    write_json_if_changed(config_dir / "inventory.json", inventory)
    if cache_path:
        write_json_if_changed(cache_path, cache_next)

    duration_ms = round((time.time() - started) * 1000, 2)
    log_event(
        "info",
        "control",
        "scan",
        models=len(models),
        runnable=len(config["models"]),
        duration_ms=duration_ms,
    )
    for model in models:
        log_event(
            "info",
            "control",
            "scan.model",
            model=model["id"],
            size_bytes=model["size_bytes"],
            device=model["device"],
            context=model["context"],
            verdict=model["verdict"],
            reason_code=model["reason_code"],
        )
    return inventory


# ---------------------------------------------------------------------------
# Metrics and dashboard
# ---------------------------------------------------------------------------


class ActivityMetrics:
    def __init__(self, db_path: str, ttl_seconds: float = 10.0):
        self.db_path = db_path
        self.ttl_seconds = ttl_seconds
        self._at = 0.0
        self._rows: list[tuple[Any, ...]] = []
        self._latest: dict[str, dict[str, Any]] = {}

    def latest(self) -> dict[str, dict[str, Any]]:
        """Latest Activity row per model.

        This is intentionally uncached: the lifecycle loop needs a request to
        become visible as ``hot`` within five seconds.
        """
        latest: dict[str, dict[str, Any]] = {}
        if not os.path.exists(self.db_path):
            self._latest = latest
            return latest
        try:
            uri = f"file:{self.db_path}?mode=ro"
            con = sqlite3.connect(uri, uri=True, timeout=3)
            try:
                rows = con.execute(
                    """
                    SELECT a.model_id, a.id, a.ts_created, a.resp_status_code, a.error_msg
                    FROM activity a
                    JOIN (
                        SELECT model_id, MAX(id) AS id
                        FROM activity
                        GROUP BY model_id
                    ) latest ON latest.id = a.id
                    """
                )
                for model_id, row_id, ts_created, status, error in rows:
                    latest[str(model_id)] = {
                        "id": int(row_id),
                        "ts_created": float(ts_created),
                        "status": int(status),
                        "error": str(error or ""),
                    }
            finally:
                con.close()
        except Exception as exc:  # noqa: BLE001 - metrics must never crash
            log_event("warning", "control", "activity_read_failed", error=str(exc))
            latest = {}
        self._latest = latest
        return latest

    def rows(self) -> list[tuple[Any, ...]]:
        now = time.time()
        if now - self._at < self.ttl_seconds:
            return self._rows
        self._at = now
        self._rows = []
        if not os.path.exists(self.db_path):
            return self._rows
        try:
            uri = f"file:{self.db_path}?mode=ro"
            con = sqlite3.connect(uri, uri=True, timeout=3)
            try:
                self._rows = list(
                    con.execute(
                        """
                        SELECT model_id, task, resp_status_code, COUNT(*),
                               COALESCE(SUM(input_tokens), 0),
                               COALESCE(SUM(output_tokens), 0),
                               COALESCE(SUM(cache_tokens), 0),
                               COALESCE(SUM(CASE WHEN reasoning_tokens > 0
                                                 THEN reasoning_tokens ELSE 0 END), 0),
                               COALESCE(SUM(duration_ms), 0),
                               COALESCE(AVG(tokens_per_second), 0)
                        FROM activity
                        GROUP BY model_id, task, resp_status_code
                        """
                    )
                )
            finally:
                con.close()
        except Exception as exc:  # noqa: BLE001 - metrics must never crash
            log_event("warning", "control", "activity_read_failed", error=str(exc))
            self._rows = []
        return self._rows

    def recent(self, limit: int = 100) -> list[dict[str, Any]]:
        """Newest Activity rows for the dashboard table.

        This reads the same read-only database as ``rows`` and never stores
        prompt or completion text: Activity only has counts, timings and status.
        """
        limit = max(1, min(int(limit), 500))
        if not os.path.exists(self.db_path):
            return []
        try:
            uri = f"file:{self.db_path}?mode=ro"
            con = sqlite3.connect(uri, uri=True, timeout=3)
            try:
                cursor = con.execute(
                    """
                    SELECT id, model_id, task, ts_created, resp_status_code,
                           COALESCE(input_tokens, 0), COALESCE(output_tokens, 0),
                           COALESCE(cache_tokens, 0),
                           COALESCE(CASE WHEN reasoning_tokens > 0
                                         THEN reasoning_tokens ELSE 0 END, 0),
                           COALESCE(duration_ms, 0),
                           COALESCE(tokens_per_second, 0),
                           error_msg
                    FROM activity
                    ORDER BY id DESC
                    LIMIT ?
                    """,
                    (limit,),
                )
                return [
                    {
                        "id": int(row_id),
                        "model": str(model_id or ""),
                        "task": str(task or "chat"),
                        "ts": float(ts_created or 0),
                        "status": int(status or 0),
                        "input_tokens": int(input_tokens or 0),
                        "output_tokens": int(output_tokens or 0),
                        "cache_tokens": int(cache_tokens or 0),
                        "reasoning_tokens": int(reasoning_tokens or 0),
                        "duration_ms": float(duration_ms or 0),
                        "tokens_per_second": float(tokens_per_second or 0),
                        "error": str(error or ""),
                    }
                    for (
                        row_id,
                        model_id,
                        task,
                        ts_created,
                        status,
                        input_tokens,
                        output_tokens,
                        cache_tokens,
                        reasoning_tokens,
                        duration_ms,
                        tokens_per_second,
                        error,
                    ) in cursor
                ]
            finally:
                con.close()
        except Exception as exc:  # noqa: BLE001 - the dashboard must not crash
            log_event("warning", "control", "activity_read_failed", error=str(exc))
            return []


class AppState:
    def __init__(
        self,
        config_dir: Path,
        activity_db: str,
        swap_url: str,
        api_key: str | None,
        hot_window_seconds: int = DEFAULT_HOT_WINDOW_SECONDS,
        state_path: str | Path | None = None,
        swap_public_url: str | None = None,
        prometheus_url: str | None = None,
        loki_url: str | None = None,
    ):
        self.config_dir = config_dir
        self.inventory: dict[str, Any] = {}
        self.activity = ActivityMetrics(activity_db)
        self.swap_url = swap_url.rstrip("/")
        self.swap_public_url = (swap_public_url or "").rstrip("/") or None
        self.prometheus_url = (
            prometheus_url
            if prometheus_url is not None
            else os.environ.get("PROMETHEUS_URL", "http://prometheus:9090")
        ).rstrip("/")
        self.loki_url = (
            loki_url
            if loki_url is not None
            else os.environ.get("LOKI_URL", "http://loki:3100")
        ).rstrip("/")
        self.capture = capture_policy()
        self.api_key = api_key
        self.engine = gateway.EngineClient(self.swap_url, api_key)
        self.prom_client = gateway.PrometheusClient(self.prometheus_url)
        self.loki_client = gateway.LokiClient(self.loki_url)
        self._paused = False
        self.readiness = Readiness(config_dir, self.swap_url, api_key)
        self.lifecycle = LifecycleTracker(
            state_path if state_path is not None else config_dir / "data" / "state.json",
            hot_window_seconds,
        )
        self._running_at = 0.0
        self._running_ok = False
        self._running: dict[str, str] = {}

    def refresh_inventory(self) -> None:
        self.inventory = load_yaml(self.config_dir / "inventory.json", {})

    def running_snapshot(self) -> tuple[bool, dict[str, str]]:
        now = time.time()
        if now - self._running_at < 5:
            return self._running_ok, self._running
        self._running_at = now
        self._running = {}
        self._running_ok = False
        try:
            headers = {}
            if self.api_key:
                headers["Authorization"] = f"Bearer {self.api_key}"
            request = urllib.request.Request(self.swap_url + "/running", headers=headers)
            with urllib.request.urlopen(request, timeout=3) as response:
                data = json.load(response)
            for item in data.get("running", []):
                model = item.get("model")
                if model:
                    self._running[model] = str(item.get("state") or "")
            self._running_ok = True
        except Exception:
            self._running = {}
            self._running_ok = False
        return self._running_ok, self._running

    def running(self) -> dict[str, str]:
        return self.running_snapshot()[1]

    def public_swap_base(self, request_host: str | None = None) -> str:
        """Browser-facing llama-swap origin for links from the control UI.

        The control and llama-swap share a host but use different ports, so the
        request hostname is kept and the llama-swap port is substituted. An
        explicit LLAMA_SWAP_PUBLIC_URL wins when the deployment sits behind a
        proxy or a different hostname.
        """
        if self.swap_public_url:
            return self.swap_public_url
        parsed = urllib.parse.urlparse(self.swap_url)
        port = parsed.port or 8080
        host = "localhost"
        if request_host:
            try:
                hostname = urllib.parse.urlsplit("//" + request_host).hostname
            except ValueError:
                hostname = None
            if hostname:
                host = f"[{hostname}]" if ":" in hostname else hostname
        return f"http://{host}:{port}"

    def refresh_lifecycle(self) -> dict[str, dict[str, Any]]:
        self.refresh_inventory()
        # A missing/invalid inventory means the first scan has not written it
        # yet. Keep the persisted states instead of erasing every failed reason.
        if not isinstance(self.inventory, dict) or "models" not in self.inventory:
            return self.lifecycle.snapshot()
        engine_ok, running = self.running_snapshot()
        return self.lifecycle.refresh(
            list(self.inventory.get("models") or []),
            running,
            engine_ok,
            self.activity.latest(),
        )

    def inventory_payload(self) -> dict[str, Any]:
        states = self.refresh_lifecycle()
        data = copy.deepcopy(self.inventory)
        for model in data.get("models") or []:
            record = states.get(str(model.get("id"))) or {}
            for key in (
                "state",
                "state_since",
                "last_error",
                "last_activity",
            ):
                if key in record:
                    model[key] = record[key]
        return data

    def state_payload(self) -> dict[str, Any]:
        states = self.refresh_lifecycle()
        engine_ok, _ = self.running_snapshot()
        models = []
        for model in self.inventory.get("models") or []:
            model_id = str(model.get("id"))
            record = copy.deepcopy(states.get(model_id) or {})
            record["id"] = model_id
            models.append(record)
        return {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "engine_reachable": engine_ok,
            "hot_window_seconds": self.lifecycle.hot_window_seconds,
            "models": models,
        }

    def disk_payload(self) -> dict[str, Any] | None:
        root = Path(os.environ.get("MODELS_MOUNT", "/models"))
        try:
            usage = shutil.disk_usage(root)
        except OSError:
            return None
        return {
            "path": str(root),
            "total_bytes": int(usage.total),
            "used_bytes": int(usage.used),
            "free_bytes": int(usage.free),
        }

    def activity_totals(self) -> dict[str, Any]:
        totals: dict[str, Any] = {
            "requests": 0,
            "input_tokens": 0,
            "output_tokens": 0,
            "cache_tokens": 0,
            "reasoning_tokens": 0,
            "duration_ms": 0.0,
            "avg_tokens_per_second": 0.0,
        }
        weighted_tps = 0.0
        weighted_count = 0
        for row in self.activity.rows():
            (
                _model,
                _task,
                _status,
                count,
                input_tokens,
                output_tokens,
                cache_tokens,
                reasoning_tokens,
                duration_ms,
                tokens_per_second,
            ) = row
            count = int(count or 0)
            totals["requests"] += count
            totals["input_tokens"] += int(input_tokens or 0)
            totals["output_tokens"] += int(output_tokens or 0)
            totals["cache_tokens"] += int(cache_tokens or 0)
            totals["reasoning_tokens"] += int(reasoning_tokens or 0)
            totals["duration_ms"] += float(duration_ms or 0)
            if count:
                weighted_tps += float(tokens_per_second or 0) * count
                weighted_count += count
        if weighted_count:
            totals["avg_tokens_per_second"] = weighted_tps / weighted_count
        return totals

    def overview_payload(self) -> dict[str, Any]:
        inventory = self.inventory_payload()
        models = inventory.get("models") or []
        engine_ok, _ = self.running_snapshot()
        compact = []
        loaded = 0
        runnable = 0
        for model in models:
            state = str(model.get("state") or "cold")
            if state in READY_STATES:
                loaded += 1
            if model.get("verdict") not in {"too_big", "error"}:
                runnable += 1
            compact.append(
                {
                    "id": str(model.get("id")),
                    "state": state,
                    "state_since": model.get("state_since") or "",
                    "last_error": model.get("last_error") or "",
                    "verdict": model.get("verdict") or "",
                    "reason_code": model.get("reason_code") or "",
                    "size_bytes": int(model.get("size_bytes") or 0),
                    "quant": model.get("quant") or "",
                    "device": model.get("device") or "",
                    "context": int(model.get("context") or 0),
                    "ctx_min": int(model.get("ctx_min") or 0),
                    "ctx_max": int(model.get("ctx_max") or 0),
                    "tools": bool(model.get("tools")),
                }
            )
        return {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "engine_reachable": engine_ok,
            "resources": inventory.get("resources") or {},
            "counts": {
                "total": len(models),
                "runnable": runnable,
                "loaded": loaded,
            },
            "disk": self.disk_payload(),
            "models": compact,
            "activity": self.activity_totals(),
        }

    def activity_payload(self, limit: int = 100) -> dict[str, Any]:
        aggregates = []
        for row in self.activity.rows():
            (
                model,
                task,
                status,
                count,
                input_tokens,
                output_tokens,
                cache_tokens,
                reasoning_tokens,
                duration_ms,
                tokens_per_second,
            ) = row
            count = int(count or 0)
            aggregates.append(
                {
                    "model": str(model or ""),
                    "task": str(task or "chat"),
                    "status": int(status or 0),
                    "count": count,
                    "input_tokens": int(input_tokens or 0),
                    "output_tokens": int(output_tokens or 0),
                    "cache_tokens": int(cache_tokens or 0),
                    "reasoning_tokens": int(reasoning_tokens or 0),
                    "duration_ms": float(duration_ms or 0),
                    "avg_duration_ms": (float(duration_ms or 0) / count) if count else 0.0,
                    "avg_tokens_per_second": float(tokens_per_second or 0),
                }
            )
        return {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "engine_reachable": self.running_snapshot()[0],
            "aggregates": aggregates,
            "recent": self.activity.recent(limit),
            "totals": self.activity_totals(),
        }

    def _prom_query_range(
        self, expression: str, start: int, end: int, step: int
    ) -> list[dict[str, Any]]:
        if not self.prometheus_url:
            raise RuntimeError("prometheus is not configured")
        params = urllib.parse.urlencode(
            {"query": expression, "start": start, "end": end, "step": step}
        )
        request = urllib.request.Request(
            f"{self.prometheus_url}/api/v1/query_range?{params}",
            headers={"Accept": "application/json"},
        )
        with urllib.request.urlopen(request, timeout=4) as response:
            payload = json.load(response)
        if payload.get("status") != "success":
            raise RuntimeError(str(payload.get("error") or "prometheus query failed"))
        return (payload.get("data") or {}).get("result") or []

    def charts_payload(self, range_key: str = "1h") -> dict[str, Any]:
        if range_key not in CHART_RANGES:
            range_key = "1h"
        span, step = CHART_RANGES[range_key]
        end = int(time.time())
        start = end - span
        jobs = [
            (panel, expression, label)
            for panel in CHART_PANELS
            for expression, label in panel["queries"]
        ]
        results: dict[str, list[tuple[str | None, list[dict[str, Any]]]]] = {}
        errors: list[str] = []

        def run(job: tuple[dict[str, Any], str, str | None]):
            return self._prom_query_range(job[1], start, end, step)

        with ThreadPoolExecutor(max_workers=max(1, min(8, len(jobs)))) as pool:
            futures = {pool.submit(run, job): job for job in jobs}
            for future, job in futures.items():
                panel, _expression, label = job
                try:
                    results.setdefault(str(panel["id"]), []).append(
                        (label, future.result())
                    )
                except Exception as exc:  # noqa: BLE001 - one panel must not empty the page
                    errors.append(str(exc))

        generated_at = datetime.now(timezone.utc).isoformat()
        engine_ok = self.running_snapshot()[0]
        if jobs and len(errors) == len(jobs):
            return {
                "enabled": False,
                "generated_at": generated_at,
                "engine_reachable": engine_ok,
                "range": range_key,
                "step": step,
                "error": "prometheus_unavailable",
                "panels": [],
            }

        panels = []
        for panel in CHART_PANELS:
            series = []
            for label, result in results.get(str(panel["id"]), []):
                for item in result:
                    metric = item.get("metric") or {}
                    series_label = (
                        label
                        or metric.get("model")
                        or metric.get("gpu")
                        or metric.get("instance")
                        or metric.get("__name__")
                        or "value"
                    )
                    points = []
                    for timestamp, value in item.get("values") or []:
                        try:
                            point = [float(timestamp), float(value)]
                        except (TypeError, ValueError):
                            continue
                        if not all(math.isfinite(part) for part in point):
                            continue
                        points.append(point)
                    if points:
                        series.append(
                            {"label": str(series_label), "points": points}
                        )
            panels.append(
                {
                    "id": panel["id"],
                    "title": panel["title"],
                    "unit": panel["unit"],
                    "hint": panel.get("hint") or "",
                    "series": series,
                }
            )
        return {
            "enabled": True,
            "generated_at": generated_at,
            "engine_reachable": engine_ok,
            "range": range_key,
            "step": step,
            "panels": panels,
        }

    def logs_payload(self, service: str = "all", limit: int = 200) -> dict[str, Any]:
        service = service if service in LOG_SERVICES else "all"
        limit = max(1, min(int(limit), 500))
        generated_at = datetime.now(timezone.utc).isoformat()
        engine_ok = self.running_snapshot()[0]
        if not self.loki_url:
            return {
                "enabled": False,
                "generated_at": generated_at,
                "engine_reachable": engine_ok,
                "service": service,
                "error": "loki_unavailable",
                "lines": [],
            }
        if service == "all":
            query = '{job="docker"}'
        else:
            query = '{job="docker", service="%s"}' % service
        end_ns = int(time.time() * 1_000_000_000)
        start_ns = end_ns - 3600 * 1_000_000_000
        params = urllib.parse.urlencode(
            {
                "query": query,
                "limit": limit,
                "start": start_ns,
                "end": end_ns,
                "direction": "backward",
            }
        )
        try:
            request = urllib.request.Request(
                f"{self.loki_url}/loki/api/v1/query_range?{params}",
                headers={"Accept": "application/json"},
            )
            with urllib.request.urlopen(request, timeout=4) as response:
                payload = json.load(response)
        except Exception:  # noqa: BLE001 - the section degrades instead of failing
            return {
                "enabled": False,
                "generated_at": generated_at,
                "engine_reachable": engine_ok,
                "service": service,
                "error": "loki_unavailable",
                "lines": [],
            }
        lines = []
        for stream in (payload.get("data") or {}).get("result") or []:
            labels = stream.get("stream") or {}
            for timestamp, line in stream.get("values") or []:
                try:
                    seconds = float(timestamp) / 1_000_000_000
                except (TypeError, ValueError):
                    seconds = 0.0
                lines.append(
                    {
                        "ts": seconds,
                        "service": labels.get("service") or "unknown",
                        "container": labels.get("container") or "",
                        "line": str(line),
                    }
                )
        lines.sort(key=lambda item: item["ts"], reverse=True)
        return {
            "enabled": True,
            "generated_at": generated_at,
            "engine_reachable": engine_ok,
            "service": service,
            "lines": lines[:limit],
        }

    def diagnostics_payload(self) -> dict[str, Any]:
        inventory = self.inventory_payload()
        engine_ok, _ = self.running_snapshot()
        return {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "engine_reachable": engine_ok,
            "readiness": self.readiness.snapshot(),
            "resources": inventory.get("resources") or {},
            "disk": self.disk_payload(),
            "capture": self.capture,
            "monitoring": {
                "prometheus_url": self.prometheus_url,
                "loki_url": self.loki_url,
            },
            "endpoints": webui.endpoint_list(),
        }

    def engine_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "enabled": False,
            "engine_reachable": False,
            "paused": self._paused,
            "running": [],
            "profiles": {"active": None, "profiles": []},
            "version": {},
            "hardware": {},
            "error": "",
        }
        try:
            payload["running"] = self.engine.running()
        except gateway.GatewayError as exc:
            payload["error"] = exc.message
            return payload
        payload["enabled"] = True
        payload["engine_reachable"] = True
        for key, call in (
            ("profiles", self.engine.profiles),
            ("version", self.engine.version),
            ("hardware", self.engine.hardware),
        ):
            try:
                payload[key] = call()
            except gateway.GatewayError:
                # Older llama-swap builds may not expose every endpoint.
                pass
        return payload

    def engine_load(self, model: str) -> dict[str, Any]:
        model = str(model or "").strip()
        if not model:
            raise gateway.GatewayError("model_missing", "model is required", status=400)
        self.refresh_inventory()
        record = next(
            (
                item
                for item in self.inventory.get("models") or []
                if item.get("id") == model
            ),
            None,
        )
        if record is None:
            raise gateway.GatewayError("model_missing", f"model {model} is not in the inventory", status=404)
        if record.get("verdict") in {"too_big", "error"}:
            raise gateway.GatewayError("model_not_runnable", f"fit verdict is {record.get('verdict')}", status=409)
        return self.engine.load(model)

    def engine_unload(self, model: str | None) -> dict[str, Any]:
        model = str(model or "").strip()
        if model:
            return self.engine.unload(model)
        return self.engine.unload_all()

    def engine_set_paused(self, paused: bool) -> dict[str, Any]:
        result = self.engine.pause() if paused else self.engine.resume()
        self._paused = bool(result.get("paused", paused))
        return {"ok": True, "paused": self._paused}

    def engine_set_profile(self, name: str | None) -> dict[str, Any]:
        result = self.engine.set_profile(name)
        return {"ok": True, "active": result.get("active")}

    def engine_logs(self, limit: int = 200) -> dict[str, Any]:
        try:
            return {"enabled": True, "lines": self.engine.logs(limit)}
        except gateway.GatewayError as exc:
            return {"enabled": False, "error": exc.code, "message": exc.message, "lines": []}

    def state_timeline_payload(self, range_key: str = "1h") -> dict[str, Any]:
        if range_key not in CHART_RANGES:
            range_key = "1h"
        span, step = CHART_RANGES[range_key]
        end = int(time.time())
        start = end - span
        try:
            data = self.prom_client.query_range("llm_model_state", start, end, step)
        except gateway.GatewayError as exc:
            return {
                "enabled": False,
                "range": range_key,
                "step": step,
                "error": exc.code,
                "message": exc.message,
                "models": [],
            }
        models: dict[str, list[dict[str, Any]]] = {}
        for item in data.get("result") or []:
            if not isinstance(item, dict):
                continue
            metric = item.get("metric") or {}
            model = str(metric.get("model") or "")
            state = str(metric.get("state") or "")
            values = item.get("values") or []
            if not model or not state:
                continue
            for point in values:
                try:
                    timestamp = float(point[0])
                    active = float(point[1]) > 0.5
                except (TypeError, ValueError, IndexError):
                    continue
                if not active:
                    continue
                # A state series stops receiving samples when the state
                # changes. Extend its last point by one scrape step, but not
                # past the requested range, so consecutive states do not
                # overlap.
                end_ts = min(float(end), timestamp + step)
                if end_ts <= timestamp:
                    continue
                models.setdefault(model, []).append(
                    {"state": state, "start": timestamp, "end": end_ts}
                )
        merged_models = []
        for model, segments in sorted(models.items()):
            segments.sort(key=lambda item: item["start"])
            merged: list[dict[str, Any]] = []
            for segment in segments:
                if (
                    merged
                    and merged[-1]["state"] == segment["state"]
                    and segment["start"] <= merged[-1]["end"] + 1
                ):
                    merged[-1]["end"] = max(merged[-1]["end"], segment["end"])
                else:
                    merged.append(dict(segment))
            if merged:
                merged_models.append({"model": model, "segments": merged})
        return {
            "enabled": True,
            "range": range_key,
            "step": step,
            "models": merged_models,
        }

    def explore_prom(self, expression: str, range_key: str = "1h") -> dict[str, Any]:
        expression = str(expression or "").strip()
        if not expression:
            raise gateway.GatewayError("query_required", "query is required", status=400)
        if len(expression) > 4000:
            raise gateway.GatewayError("query_too_long", "query is too long", status=400)
        if range_key not in CHART_RANGES:
            range_key = "1h"
        span, step = CHART_RANGES[range_key]
        end = int(time.time())
        start = end - span
        data = self.prom_client.query_range(expression, start, end, step)
        result_type = str(data.get("resultType") or "matrix")
        series = []
        rows = []
        for item in data.get("result") or []:
            if not isinstance(item, dict):
                continue
            metric = item.get("metric") or {}
            label = (
                metric.get("model")
                or metric.get("name")
                or metric.get("instance")
                or metric.get("__name__")
                or "value"
            )
            values = item.get("values")
            if values is not None:
                points = []
                for timestamp, value in values:
                    try:
                        point = [float(timestamp), float(value)]
                    except (TypeError, ValueError):
                        continue
                    if not all(math.isfinite(part) for part in point):
                        continue
                    points.append(point)
                if points:
                    series.append({"label": str(label), "points": points})
                continue
            if item.get("value") is not None:
                try:
                    value = float(item["value"][1])
                except (TypeError, ValueError, IndexError):
                    continue
                if not math.isfinite(value):
                    continue
                rows.append({"labels": metric, "value": value})
        return {
            "enabled": True,
            "engine_reachable": self.running_snapshot()[0],
            "query": expression,
            "range": range_key,
            "step": step,
            "resultType": result_type,
            "series": series,
            "rows": rows,
        }

    def explore_loki(
        self, query: str, range_key: str = "1h", limit: int = 200
    ) -> dict[str, Any]:
        query = str(query or "").strip()
        if not query:
            raise gateway.GatewayError("query_required", "query is required", status=400)
        if len(query) > 4000:
            raise gateway.GatewayError("query_too_long", "query is too long", status=400)
        if range_key not in CHART_RANGES:
            range_key = "1h"
        span, _step = CHART_RANGES[range_key]
        limit = max(1, min(int(limit), 1000))
        end_ns = int(time.time() * 1_000_000_000)
        start_ns = end_ns - span * 1_000_000_000
        streams = self.loki_client.query_range(query, start_ns, end_ns, limit)
        lines = []
        for stream in streams:
            labels = stream.get("stream") or {}
            for timestamp, line in stream.get("values") or []:
                try:
                    seconds = float(timestamp) / 1_000_000_000
                except (TypeError, ValueError):
                    seconds = 0.0
                lines.append(
                    {
                        "ts": seconds,
                        "service": labels.get("service") or "unknown",
                        "container": labels.get("container") or "",
                        "line": str(line),
                    }
                )
        lines.sort(key=lambda item: item["ts"], reverse=True)
        return {
            "enabled": True,
            "engine_reachable": self.running_snapshot()[0],
            "query": query,
            "range": range_key,
            "lines": lines[:limit],
        }

    def swap_reachable(self) -> bool:
        try:
            headers = {}
            if self.api_key:
                headers["Authorization"] = f"Bearer {self.api_key}"
            request = urllib.request.Request(self.swap_url + "/running", headers=headers)
            with urllib.request.urlopen(request, timeout=3) as response:
                response.read(1)
            return True
        except Exception:
            return False

    def metrics(self) -> str:
        states = self.refresh_lifecycle()
        lines: list[str] = []

        def add(name: str, kind: str, help_text: str) -> None:
            lines.append(f"# HELP {name} {help_text}")
            lines.append(f"# TYPE {name} {kind}")

        models = self.inventory.get("models") or []

        add("llm_models_total", "gauge", "Models discovered on disk")
        lines.append(f"llm_models_total {len(models)}")
        add("llm_models_runnable", "gauge", "Models that fit the machine")
        lines.append(
            f"llm_models_runnable {sum(1 for m in models if m.get('verdict') not in {'too_big', 'error'})}"
        )

        by_verdict: dict[str, int] = {}
        for model in models:
            verdict = str(model.get("verdict") or "unknown")
            by_verdict[verdict] = by_verdict.get(verdict, 0) + 1
        add("llm_models_fit", "gauge", "Discovered models by fit verdict")
        for verdict, count in sorted(by_verdict.items()):
            lines.append(f'llm_models_fit{{verdict="{_escape_label(verdict)}"}} {count}')

        add("llm_model_size_bytes", "gauge", "Model size on disk")
        for model in models:
            labels = (
                f'model="{_escape_label(model.get("id"))}",'
                f'quant="{_escape_label(model.get("quant") or "unknown")}"'
            )
            lines.append(f"llm_model_size_bytes{{{labels}}} {int(model.get('size_bytes') or 0)}")

        add("llm_model_context_tokens", "gauge", "Chosen context window")
        for model in models:
            lines.append(
                f'llm_model_context_tokens{{model="{_escape_label(model.get("id"))}"}} '
                f'{int(model.get("context") or 0)}'
            )

        add("llm_model_loaded", "gauge", "Whether the model process is ready")
        for model in models:
            state = str((states.get(str(model.get("id"))) or {}).get("state") or "")
            loaded = 1 if state in READY_STATES else 0
            lines.append(
                f'llm_model_loaded{{model="{_escape_label(model.get("id"))}"}} {loaded}'
            )

        add("llm_model_state", "gauge", "Observed lifecycle state of each model")
        for model in models:
            model_id = str(model.get("id"))
            state = str((states.get(model_id) or {}).get("state") or "cold")
            lines.append(
                f'llm_model_state{{model="{_escape_label(model_id)}",'
                f'state="{_escape_label(state)}"}} 1'
            )

        add(
            "llm_model_last_activity_timestamp_seconds",
            "gauge",
            "Unix timestamp of the latest Activity row per model, 0 when none",
        )
        for model in models:
            model_id = str(model.get("id"))
            activity_unix = float(
                (states.get(model_id) or {}).get("last_activity_unix") or 0
            )
            lines.append(
                f'llm_model_last_activity_timestamp_seconds{{model="{_escape_label(model_id)}"}} '
                f"{activity_unix:.0f}"
            )

        lines.append("# HELP llm_disk_free_bytes Free space on the models volume")
        lines.append("# TYPE llm_disk_free_bytes gauge")
        models_root = Path(os.environ.get("MODELS_MOUNT", "/models"))
        try:
            usage = shutil.disk_usage(models_root)
            lines.append(f'llm_disk_free_bytes{{path="{_escape_label(models_root)}"}} {usage.free}')
        except OSError:
            pass

        add("llm_requests_total", "counter", "Requests recorded by llama-swap Activity")
        add("llm_tokens_total", "counter", "Tokens recorded by llama-swap Activity")
        add("llm_request_duration_ms_sum", "counter", "Total request duration in ms")
        add("llm_request_duration_ms_count", "counter", "Requests with a recorded duration")
        add("llm_decode_tokens_per_second", "gauge", "Average decode tokens per second")

        for row in self.activity.rows():
            model, task, status, count, inp, out, cache, reasoning, duration, tps = row
            model_label = _escape_label(model)
            task_label = _escape_label(task or "chat")
            status_label = _escape_label(status)
            lines.append(
                f'llm_requests_total{{model="{model_label}",task="{task_label}",'
                f'status="{status_label}"}} {int(count)}'
            )
            for kind, value in (("input", inp), ("output", out), ("cache", cache), ("reasoning", reasoning)):
                lines.append(
                    f'llm_tokens_total{{model="{model_label}",type="{kind}"}} {int(value or 0)}'
                )
            lines.append(f'llm_request_duration_ms_sum{{model="{model_label}"}} {int(duration or 0)}')
            lines.append(f'llm_request_duration_ms_count{{model="{model_label}"}} {int(count)}')
            lines.append(
                f'llm_decode_tokens_per_second{{model="{model_label}"}} {float(tps or 0):.3f}'
            )

        return "\n".join(lines) + "\n"

    def prom_targets(self) -> list[dict[str, Any]]:
        parsed = urllib.parse.urlparse(self.swap_url)
        host = parsed.netloc or "llama-swap:8080"
        targets = []
        for model, state in self.running().items():
            if state != "ready":
                continue
            targets.append(
                {
                    "targets": [host],
                    "labels": {
                        "__metrics_path__": f"/upstream/{urllib.parse.quote(model, safe='')}/metrics",
                        "model": model,
                    },
                }
            )
        return targets

    def html(self, public_base: str | None = None) -> str:
        # The browser only sees the control origin; the page fetches JSON from
        # /api/* and never links to Grafana, Prometheus or the llama-swap UI.
        return webui.render_page()


def make_handler(state: AppState):
    class Handler(BaseHTTPRequestHandler):
        _request_id = ""
        _status = 500
        _sent = False

        def _send(
            self,
            status: int,
            content_type: str,
            body: bytes,
            headers: dict[str, str] | None = None,
        ) -> None:
            self._status = status
            self._sent = True
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Request-ID", self._request_id)
            for name, value in (headers or {}).items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status: int, data: Any) -> None:
            body = json.dumps(data, ensure_ascii=False, allow_nan=False).encode()
            self._send(status, "application/json", body)

        def _read_json(self) -> dict[str, Any]:
            raw_length = self.headers.get("Content-Length") or "0"
            try:
                length = int(raw_length)
            except ValueError as exc:
                raise ValueError("invalid Content-Length") from exc
            if length <= 0 or length > 2_000_000:
                raise ValueError("request body is missing or too large")
            try:
                data = json.loads(self.rfile.read(length))
            except ValueError as exc:
                raise ValueError("request body is not valid JSON") from exc
            if not isinstance(data, dict):
                raise ValueError("request body must be a JSON object")
            return data

        def _same_origin(self) -> bool:
            origin = self.headers.get("Origin")
            if not origin:
                return True
            host = self.headers.get("Host") or ""
            return origin.rstrip("/") in {f"http://{host}", f"https://{host}"}

        def _gateway_error(self, exc: gateway.GatewayError) -> None:
            self._json(
                exc.status,
                {"ok": False, "code": exc.code, "error": exc.message},
            )

        def _route_mutation(
            self, method: str, path: str, query: dict[str, list[str]]
        ) -> None:
            if not self._same_origin():
                self._json(403, {"ok": False, "code": "origin_rejected"})
                return
            try:
                data = self._read_json() if method in {"POST", "PUT"} else {}
                if method == "POST" and path == "/api/chat":
                    self._chat(data)
                    return
                if method == "POST" and path == "/api/engine/load":
                    self._json(200, state.engine_load(str(data.get("model") or "")))
                elif method == "POST" and path == "/api/engine/unload":
                    self._json(200, state.engine_unload(data.get("model")))
                elif method == "POST" and path == "/api/engine/unload_all":
                    self._json(200, state.engine_unload(None))
                elif method == "POST" and path == "/api/engine/pause":
                    self._json(200, state.engine_set_paused(True))
                elif method == "POST" and path == "/api/engine/resume":
                    self._json(200, state.engine_set_paused(False))
                elif method == "PUT" and path == "/api/engine/profile":
                    name = data.get("name")
                    if name is not None and not isinstance(name, str):
                        raise ValueError("profile name must be a string or null")
                    self._json(200, state.engine_set_profile(name))
                else:
                    self._json(404, {"ok": False, "code": "not_found"})
            except ValueError as exc:
                self._json(400, {"ok": False, "code": "bad_request", "error": str(exc)})
            except gateway.GatewayError as exc:
                self._gateway_error(exc)

        def _chat(self, data: dict[str, Any]) -> None:
            model = str(data.get("model") or "").strip()
            messages = data.get("messages")
            if not model:
                raise ValueError("model is required")
            if not isinstance(messages, list) or not messages:
                raise ValueError("messages must be a non-empty list")
            if len(messages) > 200:
                raise ValueError("too many messages")
            if len(json.dumps(messages)) > 1_000_000:
                raise ValueError("messages are too large")
            state.refresh_inventory()
            record = next(
                (
                    item
                    for item in state.inventory.get("models") or []
                    if item.get("id") == model
                ),
                None,
            )
            if record is None:
                raise gateway.GatewayError(
                    "model_missing", f"model {model} is not in the inventory", status=404
                )
            if record.get("verdict") in {"too_big", "error"}:
                raise gateway.GatewayError(
                    "model_not_runnable",
                    f"fit verdict is {record.get('verdict')}",
                    status=409,
                )
            payload: dict[str, Any] = {
                "model": model,
                "messages": messages,
                "stream": True,
            }
            for key in ("temperature", "top_p", "max_tokens"):
                value = data.get(key)
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    payload[key] = value
            upstream = state.engine.chat_stream(payload)
            self._status = 200
            self._sent = True
            self.close_connection = True
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("X-Accel-Buffering", "no")
            self.send_header("Connection", "close")
            self.send_header("X-Request-ID", self._request_id)
            self.end_headers()
            try:
                for chunk in upstream:
                    if chunk:
                        self.wfile.write(chunk)
                        self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                pass
            finally:
                upstream.close()

        def _route(self, method: str, path: str, query: dict[str, list[str]]) -> None:
            if method != "GET":
                self._route_mutation(method, path, query)
                return
            if path == "/health":
                self._send(200, "text/plain; charset=utf-8", b"OK\n")
            elif path in {"/healthz", "/v2/health/live"}:
                self._json(200, {"ok": True, "code": "ok"})
            elif path in {"/readyz", "/v2/health/ready"}:
                result = state.readiness.snapshot()
                self._json(readiness_status(result), result)
            elif path.startswith("/v2/models/") and path.endswith("/ready"):
                model_id = urllib.parse.unquote(
                    path[len("/v2/models/"): -len("/ready")]
                ).strip("/")
                state.refresh_inventory()
                model = next(
                    (
                        item
                        for item in state.inventory.get("models") or []
                        if item.get("id") == model_id
                    ),
                    None,
                )
                # The snapshot is cached, so a probe loop does not hammer the
                # engine. A missing model returns 404 without probing at all.
                readiness = None if model is None else state.readiness.snapshot()
                result = model_readiness(model, model_id, readiness)
                self._json(model_readiness_status(result), result)
            elif path == "/metrics":
                self._send(200, "text/plain; version=0.0.4; charset=utf-8", state.metrics().encode())
            elif path == "/prom_targets":
                body = json.dumps(state.prom_targets()).encode()
                self._send(200, "application/json", body)
            elif path == "/inventory":
                body = json.dumps(state.inventory_payload(), ensure_ascii=False, indent=2).encode()
                self._send(200, "application/json", body)
            elif path == "/state":
                body = json.dumps(state.state_payload(), ensure_ascii=False, indent=2).encode()
                self._send(200, "application/json", body)
            elif path == "/api/overview":
                self._json(200, state.overview_payload())
            elif path == "/api/models":
                inventory = state.inventory_payload()
                self._json(
                    200,
                    {
                        "generated_at": inventory.get("generated_at"),
                        "engine_reachable": state.running_snapshot()[0],
                        "resources": inventory.get("resources") or {},
                        "models": inventory.get("models") or [],
                    },
                )
            elif path == "/api/activity":
                raw_limit = (query.get("limit") or ["100"])[0]
                try:
                    limit = int(raw_limit)
                except ValueError:
                    limit = 100
                self._json(200, state.activity_payload(limit))
            elif path == "/api/charts":
                range_key = (query.get("range") or ["1h"])[0]
                self._json(200, state.charts_payload(range_key))
            elif path == "/api/logs":
                service = (query.get("service") or ["all"])[0]
                raw_limit = (query.get("limit") or ["200"])[0]
                try:
                    limit = int(raw_limit)
                except ValueError:
                    limit = 200
                self._json(200, state.logs_payload(service, limit))
            elif path == "/api/diagnostics":
                self._json(200, state.diagnostics_payload())
            elif path == "/api/engine":
                self._json(200, state.engine_payload())
            elif path == "/api/engine/logs":
                raw_limit = (query.get("limit") or ["200"])[0]
                try:
                    limit = int(raw_limit)
                except ValueError:
                    limit = 200
                self._json(200, state.engine_logs(limit))
            elif path == "/api/state_timeline":
                range_key = (query.get("range") or ["1h"])[0]
                self._json(200, state.state_timeline_payload(range_key))
            elif path == "/api/explore/prom":
                expression = (query.get("query") or [""])[0]
                range_key = (query.get("range") or ["1h"])[0]
                try:
                    self._json(200, state.explore_prom(expression, range_key))
                except gateway.GatewayError as exc:
                    self._gateway_error(exc)
            elif path == "/api/explore/loki":
                expression = (query.get("query") or [""])[0]
                range_key = (query.get("range") or ["1h"])[0]
                raw_limit = (query.get("limit") or ["200"])[0]
                try:
                    limit = int(raw_limit)
                except ValueError:
                    limit = 200
                try:
                    self._json(200, state.explore_loki(expression, range_key, limit))
                except gateway.GatewayError as exc:
                    self._gateway_error(exc)
            elif path.startswith("/preflight/"):
                state.refresh_inventory()
                model_id = urllib.parse.unquote(path[len("/preflight/"):]).strip("/")
                model = next(
                    (
                        item
                        for item in state.inventory.get("models") or []
                        if item.get("id") == model_id
                    ),
                    None,
                )
                result = build_preflight(model, model_id, state.swap_reachable())
                body = json.dumps(result, ensure_ascii=False).encode()
                self._send(http_status(result["code"]), "application/json", body)
            elif path.startswith("/static/"):
                asset = webui.static_asset(path[len("/static/"):])
                if asset is None:
                    self._send(404, "text/plain; charset=utf-8", b"not found\n")
                else:
                    body, content_type = asset
                    self._send(
                        200,
                        content_type,
                        body,
                        {"Cache-Control": "no-cache"},
                    )
            elif path in webui.PAGE_PATHS:
                self._send(
                    200,
                    "text/html; charset=utf-8",
                    state.html().encode(),
                    {"Cache-Control": "no-store"},
                )
            else:
                self._send(404, "text/plain; charset=utf-8", b"not found\n")

        def _handle(self, method: str) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            if path != "/" and path.endswith("/"):
                path = path.rstrip("/")
            query = urllib.parse.parse_qs(parsed.query)
            self._request_id = clean_request_id(self.headers.get("X-Request-ID"))
            self._status = 500
            self._sent = False
            started = time.time()
            try:
                self._route(method, path, query)
            except Exception as exc:  # noqa: BLE001 - one bad request must not kill the server
                log_event(
                    "error",
                    "control",
                    "http_failed",
                    method=method,
                    path=path,
                    error=str(exc),
                    request_id=self._request_id,
                )
                if not self._sent:
                    self._json(500, {"ok": False, "code": "internal_error"})
            finally:
                log_event(
                    "info",
                    "control",
                    "http",
                    method=method,
                    path=path,
                    status=self._status,
                    duration_ms=round((time.time() - started) * 1000, 2),
                    request_id=self._request_id,
                )

        def do_GET(self) -> None:  # noqa: N802
            self._handle("GET")

        def do_POST(self) -> None:  # noqa: N802
            self._handle("POST")

        def do_PUT(self) -> None:  # noqa: N802
            self._handle("PUT")

        def log_message(self, *_args: Any) -> None:
            return

    return Handler


def serve(state: AppState, port: int) -> None:
    server = ThreadingHTTPServer(("0.0.0.0", port), make_handler(state))
    log_event("info", "control", "serve", port=port)
    server.serve_forever()


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def main() -> int:
    parser = argparse.ArgumentParser(description="Model Depot scanner")
    parser.add_argument("--models-dir", default=os.environ.get("MODELS_DIR", "/models"))
    parser.add_argument("--config-dir", default=os.environ.get("CONFIG_DIR", "/config"))
    parser.add_argument("--defaults", default=None)
    parser.add_argument("--resources", default=os.environ.get("RESOURCES_FILE", DEFAULT_RESOURCES_FILE))
    parser.add_argument("--cache", default=os.environ.get("SCAN_CACHE_FILE"))
    parser.add_argument("--mount", default=os.environ.get("MODELS_MOUNT", "/models"))
    parser.add_argument("--binary", default=os.environ.get("LLAMA_SERVER_BIN", "llama-server"))
    parser.add_argument("--activity-db", default=os.environ.get("ACTIVITY_DB", DEFAULT_ACTIVITY_DB))
    parser.add_argument("--swap-url", default=os.environ.get("LLAMA_SWAP_URL", "http://llama-swap:8080"))
    parser.add_argument(
        "--swap-public-url",
        default=os.environ.get("LLAMA_SWAP_PUBLIC_URL", ""),
        help="browser-facing llama-swap origin; derived from the request Host if empty",
    )
    parser.add_argument("--api-key", default=os.environ.get("API_KEY", ""))
    parser.add_argument("--interval", type=int, default=0)
    parser.add_argument("--port", type=int, default=int(os.environ.get("CONTROL_PORT", "9095")))
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--serve", action="store_true")
    args = parser.parse_args()

    config_dir = Path(args.config_dir)
    config_dir.mkdir(parents=True, exist_ok=True)
    defaults_path = Path(args.defaults) if args.defaults else config_dir / "defaults.yaml"
    defaults = load_defaults(defaults_path)
    resources = load_resources(Path(args.resources))
    models_dir = Path(args.models_dir)
    models_dir.mkdir(parents=True, exist_ok=True)

    store_path = "/data/metrics.db" if _writable_dir(Path("/data")) else None
    api_key = args.api_key or None
    capture = capture_policy()

    if args.cache:
        cache_path = Path(args.cache)
    elif _writable_dir(Path("/data")):
        cache_path = Path("/data/scan_cache.json")
    else:
        cache_path = config_dir / "scan_cache.json"
    state_path = (
        Path("/data/state.json")
        if _writable_dir(Path("/data"))
        else config_dir / "data" / "state.json"
    )

    log_event(
        "info",
        "control",
        "startup",
        capture="on" if capture["enabled"] else "off",
        capture_buffer_mb=capture["buffer_mb"],
        capture_retention_hours=capture["retention_hours"],
        capture_persist=bool(capture["enabled"] and store_path),
    )
    if capture["reason"]:
        log_event(
            "warning",
            "control",
            "capture_disabled",
            reason=capture["reason"],
        )

    def run_scan() -> None:
        scan_once(
            models_dir=models_dir,
            config_dir=config_dir,
            defaults=defaults,
            resources=resources,
            cache_path=cache_path,
            mount=args.mount,
            binary=args.binary,
            api_key=api_key,
            store_path=store_path,
            capture_buffer_mb=capture["buffer_mb"],
        )
        if store_path:
            deleted = prune_captures(
                captures_path(store_path), capture["retention_hours"]
            )
            if deleted:
                log_event(
                    "info",
                    "control",
                    "capture_prune",
                    deleted=deleted,
                    retention_hours=capture["retention_hours"],
                )

    if args.once:
        run_scan()
        return 0

    def scan_safely() -> None:
        try:
            run_scan()
        except Exception as exc:  # noqa: BLE001 - keep the loop alive
            log_event("error", "control", "scan_failed", error=str(exc))

    interval = args.interval or int(defaults.get("scan_interval_seconds") or 60)
    stopping = threading.Event()

    def stop(_signum, _frame) -> None:
        stopping.set()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    try:
        hot_window_seconds = int(
            defaults.get("hot_window_seconds", DEFAULT_HOT_WINDOW_SECONDS)
        )
    except (TypeError, ValueError):
        hot_window_seconds = DEFAULT_HOT_WINDOW_SECONDS

    state = AppState(
        config_dir,
        args.activity_db,
        args.swap_url,
        api_key,
        hot_window_seconds=hot_window_seconds,
        state_path=state_path,
        swap_public_url=args.swap_public_url or None,
    )

    def refresh_state_safely() -> None:
        try:
            state.refresh_lifecycle()
        except Exception as exc:  # noqa: BLE001 - state must not stop the loop
            log_event("error", "control", "state_failed", error=str(exc))

    if args.serve:
        # Render the config before the HTTP server answers, so a liveness probe
        # implies the first scan finished. The loop then starts after one period.
        scan_safely()
        refresh_state_safely()
        threading.Thread(target=serve, args=(state, args.port), daemon=True).start()

        def state_loop() -> None:
            # A 5s cadence keeps `hot` visible within the acceptance window,
            # independently of the 60s scanner and the 5s Prometheus scrape.
            while not stopping.wait(5):
                refresh_state_safely()

        threading.Thread(target=state_loop, daemon=True).start()
        stopping.wait(interval)

    while not stopping.is_set():
        scan_safely()
        stopping.wait(interval)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
