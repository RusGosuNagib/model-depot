from __future__ import annotations

import json
import sys
import tempfile
import threading
import unittest
import urllib.error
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

    def test_dashboard_links_point_to_llama_swap(self) -> None:
        self.state.running_snapshot = lambda: (True, {})
        server = self.start_server()

        status, _, body = self.get(server, "/")
        text = body.decode()

        self.assertEqual(status, 200)
        self.assertIn("http://127.0.0.1:8080/v1/models", text)
        self.assertIn("http://127.0.0.1:8080/ui", text)
        self.assertNotIn('href="/v1/models"', text)
        self.assertNotIn('href="/ui"', text)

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
