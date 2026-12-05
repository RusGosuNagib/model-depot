"""Static single-page dashboard served by the control service.

The browser talks only to the control origin. Prometheus and Loki are queried
by the control process, so the operator never needs to open another port.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

STATIC_DIR = Path(__file__).resolve().with_name("static")

# /metrics stays the Prometheus scrape endpoint; the chart page is /graphs.
PAGE_PATHS = frozenset(
    {
        "/",
        "/models",
        "/activity",
        "/engine",
        "/graphs",
        "/explore",
        "/logs",
        "/playground",
        "/diagnostics",
    }
)

# Only these files are public. Everything else in the package stays private.
_STATIC_FILES = {
    "index.html": "text/html; charset=utf-8",
    "app.css": "text/css; charset=utf-8",
    "app.js": "application/javascript; charset=utf-8",
}

_cache: dict[str, bytes] = {}


def _read(name: str) -> bytes:
    if name not in _cache:
        _cache[name] = (STATIC_DIR / name).read_bytes()
    return _cache[name]


def render_page() -> str:
    """Return the dashboard shell; client-side routing picks the section."""
    return _read("index.html").decode("utf-8")


def static_asset(name: str) -> tuple[bytes, str] | None:
    """Return one whitelisted static asset and its content type."""
    if name not in _STATIC_FILES:
        return None
    try:
        return _read(name), _STATIC_FILES[name]
    except OSError:
        return None


def endpoint_list() -> list[dict[str, Any]]:
    """Same-origin JSON and health endpoints surfaced on the diagnostics page."""
    return [
        {"path": "/inventory", "label": "Inventory JSON, including fit verdicts and state"},
        {"path": "/state", "label": "Observed lifecycle state per model"},
        {"path": "/metrics", "label": "Prometheus metrics"},
        {"path": "/prom_targets", "label": "Prometheus HTTP service discovery for loaded models"},
        {"path": "/preflight/<model>", "label": "Preflight one model without loading it"},
        {"path": "/api/engine", "label": "llama-swap engine, profiles and running models"},
        {"path": "/api/state_timeline", "label": "Model state history from Prometheus"},
        {"path": "/api/explore/prom", "label": "Arbitrary PromQL range query"},
        {"path": "/api/explore/loki", "label": "Arbitrary LogQL range query"},
        {"path": "/healthz", "label": "Liveness"},
        {"path": "/readyz", "label": "Readiness with per-check detail"},
    ]
