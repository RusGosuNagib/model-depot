"""Fit a model into VRAM or RAM using facts, not guesses."""

from __future__ import annotations

from typing import Any

GIB = 1024 ** 3

# Bytes per KV element, including quantization scales.
KV_BYTES = {
    "f16": 2.0,
    "q8_0": 1.0625,
    "q8_1": 1.125,
    "q5_0": 0.6875,
    "q5_1": 0.75,
    "q4_0": 0.5625,
    "q4_1": 0.625,
}


def kv_bytes(meta: dict[str, Any], context: int, kv_type: str = "q8_0") -> int:
    """Estimate KV cache size for a context.

    Uses the exact layer/head geometry from GGUF metadata. Sliding-window
    models are approximated with full attention, which errs on the safe side.
    """
    layers = int(meta.get("layers") or 0)
    heads = int(meta.get("heads") or 0)
    head_dim = int(
        meta.get("head_dim")
        or (int(meta.get("embedding_length") or 0) // heads if heads else 0)
    )
    kv_heads = meta.get("kv_heads") or heads
    bpe = KV_BYTES.get(str(kv_type).lower(), KV_BYTES["q8_0"])

    if not layers or not head_dim or not kv_heads or not context:
        return 0

    if isinstance(kv_heads, list):
        values = [int(v) for v in kv_heads[:layers] if v]
        if len(values) < layers and values:
            values.extend([values[-1]] * (layers - len(values)))
        per_layer = sum(2 * v * head_dim * bpe * context for v in values)
        return int(per_layer)

    return int(2 * layers * int(kv_heads) * head_dim * bpe * context)


def _context_candidates(max_context: int, min_context: int) -> list[int]:
    if max_context <= 0:
        return [min_context]
    if max_context <= min_context:
        return [max_context]
    candidates = []
    for value in (max_context, 24576, 16384, 12288, 8192, 6144, 4096):
        if value <= max_context and value >= min_context and value not in candidates:
            candidates.append(value)
    if min_context not in candidates:
        candidates.append(min_context)
    return candidates


def _need(
    meta: dict[str, Any],
    size_bytes: int,
    context: int,
    kv_type: str,
    overhead: int,
) -> int:
    return int(size_bytes) + kv_bytes(meta, context, kv_type) + int(overhead)


def max_fitting_context(
    meta: dict[str, Any],
    size_bytes: int,
    budget_bytes: int,
    overhead_bytes: int,
    kv_type: str,
    max_context: int,
) -> int:
    """Largest context whose weights and KV cache fit the budget.

    The KV cache grows linearly with the context, so the answer is a
    division rather than a search. Returns 0 when even the weights do not
    fit; callers compare it with the minimum context.
    """
    available = int(budget_bytes) - int(size_bytes) - int(overhead_bytes)
    if available <= 0:
        return 0
    per_token = kv_bytes(meta, 1, kv_type)
    if per_token <= 0:
        return max_context
    return max(0, min(max_context, available // per_token))


def _strategy(
    device: str,
    budget_bytes: int,
    meta: dict[str, Any],
    size_bytes: int,
    overhead_bytes: int,
    kv_type: str,
    min_context: int,
    max_context: int,
    unavailable_code: str,
    short_code: str,
) -> dict[str, Any]:
    """Evaluate one placement option over its own budget."""
    need_min = _need(meta, size_bytes, min_context, kv_type, overhead_bytes)
    if budget_bytes <= 0:
        return {
            "device": device,
            "auto": device in {"gpu", "cpu"},
            "budget_bytes": 0,
            "fits": False,
            "ctx_min": min_context,
            "ctx_max": 0,
            "need_bytes_min": need_min,
            "need_bytes_max": 0,
            "reason_code": unavailable_code,
        }

    ctx_max = max_fitting_context(
        meta, size_bytes, budget_bytes, overhead_bytes, kv_type, max_context
    )
    # Guard against rounding in the per-token division: report a context only
    # when the full estimate for it fits.
    while ctx_max >= min_context and _need(
        meta, size_bytes, ctx_max, kv_type, overhead_bytes
    ) > int(budget_bytes):
        ctx_max -= 1
    fits = ctx_max >= min_context
    if not fits:
        ctx_max = 0
    return {
        "device": device,
        "auto": device in {"gpu", "cpu"},
        "budget_bytes": int(budget_bytes),
        "fits": fits,
        "ctx_min": min_context,
        "ctx_max": ctx_max,
        "need_bytes_min": need_min,
        "need_bytes_max": _need(meta, size_bytes, ctx_max, kv_type, overhead_bytes)
        if ctx_max
        else 0,
        "reason_code": "fits" if fits else short_code,
    }


def _pick_context(candidates: list[int], ctx_max: int, min_context: int) -> int:
    """Prefer a round candidate that still leaves headroom."""
    for context in candidates:
        if context <= ctx_max:
            return context
    return min_context


def _dedupe(values: list[str]) -> list[str]:
    seen: set[str] = set()
    result = []
    for value in values:
        if value and value not in seen:
            seen.add(value)
            result.append(value)
    return result


def refusal_suggestions(
    meta: dict[str, Any],
    size_bytes: int,
    overhead_bytes: int,
    min_context: int,
    max_context: int,
    gpu_budget: int,
    ram_budget: int,
    kv_type: str,
    requested: str,
) -> list[str]:
    """Derive actionable options from the same fit calculation."""
    suggestions: list[str] = []

    cpu = _strategy(
        "cpu",
        ram_budget,
        meta,
        size_bytes,
        overhead_bytes,
        kv_type,
        min_context,
        max_context,
        "no_ram_budget",
        "insufficient_ram",
    )
    if requested in {"gpu", "hybrid"} and cpu["fits"]:
        suggestions.append("device: cpu")

    if kv_type.lower() != "q4_0":
        alt_gpu = _strategy(
            "gpu",
            gpu_budget,
            meta,
            size_bytes,
            overhead_bytes,
            "q4_0",
            min_context,
            max_context,
            "no_accelerator",
            "insufficient_vram",
        )
        alt_cpu = _strategy(
            "cpu",
            ram_budget,
            meta,
            size_bytes,
            overhead_bytes,
            "q4_0",
            min_context,
            max_context,
            "no_ram_budget",
            "insufficient_ram",
        )
        if alt_gpu["fits"]:
            suggestions.append("kv_cache: q4_0")
        elif alt_cpu["fits"]:
            suggestions.extend(["kv_cache: q4_0", "device: cpu"])

    if not suggestions:
        suggestions.append("smaller quantization")
    return _dedupe(suggestions)


def fit_model(
    meta: dict[str, Any],
    size_bytes: int,
    resources: dict[str, Any],
    defaults: dict[str, Any],
    override: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Choose device and context for one model.

    Returns a dict with: device, context, kv_bytes, vram_need_bytes,
    ram_need_bytes, verdict, reason, reason_code, ctx_min, ctx_max,
    need_bytes_min, need_bytes_max, budget_bytes, suggestions and the
    evaluated ``strategies``.
    """
    override = override or {}
    memory_model = str(resources.get("memory_model") or "discrete")
    accelerator = resources.get("accelerator") or {}
    vram_total = int(accelerator.get("memory_total_bytes") or 0)
    ram_total = int(
        resources.get("system_memory_budget_bytes")
        or resources.get("system_memory_total_bytes")
        or 0
    )

    vram_budget = max(0, vram_total - int(defaults.get("vram_reserve_bytes", 0)))
    ram_budget = max(0, ram_total - int(defaults.get("ram_reserve_bytes", 0)))
    overhead = int(defaults.get("gpu_overhead_bytes", 0))

    # Apple Silicon and other unified-memory systems share one pool.
    if memory_model == "unified":
        vram_budget = min(vram_budget, ram_budget) if vram_budget else ram_budget

    kv_type = str(override.get("kv_cache") or defaults.get("kv_cache") or "q8_0")
    max_context = int(override.get("context") or defaults.get("max_context") or 32768)
    train_context = int(meta.get("context_length") or max_context)
    max_context = min(max_context, train_context) if train_context else max_context
    min_context = min(int(defaults.get("min_context") or 4096), max_context)

    requested = str(override.get("device") or "auto").lower()
    if requested not in {"auto", "gpu", "cpu", "hybrid"}:
        requested = "auto"

    candidates = _context_candidates(max_context, min_context)

    gpu_budget = vram_budget
    cpu_budget = ram_budget
    hybrid_budget = vram_budget + ram_budget if vram_budget and ram_budget else 0

    strategies = [
        _strategy(
            "gpu",
            gpu_budget,
            meta,
            size_bytes,
            overhead,
            kv_type,
            min_context,
            max_context,
            "no_accelerator",
            "insufficient_vram",
        ),
        _strategy(
            "hybrid",
            hybrid_budget,
            meta,
            size_bytes,
            overhead,
            kv_type,
            min_context,
            max_context,
            "no_accelerator",
            "insufficient_total_memory",
        ),
        _strategy(
            "cpu",
            cpu_budget,
            meta,
            size_bytes,
            overhead,
            kv_type,
            min_context,
            max_context,
            "no_ram_budget",
            "insufficient_ram",
        ),
    ]
    by_device = {item["device"]: item for item in strategies}

    def result(
        context: int,
        device: str,
        verdict: str,
        reason: str,
        reason_code: str,
        strategy: dict[str, Any],
    ) -> dict[str, Any]:
        kv = kv_bytes(meta, context, kv_type)
        need = int(size_bytes) + kv + overhead
        return {
            "device": device,
            "context": context,
            "kv_bytes": kv,
            "vram_need_bytes": need,
            "ram_need_bytes": need,
            "verdict": verdict,
            "reason": reason,
            "reason_code": reason_code,
            "ctx_min": min_context,
            "ctx_max": strategy["ctx_max"],
            "need_bytes_min": strategy["need_bytes_min"],
            "need_bytes_max": strategy["need_bytes_max"],
            "budget_bytes": strategy["budget_bytes"],
            "suggestions": [],
            "strategies": strategies,
        }

    # Prefer GPU even if it means a smaller context: GPU inference is much
    # faster than CPU, so do not fall back to CPU at a larger context until
    # every GPU context has been tried.
    gpu = by_device["gpu"]
    if requested in {"auto", "gpu"} and gpu["fits"]:
        context = _pick_context(candidates, gpu["ctx_max"], min_context)
        return result(
            context,
            "gpu",
            "fits",
            f"fits VRAM up to {gpu['ctx_max']} tokens",
            "fits_vram",
            gpu,
        )

    cpu = by_device["cpu"]
    if requested in {"auto", "cpu"} and cpu["fits"]:
        context = _pick_context(candidates, cpu["ctx_max"], min_context)
        if requested == "cpu":
            return result(
                context,
                "cpu",
                "forced",
                f"forced CPU up to {cpu['ctx_max']} tokens",
                "forced_cpu",
                cpu,
            )
        return result(
            context,
            "cpu",
            "slow",
            (
                f"no GPU; fits RAM up to {cpu['ctx_max']} tokens"
                if gpu["budget_bytes"] == 0
                else f"does not fit VRAM, fits RAM up to {cpu['ctx_max']} tokens"
            ),
            "fits_ram_only",
            cpu,
        )

    # Hybrid is opt-in: without per-layer sizes the estimate can only promise
    # that the total memory is large enough, not that the split is safe.
    hybrid = by_device["hybrid"]
    if requested == "hybrid" and hybrid["fits"]:
        context = _pick_context(candidates, hybrid["ctx_max"], min_context)
        return result(
            context,
            "hybrid",
            "hybrid",
            "forced hybrid; verify flags against free memory",
            "forced_hybrid",
            hybrid,
        )

    fallback_context = min_context
    kv = kv_bytes(meta, fallback_context, kv_type)
    return {
        "device": "too_big",
        "context": fallback_context,
        "kv_bytes": kv,
        "vram_need_bytes": int(size_bytes) + kv + overhead,
        "ram_need_bytes": int(size_bytes) + kv + overhead,
        "verdict": "too_big",
        "reason": "does not fit VRAM or RAM at the minimum context",
        "reason_code": "insufficient_memory",
        "ctx_min": min_context,
        "ctx_max": 0,
        "need_bytes_min": _need(meta, size_bytes, fallback_context, kv_type, overhead),
        "need_bytes_max": 0,
        "budget_bytes": 0,
        "suggestions": refusal_suggestions(
            meta,
            size_bytes,
            overhead,
            min_context,
            max_context,
            gpu_budget,
            ram_budget,
            kv_type,
            requested,
        ),
        "strategies": strategies,
    }
