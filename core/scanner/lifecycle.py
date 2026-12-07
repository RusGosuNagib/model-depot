"""Observed model lifecycle state derived from llama-swap and Activity.

The tracker is a pure view over the engine's ``/running`` snapshot, the latest
Activity row per model and the persisted state file. It has no timers: every
refresh recomputes the state from those inputs, so a stopped deployment cannot
leave a late callback behind to overwrite its replacement.

Windows are measured on ``time.monotonic()``; wall time is used only for the
displayed ``state_since``/``last_activity`` values and for anchoring a window
once after a restart.
"""

from __future__ import annotations

import copy
import json
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from logutil import log_event

COLD = "cold"
LOADING = "loading"
HOT = "hot"
WARM = "warm"
UNLOADING = "unloading"
FAILED = "failed"
UNAVAILABLE = "unavailable"

STATES = (COLD, LOADING, HOT, WARM, UNLOADING, FAILED, UNAVAILABLE)
READY_STATES = {HOT, WARM}
DEFAULT_HOT_WINDOW_SECONDS = 300


def _iso(ts: float | None) -> str:
    if ts is None:
        return ""
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_iso(value: Any) -> float | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _as_number(value: Any, default: float, kind: type) -> float | int:
    try:
        return kind(value)
    except (TypeError, ValueError):
        return default


def _read_state(path: Path) -> dict[str, Any]:
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        log_event("warning", "control", "state_read_failed", path=str(path), error=str(exc))
        return {}
    return data if isinstance(data, dict) else {}


class LifecycleTracker:
    def __init__(
        self,
        state_path: str | Path,
        hot_window_seconds: int = DEFAULT_HOT_WINDOW_SECONDS,
        *,
        now_wall: float | None = None,
        now_mono: float | None = None,
    ):
        self.state_path = Path(state_path)
        self.hot_window_seconds = max(0, int(hot_window_seconds))
        self._lock = threading.RLock()
        self._models: dict[str, dict[str, Any]] = {}
        self._saved: dict[str, dict[str, Any]] = {}
        self._activity_mono: dict[str, float] = {}
        self._ready_mono: dict[str, float] = {}
        self._last_refresh = None
        self._load(
            time.time() if now_wall is None else now_wall,
            time.monotonic() if now_mono is None else now_mono,
        )

    def _load(self, now_wall: float, now_mono: float) -> None:
        raw = _read_state(self.state_path)
        models = raw.get("models")
        if not isinstance(models, dict):
            models = {}
        loaded: dict[str, dict[str, Any]] = {}
        for model_id, record in models.items():
            if not isinstance(model_id, str) or not isinstance(record, dict):
                continue
            state = record.get("state")
            if state not in STATES:
                continue
            loaded[model_id] = {
                "state": state,
                "state_since": str(record.get("state_since") or ""),
                "last_error": str(record.get("last_error") or ""),
                "ready_since": str(record.get("ready_since") or ""),
                "last_activity": str(record.get("last_activity") or ""),
                "last_activity_unix": float(
                    _as_number(record.get("last_activity_unix"), 0.0, float)
                ),
                "last_activity_id": int(
                    _as_number(record.get("last_activity_id"), 0, int)
                ),
            }
            activity_at = _parse_iso(loaded[model_id]["last_activity"])
            if activity_at is not None:
                self._activity_mono[model_id] = now_mono - max(0.0, now_wall - activity_at)
            ready_at = _parse_iso(loaded[model_id]["ready_since"])
            if ready_at is None and state in READY_STATES:
                ready_at = _parse_iso(loaded[model_id]["state_since"])
            if ready_at is not None:
                self._ready_mono[model_id] = now_mono - max(0.0, now_wall - ready_at)
        self._models = loaded
        self._saved = copy.deepcopy(loaded)

    def snapshot(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            return copy.deepcopy(self._models)

    def model_state(self, model_id: str) -> dict[str, Any] | None:
        with self._lock:
            record = self._models.get(model_id)
            return copy.deepcopy(record) if record else None

    def _save(self, now_wall: float) -> None:
        payload = {
            "version": 1,
            "updated_at": _iso(now_wall),
            "hot_window_seconds": self.hot_window_seconds,
            "models": self._models,
        }
        text = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.state_path.with_name(self.state_path.name + ".tmp")
            tmp.write_text(text, encoding="utf-8")
            os.replace(tmp, self.state_path)
        except OSError as exc:
            log_event(
                "warning",
                "control",
                "state_write_failed",
                path=str(self.state_path),
                error=str(exc),
            )

    def _ready_state(self, model_id: str, previous: Mapping[str, Any], now_mono: float) -> str:
        was_ready = previous.get("state") in READY_STATES
        if model_id not in self._ready_mono or not was_ready:
            self._ready_mono[model_id] = now_mono
        base = self._ready_mono[model_id]
        if was_ready and model_id in self._activity_mono:
            base = max(base, self._activity_mono[model_id])
        return HOT if now_mono - base <= self.hot_window_seconds else WARM

    def _is_new_failure(
        self, previous: Mapping[str, Any], activity: Mapping[str, Any] | None
    ) -> bool:
        if not activity or int(activity.get("status") or 0) < 500:
            return False
        return previous.get("last_activity_id") != int(activity.get("id") or 0)

    def refresh(
        self,
        models: list[dict[str, Any]],
        running: Mapping[str, str],
        engine_ok: bool,
        activity: Mapping[str, Mapping[str, Any]],
        *,
        now_wall: float | None = None,
        now_mono: float | None = None,
    ) -> dict[str, dict[str, Any]]:
        """Recompute every model state and persist changed transitions."""
        now_wall = time.time() if now_wall is None else now_wall
        now_mono = time.monotonic() if now_mono is None else now_mono
        with self._lock:
            # Two refresh paths (the 5s loop and an HTTP handler) may finish out
            # of order. An older snapshot must not overwrite a newer one.
            if self._last_refresh is not None and now_mono < self._last_refresh:
                return copy.deepcopy(self._models)
            self._last_refresh = now_mono

            next_models: dict[str, dict[str, Any]] = {}
            for model in models:
                model_id = str(model.get("id") or "")
                if not model_id:
                    continue
                previous = self._models.get(model_id) or {}
                row = activity.get(model_id)
                if row:
                    row_id = int(row.get("id") or 0)
                    if previous.get("last_activity_id") != row_id:
                        row_ts = float(row.get("ts_created") or 0)
                        self._activity_mono[model_id] = now_mono - max(
                            0.0, now_wall - row_ts
                        )
                    last_activity = _iso(float(row.get("ts_created") or 0))
                    last_activity_unix = float(row.get("ts_created") or 0)
                    last_activity_id = row_id
                else:
                    last_activity = str(previous.get("last_activity") or "")
                    last_activity_unix = float(previous.get("last_activity_unix") or 0)
                    last_activity_id = int(previous.get("last_activity_id") or 0)

                raw = str(running.get(model_id) or "")
                verdict = str(model.get("verdict") or "")
                state = COLD
                last_error = ""
                ready_since = ""

                if verdict in {"too_big", "error", "unlaunchable"}:
                    state = UNAVAILABLE
                    last_error = str(model.get("reason_code") or verdict)
                elif not engine_ok:
                    state = UNAVAILABLE
                    last_error = "engine_unavailable"
                elif raw == "starting":
                    state = LOADING
                elif raw == "stopping":
                    state = UNLOADING
                elif raw == "ready":
                    state = self._ready_state(model_id, previous, now_mono)
                    if previous.get("state") in READY_STATES and previous.get("ready_since"):
                        ready_since = str(previous["ready_since"])
                    else:
                        ready_since = _iso(now_wall)
                elif self._is_new_failure(previous, row):
                    state = FAILED
                    last_error = str(row.get("error") or f"HTTP {row.get('status')}")
                elif (
                    previous.get("state") == FAILED
                    and row
                    and int(row.get("id") or 0) != previous.get("last_activity_id")
                    and int(row.get("status") or 0) < 500
                ):
                    state = COLD
                elif previous.get("state") == FAILED:
                    state = FAILED
                    last_error = str(previous.get("last_error") or "last load failed")
                else:
                    state = COLD

                if state not in READY_STATES:
                    self._ready_mono.pop(model_id, None)
                state_since = (
                    str(previous.get("state_since") or "")
                    if previous.get("state") == state
                    else ""
                )
                if not state_since:
                    state_since = _iso(now_wall)
                next_models[model_id] = {
                    "state": state,
                    "state_since": state_since,
                    "last_error": last_error,
                    "ready_since": ready_since,
                    "last_activity": last_activity,
                    "last_activity_unix": last_activity_unix,
                    "last_activity_id": last_activity_id,
                }

            # Forget models that left the inventory, along with their anchors.
            for model_id in set(self._activity_mono) - set(next_models):
                self._activity_mono.pop(model_id, None)
            for model_id in set(self._ready_mono) - set(next_models):
                self._ready_mono.pop(model_id, None)

            self._models = next_models
            if next_models != self._saved:
                self._saved = copy.deepcopy(next_models)
                self._save(now_wall)
            return copy.deepcopy(next_models)
