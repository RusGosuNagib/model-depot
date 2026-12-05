"""Small HTTP clients for llama-swap, Prometheus and Loki.

The dashboard talks only to the control origin. These clients let the control
process reach the internal services, add the API key and turn transport errors
into stable codes the UI can show.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any


class GatewayError(Exception):
    """A dependency failed in a way the dashboard can explain."""

    def __init__(self, code: str, message: str = "", status: int = 502):
        super().__init__(message or code)
        self.code = code
        self.message = message or code
        self.status = status


def _quote_model(model: str) -> str:
    # llama-swap routes /upstream/{model...} and /api/models/unload/{model...}
    # with slashes as path separators, so keep them readable like its own UI.
    return urllib.parse.quote(model, safe="/")


class EngineClient:
    def __init__(self, url: str, api_key: str | None = None, timeout: float = 5.0):
        self.url = (url or "").rstrip("/")
        self.api_key = api_key
        self.timeout = timeout

    def _headers(self, accept: str = "application/json") -> dict[str, str]:
        headers = {"Accept": accept}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    def _request(
        self,
        method: str,
        path: str,
        payload: Any = None,
        timeout: float | None = None,
        stream: bool = False,
    ):
        if not self.url:
            raise GatewayError("engine_unavailable", "engine URL is not configured")
        data = None
        headers = self._headers()
        if payload is not None:
            data = json.dumps(payload).encode()
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(
            self.url + path, data=data, headers=headers, method=method
        )
        try:
            response = urllib.request.urlopen(
                request, timeout=timeout if timeout is not None else self.timeout
            )
        except urllib.error.HTTPError as exc:
            body = exc.read(4096).decode("utf-8", "replace").strip()
            raise GatewayError(
                "engine_http_error",
                f"engine returned HTTP {exc.code}" + (f": {body[:300]}" if body else ""),
            ) from exc
        except Exception as exc:  # noqa: BLE001 - any transport failure is unavailable
            reason = getattr(exc, "reason", exc)
            raise GatewayError("engine_unavailable", str(reason)) from exc
        if stream:
            return response
        with response:
            return response.read()

    def json(self, method: str, path: str, payload: Any = None, timeout: float | None = None):
        body = self._request(method, path, payload, timeout)
        try:
            return json.loads(body or b"{}")
        except ValueError as exc:
            raise GatewayError("engine_bad_response", "engine returned invalid JSON") from exc

    def running(self) -> list[dict[str, Any]]:
        data = self.json("GET", "/running", timeout=3)
        return list(data.get("running") or [])

    def profiles(self) -> dict[str, Any]:
        return self.json("GET", "/api/profiles")

    def version(self) -> dict[str, Any]:
        return self.json("GET", "/api/version")

    def hardware(self) -> dict[str, Any]:
        return self.json("GET", "/api/hardware")

    def load(self, model: str, timeout: float = 180) -> dict[str, Any]:
        # llama-swap starts a model when its upstream path is requested. The
        # upstream root may answer 404 even after a successful start, so a
        # non-2xx response is reported but does not fail the action.
        path = f"/upstream/{_quote_model(model)}/?_={int(time.time())}"
        try:
            self._request("GET", path, timeout=timeout)
        except GatewayError as exc:
            if exc.code == "engine_http_error":
                return {"ok": True, "model": model, "note": exc.message}
            raise
        return {"ok": True, "model": model}

    def unload(self, model: str) -> dict[str, Any]:
        self._request("POST", f"/api/models/unload/{_quote_model(model)}")
        return {"ok": True, "model": model}

    def unload_all(self) -> dict[str, Any]:
        self._request("POST", "/api/models/unload")
        return {"ok": True}

    def pause(self) -> dict[str, Any]:
        return self.json("POST", "/api/models/pause")

    def resume(self) -> dict[str, Any]:
        return self.json("POST", "/api/models/resume")

    def set_profile(self, name: str | None) -> dict[str, Any]:
        return self.json("PUT", "/api/profiles/active", {"name": name})

    def logs(self, limit: int = 200) -> list[str]:
        body = self._request("GET", "/logs", timeout=4)
        lines = body.decode("utf-8", "replace").splitlines()
        return lines[-max(1, min(int(limit), 2000)):]

    def chat_stream(self, payload: dict[str, Any]):
        """Return the open SSE response for /v1/chat/completions."""
        request = urllib.request.Request(
            self.url + "/v1/chat/completions",
            data=json.dumps(payload).encode(),
            headers={
                **self._headers("text/event-stream"),
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            return urllib.request.urlopen(request, timeout=600)
        except urllib.error.HTTPError as exc:
            body = exc.read(4096).decode("utf-8", "replace").strip()
            raise GatewayError(
                "engine_http_error",
                f"engine returned HTTP {exc.code}" + (f": {body[:300]}" if body else ""),
            ) from exc
        except Exception as exc:  # noqa: BLE001
            reason = getattr(exc, "reason", exc)
            raise GatewayError("engine_unavailable", str(reason)) from exc


class PrometheusClient:
    def __init__(self, url: str, timeout: float = 5.0):
        self.url = (url or "").rstrip("/")
        self.timeout = timeout

    def _get(self, path: str, params: dict[str, Any]) -> dict[str, Any]:
        if not self.url:
            raise GatewayError("prometheus_unavailable", "Prometheus URL is not configured")
        request = urllib.request.Request(
            f"{self.url}{path}?{urllib.parse.urlencode(params)}",
            headers={"Accept": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                payload = json.load(response)
        except urllib.error.HTTPError as exc:
            body = exc.read(4096).decode("utf-8", "replace").strip()
            try:
                detail = json.loads(body).get("error") or body
            except ValueError:
                detail = body
            raise GatewayError(
                "prometheus_query_error",
                str(detail or f"HTTP {exc.code}"),
                status=400,
            ) from exc
        except Exception as exc:  # noqa: BLE001
            reason = getattr(exc, "reason", exc)
            raise GatewayError("prometheus_unavailable", str(reason)) from exc
        if payload.get("status") != "success":
            raise GatewayError(
                "prometheus_query_error",
                str(payload.get("error") or "Prometheus query failed"),
                status=400,
            )
        return payload.get("data") or {}

    def query_range(
        self, expression: str, start: int, end: int, step: int
    ) -> dict[str, Any]:
        return self._get(
            "/api/v1/query_range",
            {"query": expression, "start": start, "end": end, "step": step},
        )

    def label_values(self, label: str = "__name__") -> list[str]:
        data = self._get(f"/api/v1/label/{urllib.parse.quote(label)}/values", {})
        values = data.get("data")
        return [str(value) for value in values] if isinstance(values, list) else []


class LokiClient:
    def __init__(self, url: str, timeout: float = 5.0):
        self.url = (url or "").rstrip("/")
        self.timeout = timeout

    def query_range(
        self,
        query: str,
        start_ns: int,
        end_ns: int,
        limit: int = 200,
        direction: str = "backward",
    ) -> list[dict[str, Any]]:
        if not self.url:
            raise GatewayError("loki_unavailable", "Loki URL is not configured")
        params = urllib.parse.urlencode(
            {
                "query": query,
                "limit": max(1, min(int(limit), 1000)),
                "start": start_ns,
                "end": end_ns,
                "direction": direction,
            }
        )
        request = urllib.request.Request(
            f"{self.url}/loki/api/v1/query_range?{params}",
            headers={"Accept": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                payload = json.load(response)
        except urllib.error.HTTPError as exc:
            body = exc.read(4096).decode("utf-8", "replace").strip()
            raise GatewayError(
                "loki_query_error",
                f"Loki returned HTTP {exc.code}" + (f": {body[:300]}" if body else ""),
                status=400,
            ) from exc
        except Exception as exc:  # noqa: BLE001
            reason = getattr(exc, "reason", exc)
            raise GatewayError("loki_unavailable", str(reason)) from exc
        if payload.get("status") not in (None, "success"):
            raise GatewayError(
                "loki_query_error",
                str(payload.get("error") or "Loki query failed"),
                status=400,
            )
        return list((payload.get("data") or {}).get("result") or [])
