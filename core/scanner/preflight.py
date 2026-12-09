"""Machine-readable preflight for one model in the inventory.

The object is served by the control HTTP server and consumed by the host
scripts. It never loads or unloads a model and never writes files.
"""

from __future__ import annotations

from typing import Any

GIB = 1024 ** 3

DEFAULT_SUGGESTIONS = {
    "model_missing": ["add the GGUF, then run refresh"],
    "gguf_invalid": ["re-download the model file and verify its checksum"],
    "engine_unavailable": ["start the stack: server.ps1 start / server.sh start"],
}


def _gib(value: int | float) -> float:
    return round(int(value or 0) / GIB, 2)


def _strategy(model: dict[str, Any], device: str) -> dict[str, Any]:
    for item in model.get("strategies") or []:
        if item.get("device") == device:
            return item
    return {}


def _base(model_id: str) -> dict[str, Any]:
    return {
        "model": model_id,
        "ok": False,
        "code": "unknown",
        "message": "",
        "details": {},
        "suggestions": [],
    }


def http_status(code: str) -> int:
    """HTTP status that matches the preflight code."""
    if code == "ok":
        return 200
    if code == "model_missing":
        return 404
    return 409


def build_preflight(
    model: dict[str, Any] | None,
    model_id: str,
    engine_ok: bool | None = None,
) -> dict[str, Any]:
    """Return one preflight object for an inventory entry.

    ``engine_ok`` is ``False`` when llama-swap cannot be reached; ``None``
    skips that check, which keeps the pure function testable.
    """
    if model is None:
        result = _base(model_id)
        result.update(
            code="model_missing",
            message="model is not in the inventory",
            suggestions=list(DEFAULT_SUGGESTIONS["model_missing"]),
        )
        return result

    details = {
        "device": model.get("device"),
        "engine": model.get("engine", "llama"),
        "context": model.get("context"),
        "ctx_min": model.get("ctx_min", 0),
        "ctx_max": model.get("ctx_max", 0),
        "need_bytes": model.get("need_bytes_min", 0),
        "budget_bytes": model.get("budget_bytes", 0),
        "reason_code": model.get("reason_code", ""),
    }
    suggestions = list(model.get("suggestions") or [])
    result = _base(model_id)
    result["details"] = details

    verdict = str(model.get("verdict") or "")
    if verdict == "error":
        result.update(
            code="gguf_invalid",
            message=str(model.get("reason") or "GGUF metadata could not be read"),
            suggestions=suggestions or list(DEFAULT_SUGGESTIONS["gguf_invalid"]),
        )
        return result

    if verdict == "too_big":
        gpu = _strategy(model, "gpu")
        cpu = _strategy(model, "cpu")
        streamed = _strategy(model, "streamed")
        details["vram_budget_bytes"] = gpu.get("budget_bytes", 0)
        details["ram_budget_bytes"] = cpu.get("budget_bytes", 0)
        if streamed:
            details["expert_bytes"] = streamed.get("expert_bytes", 0)
            details["resident_bytes"] = streamed.get("resident_bytes", 0)
        code = "vram_insufficient" if gpu.get("budget_bytes") else "ram_insufficient"
        need = int(model.get("need_bytes_min") or 0)
        message = (
            f"needs {_gib(need)} GiB at {details['ctx_min']} tokens; "
            f"VRAM budget {_gib(details['vram_budget_bytes'])} GiB and "
            f"RAM budget {_gib(details['ram_budget_bytes'])} GiB"
        )
        if streamed:
            message = (
                f"needs {_gib(streamed.get('resident_bytes', 0))} GiB resident "
                f"plus {_gib(streamed.get('expert_bytes', 0))} GiB of experts at "
                f"{details['ctx_min']} tokens; VRAM budget "
                f"{_gib(details['vram_budget_bytes'])} GiB and RAM budget "
                f"{_gib(details['ram_budget_bytes'])} GiB"
            )
        result.update(
            code=code,
            message=message,
            suggestions=suggestions or ["smaller quantization"],
        )
        return result

    if verdict == "unlaunchable":
        result.update(
            code=str(model.get("reason_code") or "unlaunchable"),
            message=str(model.get("reason") or "model cannot be launched"),
            suggestions=suggestions,
        )
        return result

    if engine_ok is False:
        result.update(
            code="engine_unavailable",
            message="llama-swap is not reachable",
            suggestions=list(DEFAULT_SUGGESTIONS["engine_unavailable"]),
        )
        return result

    result.update(
        ok=True,
        code="ok",
        message=(
            (
                f"streams experts from RAM at {details['context']} tokens "
                f"(context range {details['ctx_min']}-{details['ctx_max']})"
            )
            if verdict == "streamed"
            else (
                f"fits {details['device']} at {details['context']} tokens "
                f"(context range {details['ctx_min']}-{details['ctx_max']})"
            )
        ),
        suggestions=suggestions,
    )
    return result
