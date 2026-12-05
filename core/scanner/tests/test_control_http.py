from __future__ import annotations

import io
import json
import sqlite3
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import health  # noqa: E402
import scan  # noqa: E402


class StubProbe:
    def __init__(self, ok: bool = True) -> None:
        self.ok = ok
        self.calls = 0

    def __call__(self) -> dict:
        self.calls += 1
        if self.ok:
            return {"ok": True}
        return {"ok": False, "error": "connection refused"}


class StubEngine:
    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.paused = False

    def running(self):
        return [
            {
                "model": "ready-model",
                "state": "ready",
                "cmd": "llama-server -m model.gguf",
                "proxy": "http://127.0.0.1:9000",
                "ttl": 3600,
            }
        ]

    def profiles(self):
        return {"active": "fast", "profiles": [{"id": "fast", "description": "", "pins": {}}]}

    def version(self):
        return {"version": "test"}

    def hardware(self):
        return {"gpu": "test"}

    def load(self, model):
        self.calls.append(("load", model))
        return {"ok": True, "model": model}

    def unload(self, model):
        self.calls.append(("unload", model))
        return {"ok": True, "model": model}

    def unload_all(self):
        self.calls.append(("unload_all",))
        return {"ok": True}

    def pause(self):
        self.calls.append(("pause",))
        self.paused = True
        return {"paused": True}

    def resume(self):
        self.calls.append(("resume",))
        self.paused = False
        return {"paused": False}

    def set_profile(self, name):
        self.calls.append(("profile", name))
        return {"active": name}

    def logs(self, limit):
        return ["engine line 1", "engine line 2"][-limit:]

    def chat_stream(self, payload):
        self.calls.append(("chat", payload))
        return io.BytesIO(
            b'data: {"choices":[{"delta":{"content":"hello"}}]}\n\n'
            b"data: [DONE]\n\n"
        )


class StubProm:
    def query_range(self, expression, start, end, step):
        return {
            "resultType": "matrix",
            "result": [
                {
                    "metric": {"model": "ready-model", "state": "hot"},
                    "values": [[start, "1"], [start + 60, "1"]],
                },
                {
                    "metric": {"model": "ready-model", "state": "warm"},
                    "values": [[start + 120, "1"], [start + 180, "1"]],
                },
            ],
        }


class StubLoki:
    def query_range(self, query, start_ns, end_ns, limit, direction="backward"):
        return [
            {
                "stream": {"service": "control", "container": "control-1"},
                "values": [[str(start_ns), "line one"], [str(end_ns), "line two"]],
            }
        ]


class ControlHttpTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        (self.root / "llama-swap.yaml").write_text("models: {}\n", encoding="utf-8")
        inventory = {
            "generated_at": "2026-12-03T12:00:00+00:00",
            "models": [
                {"id": "ready-model", "verdict": "fits"},
                {"id": "big-model", "verdict": "too_big"},
            ],
        }
        (self.root / "inventory.json").write_text(json.dumps(inventory), encoding="utf-8")
        self.state = scan.AppState(
            self.root, str(self.root / "metrics.db"), "http://engine:8080", "secret"
        )
        self.probe = StubProbe()

    def start_server(self) -> ThreadingHTTPServer:
        self.state.readiness = health.Readiness(
            self.root, "http://engine:8080", "secret", engine_probe=self.probe
        )
        server = ThreadingHTTPServer(("127.0.0.1", 0), scan.make_handler(self.state))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server

    def get(self, server: ThreadingHTTPServer, path: str, request_id: str | None = None):
        headers = {"X-Request-ID": request_id} if request_id else {}
        request = urllib.request.Request(
            f"http://127.0.0.1:{server.server_port}{path}", headers=headers
        )
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status, response.headers, response.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.headers, exc.read()

    def request(
        self,
        server: ThreadingHTTPServer,
        path: str,
        method: str = "GET",
        data: dict | None = None,
        origin: str | None = None,
    ):
        body = json.dumps(data).encode() if data is not None else None
        headers = {"Content-Type": "application/json"} if data is not None else {}
        if origin:
            headers["Origin"] = origin
        request = urllib.request.Request(
            f"http://127.0.0.1:{server.server_port}{path}",
            data=body,
            headers=headers,
            method=method,
        )
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status, response.headers, response.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.headers, exc.read()

    def test_liveness_aliases(self) -> None:
        server = self.start_server()

        for path in ("/healthz", "/v2/health/live"):
            status, _, body = self.get(server, path)
            self.assertEqual(status, 200, path)
            self.assertTrue(json.loads(body)["ok"])

    def test_readyz_ok_and_request_id_echoed(self) -> None:
        server = self.start_server()

        status, headers, body = self.get(server, "/readyz", request_id="probe-1")
        payload = json.loads(body)

        self.assertEqual(status, 200)
        self.assertEqual(headers["X-Request-ID"], "probe-1")
        self.assertEqual(payload["code"], "ok")
        self.assertFalse(payload["cached"])
        self.assertEqual(payload["checks"]["inventory"]["models"], 2)
        for name in ("config", "inventory", "auth", "engine"):
            self.assertIn(name, payload["checks"])

    def test_readyz_generates_request_id(self) -> None:
        server = self.start_server()

        _, headers, _ = self.get(server, "/healthz")

        self.assertEqual(len(headers["X-Request-ID"]), 32)

    def test_readyz_503_when_engine_is_down(self) -> None:
        self.probe.ok = False
        server = self.start_server()

        status, _, body = self.get(server, "/readyz")
        payload = json.loads(body)

        self.assertEqual(status, 503)
        self.assertEqual(payload["code"], "engine_unavailable")
        self.assertFalse(payload["checks"]["engine"]["ok"])

    def test_kserve_ready_alias_matches_readyz(self) -> None:
        server = self.start_server()

        status, _, body = self.get(server, "/v2/health/ready")

        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["code"], "ok")

    def test_per_model_ready(self) -> None:
        server = self.start_server()

        status, _, body = self.get(server, "/v2/models/ready-model/ready")
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(body)["ready"])

        status, _, body = self.get(server, "/v2/models/big-model/ready")
        self.assertEqual(status, 503)
        self.assertEqual(json.loads(body)["code"], "model_not_runnable")

        status, _, body = self.get(server, "/v2/models/ghost/ready")
        self.assertEqual(status, 404)
        self.assertEqual(json.loads(body)["code"], "model_missing")

    def test_per_model_ready_shares_the_cached_engine_probe(self) -> None:
        server = self.start_server()

        self.get(server, "/v2/models/ready-model/ready")
        self.get(server, "/v2/models/ready-model/ready")
        self.get(server, "/v2/models/ghost/ready")

        self.assertEqual(self.probe.calls, 1)

    def test_per_model_ready_503_when_engine_is_down(self) -> None:
        self.probe.ok = False
        server = self.start_server()

        status, _, body = self.get(server, "/v2/models/ready-model/ready")

        self.assertEqual(status, 503)
        self.assertEqual(json.loads(body)["code"], "engine_unavailable")
        self.assertEqual(self.probe.calls, 1)

    def test_per_model_ready_503_when_api_key_is_empty(self) -> None:
        state = scan.AppState(
            self.root, str(self.root / "metrics.db"), "http://engine:8080", ""
        )
        probe = StubProbe()
        state.readiness = health.Readiness(self.root, "http://engine:8080", "", engine_probe=probe)
        server = ThreadingHTTPServer(("127.0.0.1", 0), scan.make_handler(state))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        status, _, body = self.get(server, "/v2/models/ready-model/ready")

        self.assertEqual(status, 503)
        self.assertEqual(json.loads(body)["code"], "auth_missing")
        self.assertEqual(probe.calls, 0)

    def test_state_endpoint_reports_lifecycle(self) -> None:
        self.state.running_snapshot = lambda: (True, {"ready-model": "ready"})
        server = self.start_server()

        status, _, body = self.get(server, "/state")
        payload = json.loads(body)

        self.assertEqual(status, 200)
        self.assertTrue(payload["engine_reachable"])
        self.assertEqual(payload["hot_window_seconds"], 300)
        states = {model["id"]: model for model in payload["models"]}
        self.assertEqual(states["ready-model"]["state"], "hot")
        self.assertEqual(states["big-model"]["state"], "unavailable")
        self.assertEqual(states["big-model"]["last_error"], "too_big")

    def test_inventory_and_metrics_include_state(self) -> None:
        self.state.running_snapshot = lambda: (True, {"ready-model": "ready"})
        server = self.start_server()

        status, _, body = self.get(server, "/inventory")
        payload = json.loads(body)
        states = {model["id"]: model["state"] for model in payload["models"]}
        self.assertEqual(status, 200)
        self.assertEqual(states["ready-model"], "hot")
        self.assertEqual(states["big-model"], "unavailable")

        metrics = self.state.metrics()
        self.assertIn('llm_model_state{model="ready-model",state="hot"} 1', metrics)
        self.assertIn(
            'llm_model_state{model="big-model",state="unavailable"} 1', metrics
        )
        self.assertIn(
            'llm_model_last_activity_timestamp_seconds{model="ready-model"} 0',
            metrics,
        )

    def test_dashboard_is_one_origin_with_sections(self) -> None:
        self.state.running_snapshot = lambda: (True, {})
        server = self.start_server()

        for path in ("/", "/models", "/activity", "/graphs", "/logs", "/diagnostics"):
            status, _, body = self.get(server, path)
            text = body.decode()
            self.assertEqual(status, 200, path)
            self.assertIn('href="/models"', text)
            self.assertIn('href="/activity"', text)
            self.assertIn('href="/graphs"', text)
            self.assertIn('href="/logs"', text)
            self.assertIn('href="/diagnostics"', text)
            self.assertIn("/static/app.js", text)
            self.assertNotIn(":8080/ui", text)
            self.assertNotIn(":3000", text)

    def test_metrics_path_stays_a_prometheus_endpoint(self) -> None:
        self.state.running_snapshot = lambda: (True, {})
        server = self.start_server()

        status, headers, body = self.get(server, "/metrics")
        text = body.decode()

        self.assertEqual(status, 200)
        self.assertIn("text/plain", headers["Content-Type"])
        self.assertIn("llm_models_total", text)
        self.assertNotIn("<html", text)

    def test_static_assets_are_served_and_limited_to_the_whitelist(self) -> None:
        server = self.start_server()

        status, headers, body = self.get(server, "/static/app.js")
        self.assertEqual(status, 200)
        self.assertIn("application/javascript", headers["Content-Type"])
        self.assertIn(b"renderOverview", body)

        status, _, _ = self.get(server, "/static/nope")
        self.assertEqual(status, 404)

    def test_overview_api_reports_counts_and_engine(self) -> None:
        self.state.running_snapshot = lambda: (True, {"ready-model": "ready"})
        server = self.start_server()

        status, _, body = self.get(server, "/api/overview")
        payload = json.loads(body)

        self.assertEqual(status, 200)
        self.assertTrue(payload["engine_reachable"])
        self.assertEqual(payload["counts"]["total"], 2)
        self.assertEqual(payload["counts"]["runnable"], 1)
        self.assertEqual(payload["counts"]["loaded"], 1)
        models = {model["id"]: model for model in payload["models"]}
        self.assertEqual(models["ready-model"]["state"], "hot")
        self.assertEqual(models["big-model"]["state"], "unavailable")

    def test_models_api_keeps_state_and_engine(self) -> None:
        self.state.running_snapshot = lambda: (True, {"ready-model": "ready"})
        server = self.start_server()

        status, _, body = self.get(server, "/api/models")
        payload = json.loads(body)

        self.assertEqual(status, 200)
        self.assertTrue(payload["engine_reachable"])
        models = {model["id"]: model for model in payload["models"]}
        self.assertEqual(models["ready-model"]["state"], "hot")

    def test_activity_api_aggregates_and_recent_rows(self) -> None:
        con = sqlite3.connect(str(self.root / "metrics.db"))
        try:
            con.execute(
                """
                CREATE TABLE activity (
                    id INTEGER PRIMARY KEY,
                    model_id TEXT, task TEXT, ts_created REAL,
                    resp_status_code INTEGER, input_tokens INTEGER,
                    output_tokens INTEGER, cache_tokens INTEGER,
                    reasoning_tokens INTEGER, duration_ms REAL,
                    tokens_per_second REAL, error_msg TEXT
                )
                """
            )
            con.execute(
                "INSERT INTO activity VALUES (1, 'ready-model', 'chat', 1000, 200, 10, 20, 0, 0, 100, 20, '')"
            )
            con.execute(
                "INSERT INTO activity VALUES (2, 'ready-model', 'chat', 1001, 500, 5, 15, 0, 0, 300, 30, 'boom')"
            )
            con.commit()
        finally:
            con.close()
        server = self.start_server()

        status, _, body = self.get(server, "/api/activity?limit=10")
        payload = json.loads(body)

        self.assertEqual(status, 200)
        self.assertEqual(payload["totals"]["requests"], 2)
        self.assertEqual(payload["totals"]["input_tokens"], 15)
        self.assertEqual(payload["totals"]["output_tokens"], 35)
        self.assertEqual(len(payload["aggregates"]), 2)
        self.assertEqual(len(payload["recent"]), 2)
        self.assertEqual(payload["recent"][0]["id"], 2)
        self.assertEqual(payload["recent"][0]["error"], "boom")

    def test_charts_api_degrades_without_prometheus(self) -> None:
        def unavailable(*_args):
            raise RuntimeError("prometheus is down")

        self.state._prom_query_range = unavailable
        server = self.start_server()

        status, _, body = self.get(server, "/api/charts?range=1h")
        payload = json.loads(body)

        self.assertEqual(status, 200)
        self.assertFalse(payload["enabled"])
        self.assertEqual(payload["error"], "prometheus_unavailable")
        self.assertEqual(payload["range"], "1h")

    def test_charts_payload_builds_series(self) -> None:
        self.state.running_snapshot = lambda: (True, {})

        def query(expression, start, _end, _step):
            if "llm_decode" in expression:
                return [
                    {
                        "metric": {"model": "ready-model"},
                        "values": [[start, "NaN"], [start + 60, "12.5"]],
                    }
                ]
            return []

        self.state._prom_query_range = query
        payload = self.state.charts_payload("15m")

        self.assertTrue(payload["enabled"])
        self.assertEqual(payload["range"], "15m")
        self.assertEqual(payload["step"], 15)
        decode = next(panel for panel in payload["panels"] if panel["id"] == "decode")
        self.assertIn("hint", decode)
        self.assertEqual(decode["series"][0]["label"], "ready-model")
        points = decode["series"][0]["points"]
        self.assertEqual(len(points), 1)
        self.assertEqual(points[0][1], 12.5)
        json.dumps(payload, allow_nan=False)

    def test_charts_api_never_emits_nan(self) -> None:
        self.state._prom_query_range = lambda *_args: [
            {"metric": {"model": "ready-model"}, "values": [[1, "NaN"]]}
        ]
        server = self.start_server()

        status, _, body = self.get(server, "/api/charts?range=1h")
        payload = json.loads(body)

        self.assertEqual(status, 200)
        self.assertTrue(payload["enabled"])
        self.assertNotIn(b"NaN", body)

    def test_logs_api_degrades_without_loki(self) -> None:
        self.state.loki_url = ""
        server = self.start_server()

        status, _, body = self.get(server, "/api/logs?service=control&limit=50")
        payload = json.loads(body)

        self.assertEqual(status, 200)
        self.assertFalse(payload["enabled"])
        self.assertEqual(payload["error"], "loki_unavailable")
        self.assertEqual(payload["service"], "control")

    def test_diagnostics_api_is_same_origin(self) -> None:
        self.state.running_snapshot = lambda: (True, {})
        server = self.start_server()

        status, _, body = self.get(server, "/api/diagnostics")
        payload = json.loads(body)

        self.assertEqual(status, 200)
        self.assertIn("readiness", payload)
        self.assertIn("resources", payload)
        self.assertIn("capture", payload)
        paths = {item["path"] for item in payload["endpoints"]}
        self.assertIn("/inventory", paths)
        self.assertIn("/readyz", paths)
        self.assertFalse(any("http://" in path for path in paths))

    def test_engine_explore_and_playground_pages(self) -> None:
        self.state.engine = StubEngine()
        server = self.start_server()

        for path in ("/engine", "/explore", "/playground"):
            status, _, body = self.get(server, path)
            self.assertEqual(status, 200, path)
            self.assertIn("/static/app.js", body.decode())

    def test_engine_api_and_logs(self) -> None:
        self.state.engine = StubEngine()
        server = self.start_server()

        status, _, body = self.get(server, "/api/engine")
        payload = json.loads(body)
        self.assertEqual(status, 200)
        self.assertTrue(payload["enabled"])
        self.assertEqual(payload["running"][0]["model"], "ready-model")
        self.assertEqual(payload["profiles"]["active"], "fast")
        self.assertEqual(payload["version"]["version"], "test")

        status, _, body = self.get(server, "/api/engine/logs?limit=1")
        payload = json.loads(body)
        self.assertEqual(status, 200)
        self.assertEqual(payload["lines"], ["engine line 2"])

    def test_engine_actions(self) -> None:
        engine = StubEngine()
        self.state.engine = engine
        server = self.start_server()

        status, _, _ = self.request(
            server, "/api/engine/load", "POST", {"model": "ready-model"}
        )
        self.assertEqual(status, 200)
        self.assertIn(("load", "ready-model"), engine.calls)

        status, _, _ = self.request(
            server, "/api/engine/unload", "POST", {"model": "ready-model"}
        )
        self.assertEqual(status, 200)
        self.assertIn(("unload", "ready-model"), engine.calls)

        status, _, _ = self.request(server, "/api/engine/unload_all", "POST", {})
        self.assertEqual(status, 200)
        self.assertIn(("unload_all",), engine.calls)

        status, _, _ = self.request(server, "/api/engine/pause", "POST", {})
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(self.get(server, "/api/engine")[2])["paused"])
        status, _, _ = self.request(server, "/api/engine/resume", "POST", {})
        self.assertEqual(status, 200)

        status, _, _ = self.request(
            server, "/api/engine/profile", "PUT", {"name": "fast"}
        )
        self.assertEqual(status, 200)
        self.assertIn(("profile", "fast"), engine.calls)

        status, _, body = self.request(
            server, "/api/engine/load", "POST", {"model": "big-model"}
        )
        self.assertEqual(status, 409)
        self.assertEqual(json.loads(body)["code"], "model_not_runnable")

    def test_engine_mutation_rejects_foreign_origin(self) -> None:
        engine = StubEngine()
        self.state.engine = engine
        server = self.start_server()

        status, _, body = self.request(
            server,
            "/api/engine/unload_all",
            "POST",
            {},
            origin="http://evil.example",
        )

        self.assertEqual(status, 403)
        self.assertEqual(json.loads(body)["code"], "origin_rejected")
        self.assertNotIn(("unload_all",), engine.calls)

    def test_chat_proxies_an_sse_stream(self) -> None:
        engine = StubEngine()
        self.state.engine = engine
        server = self.start_server()

        status, headers, body = self.request(
            server,
            "/api/chat",
            "POST",
            {
                "model": "ready-model",
                "messages": [{"role": "user", "content": "hi"}],
                "temperature": 0.2,
                "max_tokens": 32,
            },
        )

        self.assertEqual(status, 200)
        self.assertIn("text/event-stream", headers["Content-Type"])
        self.assertIn(b"hello", body)
        kind, payload = engine.calls[-1]
        self.assertEqual(kind, "chat")
        self.assertEqual(payload["model"], "ready-model")
        self.assertTrue(payload["stream"])
        self.assertEqual(payload["max_tokens"], 32)

    def test_chat_rejects_a_model_that_does_not_fit(self) -> None:
        engine = StubEngine()
        self.state.engine = engine
        server = self.start_server()

        status, _, body = self.request(
            server,
            "/api/chat",
            "POST",
            {"model": "big-model", "messages": [{"role": "user", "content": "hi"}]},
        )

        self.assertEqual(status, 409)
        self.assertEqual(json.loads(body)["code"], "model_not_runnable")

    def test_state_timeline_api(self) -> None:
        self.state.prom_client = StubProm()
        server = self.start_server()

        status, _, body = self.get(server, "/api/state_timeline?range=1h")
        payload = json.loads(body)

        self.assertEqual(status, 200)
        self.assertTrue(payload["enabled"])
        self.assertEqual(payload["models"][0]["model"], "ready-model")
        self.assertGreaterEqual(len(payload["models"][0]["segments"]), 2)

    def test_explore_prom_api(self) -> None:
        self.state.prom_client = StubProm()
        server = self.start_server()
        query = urllib.parse.urlencode({"query": "llm_model_state", "range": "1h"})

        status, _, body = self.get(server, f"/api/explore/prom?{query}")
        payload = json.loads(body)

        self.assertEqual(status, 200)
        self.assertTrue(payload["enabled"])
        self.assertEqual(payload["resultType"], "matrix")
        self.assertTrue(payload["series"])

    def test_explore_loki_api(self) -> None:
        self.state.loki_client = StubLoki()
        server = self.start_server()
        query = urllib.parse.urlencode({"query": '{job="docker"}', "range": "1h"})

        status, _, body = self.get(server, f"/api/explore/loki?{query}")
        payload = json.loads(body)

        self.assertEqual(status, 200)
        self.assertTrue(payload["enabled"])
        self.assertEqual(len(payload["lines"]), 2)

    def test_explore_requires_a_query(self) -> None:
        server = self.start_server()

        status, _, body = self.get(server, "/api/explore/prom?range=1h")
        payload = json.loads(body)

        self.assertEqual(status, 400)
        self.assertEqual(payload["code"], "query_required")

    def test_explicit_public_swap_url_wins(self) -> None:
        state = scan.AppState(
            self.root,
            str(self.root / "metrics.db"),
            "http://engine:8080",
            "secret",
            swap_public_url="https://depot.example/",
        )

        self.assertEqual(
            state.public_swap_base("192.168.0.8:9095"), "https://depot.example"
        )

    def test_unknown_path_is_404(self) -> None:
        server = self.start_server()

        status, _, _ = self.get(server, "/nope")

        self.assertEqual(status, 404)


if __name__ == "__main__":
    unittest.main()
