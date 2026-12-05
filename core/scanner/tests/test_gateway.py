from __future__ import annotations

import json
import sys
import threading
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import gateway  # noqa: E402


class StubHandler(BaseHTTPRequestHandler):
    calls: list[dict] = []

    def _send(self, status, data, content_type="application/json"):
        body = data if isinstance(data, bytes) else json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _record(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        self.calls.append(
            {
                "method": self.command,
                "path": self.path,
                "auth": self.headers.get("Authorization"),
                "body": body,
            }
        )

    def do_GET(self):  # noqa: N802
        self._record()
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/running":
            self._send(200, {"running": [{"model": "m1", "state": "ready"}]})
        elif parsed.path == "/api/profiles":
            self._send(200, {"active": "p1", "profiles": [{"id": "p1"}]})
        elif parsed.path == "/logs":
            self._send(200, b"one\ntwo\nthree\n", "text/plain")
        elif parsed.path == "/api/v1/query_range":
            if urllib.parse.parse_qs(parsed.query).get("query") == ["error"]:
                self._send(400, {"status": "error", "error": "bad query"})
                return
            self._send(
                200,
                {
                    "status": "success",
                    "data": {"resultType": "matrix", "result": [{"metric": {}, "values": [[1, "2"]]}]},
                },
            )
        elif parsed.path == "/loki/api/v1/query_range":
            self._send(
                200,
                {
                    "status": "success",
                    "data": {"result": [{"stream": {"service": "control"}, "values": [["1", "line"]]}]},
                },
            )
        else:
            self._send(404, {"error": "nope"})

    def do_POST(self):  # noqa: N802
        self._record()
        if self.path.startswith("/api/models/pause"):
            self._send(200, {"paused": True})
        elif self.path.startswith("/api/models/unload"):
            self._send(200, b"OK", "text/plain")
        elif self.path.startswith("/upstream/"):
            self._send(404, {"error": "root not found"})
        else:
            self._send(404, {"error": "nope"})

    def do_PUT(self):  # noqa: N802
        self._record()
        self._send(200, {"active": "p2"})

    def log_message(self, *_args):
        return


class GatewayTests(unittest.TestCase):
    def setUp(self):
        StubHandler.calls = []
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), StubHandler)
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def test_engine_running_sends_bearer_token(self):
        client = gateway.EngineClient(self.base, "secret")

        running = client.running()

        self.assertEqual(running[0]["model"], "m1")
        self.assertEqual(StubHandler.calls[-1]["auth"], "Bearer secret")

    def test_engine_unload_and_pause(self):
        client = gateway.EngineClient(self.base, "secret")

        self.assertTrue(client.unload("author/model")["ok"])
        self.assertEqual(StubHandler.calls[-1]["method"], "POST")
        self.assertIn("/api/models/unload/author/model", StubHandler.calls[-1]["path"])

        self.assertTrue(client.pause()["paused"])

    def test_engine_load_accepts_upstream_404(self):
        client = gateway.EngineClient(self.base, "secret")

        result = client.load("m1")

        self.assertTrue(result["ok"])
        self.assertIn("/upstream/m1/", StubHandler.calls[-1]["path"])

    def test_engine_logs_tail(self):
        client = gateway.EngineClient(self.base, "secret")

        lines = client.logs(2)

        self.assertEqual(lines, ["two", "three"])

    def test_engine_set_profile_sends_json(self):
        client = gateway.EngineClient(self.base, "secret")

        result = client.set_profile("p2")

        self.assertEqual(result["active"], "p2")
        self.assertEqual(json.loads(StubHandler.calls[-1]["body"]), {"name": "p2"})

    def test_prometheus_query_range(self):
        client = gateway.PrometheusClient(self.base)

        data = client.query_range("up", 10, 20, 5)

        self.assertEqual(data["resultType"], "matrix")
        self.assertIn("query=up", StubHandler.calls[-1]["path"])
        self.assertIn("start=10", StubHandler.calls[-1]["path"])

    def test_prometheus_http_error_becomes_query_error(self):
        client = gateway.PrometheusClient(self.base)

        with self.assertRaises(gateway.GatewayError) as caught:
            client.query_range("error", 10, 20, 5)

        self.assertEqual(caught.exception.code, "prometheus_query_error")
        self.assertIn("bad query", caught.exception.message)

    def test_loki_query_range(self):
        client = gateway.LokiClient(self.base)

        streams = client.query_range('{job="docker"}', 10, 20, 5)

        self.assertEqual(streams[0]["stream"]["service"], "control")
        self.assertIn("query=%7Bjob%3D%22docker%22%7D", StubHandler.calls[-1]["path"])


if __name__ == "__main__":
    unittest.main()
