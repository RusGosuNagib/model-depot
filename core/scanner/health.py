"""Liveness and readiness for the control service.

``/healthz`` answers "is the process alive"; ``/readyz`` answers "can the depot
serve a request": config rendered, first scan finished, auth configured and
llama-swap reachable. Checks use short timeouts and are cached so a probe loop
cannot hammer the engine.
"""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable

from logutil import utc_now

READINESS_TTL_SECONDS = 2.0
CHECK_TIMEOUT_SECONDS = 2.0

# First failure wins; auth is checked before engine because an empty key makes
# the engine probe fail for the wrong reason.
CHECK_ORDER = ("config", "inventory", "auth", "engine")
FAILURE_CODES = {
    "config": "config_missing",
    "inventory": "inventory_missing",
    "auth": "auth_missing",
    "engine": "engine_unavailable",
}


def check_config(config_dir: Path) -> dict[str, Any]:
    path = Path(config_dir) / "llama-swap.yaml"
    try:
        if path.stat().st_size > 0:
            return {"ok": True}
        return {"ok": False, "error": "config file is empty"}
    except FileNotFoundError:
        return {"ok": False, "error": "config file is missing"}
    except OSError as exc:
        return {"ok": False, "error": str(exc)}


def check_inventory(config_dir: Path) -> dict[str, Any]:
    path = Path(config_dir) / "inventory.json"
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        return {"ok": False, "models": 0, "error": "inventory is missing"}
    except (OSError, ValueError) as exc:
        return {"ok": False, "models": 0, "error": f"inventory is invalid: {exc}"}

    models = data.get("models") if isinstance(data, dict) else None
    if not isinstance(models, list):
        return {"ok": False, "models": 0, "error": "inventory has no models"}
    generated_at = data.get("generated_at")
    if not generated_at:
        return {"ok": False, "models": len(models), "error": "inventory has no generated_at"}
    return {"ok": True, "models": len(models), "generated_at": str(generated_at)}


def check_auth(api_key: str | None) -> dict[str, Any]:
    if api_key:
        return {"ok": True}
    return {"ok": False, "error": "API_KEY is empty"}


def probe_engine(
    swap_url: str | None,
    api_key: str | None,
    timeout: float = CHECK_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """Ask llama-swap for ``/running``; any answer below 400 counts as alive."""
    if not swap_url:
        return {"ok": False, "error": "engine url is not configured"}

    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    request = urllib.request.Request(swap_url.rstrip("/") + "/running", headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            response.read(1)
        return {"ok": True}
    except urllib.error.HTTPError as exc:
        return {"ok": False, "error": f"HTTP {exc.code}"}
    except Exception as exc:  # noqa: BLE001 - any network failure means not ready
        reason = getattr(exc, "reason", exc)
        return {"ok": False, "error": str(reason)}


def build_readiness(
    checks: dict[str, dict[str, Any]],
    checked_at: str | None = None,
) -> dict[str, Any]:
    code = "ok"
    for name in CHECK_ORDER:
        if not checks.get(name, {}).get("ok"):
            code = FAILURE_CODES[name]
            break
    return {
        "ok": code == "ok",
        "code": code,
        "checked_at": checked_at or utc_now(),
        "cached": False,
        "checks": checks,
    }


def readiness_status(result: dict[str, Any]) -> int:
    return 200 if result.get("ok") else 503


class Readiness:
    """Cached readiness snapshot for the control HTTP server."""

    def __init__(
        self,
        config_dir: Path,
        swap_url: str | None,
        api_key: str | None,
        ttl: float = READINESS_TTL_SECONDS,
        timeout: float = CHECK_TIMEOUT_SECONDS,
        engine_probe: Callable[[], dict[str, Any]] | None = None,
    ) -> None:
        self.config_dir = Path(config_dir)
        self.swap_url = swap_url
        self.api_key = api_key
        self.ttl = ttl
        self.timeout = timeout
        self._engine_probe = engine_probe or (
            lambda: probe_engine(self.swap_url, self.api_key, self.timeout)
        )
        self._lock = threading.Lock()
        self._at = 0.0
        self._result: dict[str, Any] | None = None

    def snapshot(self, now: float | None = None) -> dict[str, Any]:
        now = time.monotonic() if now is None else now
        # Single-flight: concurrent probes share one engine call and one cache
        # entry instead of stampeding llama-swap on a cold cache.
        with self._lock:
            if self._result is not None and now - self._at < self.ttl:
                cached = dict(self._result)
                cached["cached"] = True
                return cached

            config = check_config(self.config_dir)
            inventory = check_inventory(self.config_dir)
            auth = check_auth(self.api_key)
            if not auth["ok"]:
                engine: dict[str, Any] = {"ok": False, "error": "skipped: API_KEY is empty"}
            elif not (config["ok"] and inventory["ok"]):
                engine = {"ok": False, "error": "skipped: no rendered config or inventory yet"}
            else:
                engine = self._engine_probe()

            checks = {
                "config": config,
                "inventory": inventory,
                "auth": auth,
                "engine": engine,
            }
            result = build_readiness(checks)
            self._result = result
            self._at = now
            return result


def model_readiness(
    model: dict[str, Any] | None,
    model_id: str,
    readiness: dict[str, Any] | None,
) -> dict[str, Any]:
    """KServe-style readiness for one model.

    The depot is on-demand, so a runnable model counts as ready before it is
    loaded. Loading it just to answer a probe would defeat the TTL.

    ``readiness`` is the control snapshot, so a per-model probe agrees with
    ``/readyz`` and shares its cached engine call. It may be ``None`` when the
    model is missing; a runnable model needs it.
    """
    if model is None:
        return {
            "model": model_id,
            "ready": False,
            "code": "model_missing",
            "message": "model is not in the inventory",
        }

    verdict = str(model.get("verdict") or "")
    if verdict in {"too_big", "error", "unlaunchable"}:
        return {
            "model": model_id,
            "ready": False,
            "code": "model_not_runnable",
            "message": f"fit verdict is {verdict}",
        }

    if not readiness.get("ok"):
        code = str(readiness.get("code") or "engine_unavailable")
        return {
            "model": model_id,
            "ready": False,
            "code": code,
            "message": f"control is not ready: {code}",
        }

    return {
        "model": model_id,
        "ready": True,
        "code": "ok",
        "message": "runnable; the model is loaded on demand",
    }


def model_readiness_status(result: dict[str, Any]) -> int:
    if result.get("ready"):
        return 200
    if result.get("code") == "model_missing":
        return 404
    return 503
