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
import html
import json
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

SHARD_RE = re.compile(r"^(?P<stem>.+?)-(?P<index>\d{5})-of-(?P<total>\d{5})\.gguf$", re.I)
QUANT_RE = re.compile(
    r"(IQ\d+_[A-Z0-9]+|Q\d+_K_[A-Z]+|Q\d+_[A-Z0-9]+|F16|BF16|F32)", re.I
)

DEFAULT_RESOURCES_FILE = "/config/resources.json"
DEFAULT_ACTIVITY_DB = "/data/metrics.db"
DEFAULT_CACHE_FILE = "/data/scan_cache.json"

# Request/response captures store prompt and completion text. They are opt-in
# through CAPTURE_BUFFER_MB; a persisted capture database is pruned after
# CAPTURE_RETENTION_HOURS even if captures were later disabled.
DEFAULT_CAPTURE_RETENTION_HOURS = 24
DEFAULT_LOG_TO_STDOUT = "proxy,http"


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


def build_cmd(
    entry: dict[str, Any],
    models_root: Path,
    mount: str,
    binary: str,
    decision: dict[str, Any],
    override: dict[str, Any],
    defaults: dict[str, Any],
) -> str:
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
    return " ".join(parts)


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
        if cached.get("mtime") == mtime and cached.get("size") == size:
            meta = cached.get("meta") or {}
            meta_error = cached.get("error")
        else:
            meta_error = None
            try:
                meta = parse_gguf(entry["main"])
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
        cache_next[cache_key] = {"mtime": mtime, "size": size, "meta": meta, "error": meta_error}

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
            cmd = (
                build_cmd(entry, models_root, mount, binary, decision, override, defaults)
                if decision["verdict"] not in {"too_big", "error"}
                else ""
            )

        range_text = (
            f" ({decision['ctx_min']}-{decision['ctx_max']})"
            if decision["ctx_max"]
            else ""
        )
        description = (
            f"{quant or '?'} | {size / GIB:.1f} GiB | {decision['device']} | "
            f"ctx {decision['context']}{range_text} | {decision['verdict']}"
        )
        models.append(
            {
                "id": model_id,
                "name": name,
                "description": description,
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
    ):
        self.config_dir = config_dir
        self.inventory: dict[str, Any] = {}
        self.activity = ActivityMetrics(activity_db)
        self.swap_url = swap_url.rstrip("/")
        self.swap_public_url = (swap_public_url or "").rstrip("/") or None
        self.api_key = api_key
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
        states = self.refresh_lifecycle()
        models = self.inventory.get("models") or []
        resources = self.inventory.get("resources") or {}
        accelerator = resources.get("accelerator") or {}
        public_base = html.escape((public_base or self.public_swap_base()).rstrip("/"))

        rows = []
        for model in models:
            model_id = str(model.get("id"))
            record = states.get(model_id) or {}
            context = str(model.get("context"))
            if model.get("ctx_max"):
                context = f"{context} ({model.get('ctx_min')}-{model.get('ctx_max')})"
            rows.append(
                "<tr>"
                f"<td>{html.escape(model_id)}</td>"
                f"<td>{int(model.get('size_bytes') or 0) / GIB:.1f} GiB</td>"
                f"<td>{html.escape(str(model.get('quant') or '?'))}</td>"
                f"<td>{html.escape(str(model.get('device')))}</td>"
                f"<td>{html.escape(context)}</td>"
                f"<td>{html.escape(str(record.get('state') or 'cold'))}</td>"
                f"<td>{html.escape(str(record.get('state_since') or ''))}</td>"
                f"<td>{html.escape(str(record.get('last_error') or ''))}</td>"
                f"<td>{html.escape(str(model.get('verdict')))}</td>"
                "</tr>"
            )

        return f"""<!doctype html>
<html lang="en">
<meta charset="utf-8">
<title>Model Depot</title>
<style>
  body {{ font-family: system-ui, sans-serif; margin: 2rem; color: #ddd; background: #111; }}
  table {{ border-collapse: collapse; width: 100%; }}
  th, td {{ text-align: left; padding: .4rem .6rem; border-bottom: 1px solid #333; }}
  a {{ color: #7cc4ff; }}
  .muted {{ color: #888; }}
</style>
<h1>Model Depot</h1>
<p class="muted">
  {html.escape(str(resources.get('platform') or ''))} ·
  {html.escape(str(accelerator.get('name') or 'no accelerator'))} ·
  <a href="{public_base}/v1/models">{public_base}/v1/models</a> ·
  <a href="{public_base}/ui">{public_base}/ui</a> ·
  <a href="/inventory">inventory JSON</a> ·
  <a href="/state">state JSON</a> ·
  <a href="/metrics">metrics</a>
</p>
<table>
  <thead><tr><th>Model</th><th>Size</th><th>Quant</th><th>Device</th><th>Context</th><th>State</th><th>Since</th><th>Last error</th><th>Verdict</th></tr></thead>
  <tbody>{''.join(rows)}</tbody>
</table>
</html>"""


def make_handler(state: AppState):
    class Handler(BaseHTTPRequestHandler):
        _request_id = ""
        _status = 500
        _sent = False

        def _send(self, status: int, content_type: str, body: bytes) -> None:
            self._status = status
            self._sent = True
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Request-ID", self._request_id)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status: int, data: Any) -> None:
            body = json.dumps(data, ensure_ascii=False).encode()
            self._send(status, "application/json", body)

        def _route(self, path: str) -> None:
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
            elif path == "/":
                self._send(
                    200,
                    "text/html; charset=utf-8",
                    state.html(state.public_swap_base(self.headers.get("Host"))).encode(),
                )
            else:
                self._send(404, "text/plain; charset=utf-8", b"not found\n")

        def do_GET(self) -> None:  # noqa: N802
            path = urllib.parse.urlparse(self.path).path
            self._request_id = clean_request_id(self.headers.get("X-Request-ID"))
            self._status = 500
            self._sent = False
            started = time.time()
            try:
                self._route(path)
            except Exception as exc:  # noqa: BLE001 - one bad request must not kill the server
                log_event(
                    "error",
                    "control",
                    "http_failed",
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
                    method="GET",
                    path=path,
                    status=self._status,
                    duration_ms=round((time.time() - started) * 1000, 2),
                    request_id=self._request_id,
                )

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
