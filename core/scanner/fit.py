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


def fit_model(
    meta: dict[str, Any],
    size_bytes: int,
    resources: dict[str, Any],
    defaults: dict[str, Any],
    override: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Choose device and context for one model.

    Returns a dict with: device, context, kv_bytes, vram_need_bytes,
    ram_need_bytes, verdict, reason.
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

    def result(context: int, device: str, verdict: str, reason: str) -> dict[str, Any]:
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
        }

    # Prefer GPU even if it means a smaller context: GPU inference is much
    # faster than CPU, so do not fall back to CPU at a larger context until
    # every GPU context has been tried.
    if requested in {"auto", "gpu"} and vram_budget:
        for context in candidates:
            kv = kv_bytes(meta, context, kv_type)
            if int(size_bytes) + kv + overhead <= vram_budget:
                return result(context, "gpu", "fits", f"fits VRAM at {context} tokens")

    if requested in {"auto", "cpu"} and ram_budget:
        for context in candidates:
            kv = kv_bytes(meta, context, kv_type)
            if int(size_bytes) + kv + overhead <= ram_budget:
                return result(
                    context,
                    "cpu",
                    "slow" if requested == "auto" else "forced",
                    f"does not fit VRAM, fits RAM at {context} tokens",
                )

    if requested == "hybrid":
        for context in candidates:
            kv = kv_bytes(meta, context, kv_type)
            if int(size_bytes) + kv + overhead <= vram_budget + ram_budget:
                return result(
                    context,
                    "hybrid",
                    "hybrid",
                    "forced hybrid; verify flags against free memory",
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
    }
