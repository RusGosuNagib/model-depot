from __future__ import annotations

import json
import socket
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import health  # noqa: E402


def write_config(root: Path, text: str = "models: {}\n") -> None:
    (root / "llama-swap.yaml").write_text(text, encoding="utf-8")


def write_inventory(root: Path, models: int = 2) -> None:
    data = {
        "generated_at": "2026-12-03T12:00:00+00:00",
        "models": [{"id": f"m{index}"} for index in range(models)],
    }
    (root / "inventory.json").write_text(json.dumps(data), encoding="utf-8")


class StubProbe:
    def __init__(self, result: dict) -> None:
        self.result = result
        self.calls = 0

    def __call__(self) -> dict:
        self.calls += 1
        return dict(self.result)


class ReadinessTests(unittest.TestCase):
    def test_not_ready_before_first_scan(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            probe = StubProbe({"ok": True})
            readiness = health.Readiness(root, "http://engine", "secret", engine_probe=probe)

            result = readiness.snapshot()

            self.assertFalse(result["ok"])
            self.assertEqual(result["code"], "config_missing")
            self.assertFalse(result["cached"])
            self.assertTrue(result["checked_at"].endswith("Z"))
            self.assertFalse(result["checks"]["config"]["ok"])
            self.assertEqual(probe.calls, 0)

    def test_not_ready_when_inventory_is_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_config(root)
            readiness = health.Readiness(
                root, "http://engine", "secret", engine_probe=StubProbe({"ok": True})
            )

            result = readiness.snapshot()

            self.assertFalse(result["ok"])
            self.assertEqual(result["code"], "inventory_missing")

    def test_not_ready_when_inventory_is_invalid(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_config(root)
            (root / "inventory.json").write_text("{not json", encoding="utf-8")
            readiness = health.Readiness(
                root, "http://engine", "secret", engine_probe=StubProbe({"ok": True})
            )

            result = readiness.snapshot()

            self.assertFalse(result["ok"])
            self.assertEqual(result["code"], "inventory_missing")
            self.assertIn("invalid", result["checks"]["inventory"]["error"])

    def test_not_ready_with_empty_api_key(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_config(root)
            write_inventory(root)
            probe = StubProbe({"ok": True})
            readiness = health.Readiness(root, "http://engine", "", engine_probe=probe)

            result = readiness.snapshot()

            self.assertFalse(result["ok"])
            self.assertEqual(result["code"], "auth_missing")
            self.assertFalse(result["checks"]["auth"]["ok"])
            self.assertEqual(probe.calls, 0)

    def test_not_ready_when_engine_is_unreachable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_config(root)
            write_inventory(root)
            readiness = health.Readiness(
                root,
                "http://engine",
                "secret",
                engine_probe=StubProbe({"ok": False, "error": "connection refused"}),
            )

            result = readiness.snapshot()

            self.assertFalse(result["ok"])
            self.assertEqual(result["code"], "engine_unavailable")
            self.assertEqual(result["checks"]["engine"]["error"], "connection refused")

    def test_ready_after_scan_with_live_engine(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_config(root)
            write_inventory(root, models=2)
            readiness = health.Readiness(
                root, "http://engine", "secret", engine_probe=StubProbe({"ok": True})
            )

            result = readiness.snapshot()

            self.assertTrue(result["ok"])
            self.assertEqual(result["code"], "ok")
            self.assertEqual(result["checks"]["inventory"]["models"], 2)
            self.assertEqual(
                result["checks"]["inventory"]["generated_at"], "2026-12-03T12:00:00+00:00"
            )

    def test_second_call_within_ttl_is_cached(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_config(root)
            write_inventory(root)
            probe = StubProbe({"ok": True})
            readiness = health.Readiness(
                root, "http://engine", "secret", engine_probe=probe, ttl=2.0
            )

            first = readiness.snapshot(now=100.0)
            second = readiness.snapshot(now=101.5)

            self.assertFalse(first["cached"])
            self.assertTrue(second["cached"])
            self.assertEqual(first["checked_at"], second["checked_at"])
            self.assertEqual(probe.calls, 1)

    def test_cache_expires_after_ttl(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_config(root)
            write_inventory(root)
            probe = StubProbe({"ok": True})
            readiness = health.Readiness(
                root, "http://engine", "secret", engine_probe=probe, ttl=2.0
            )

            readiness.snapshot(now=100.0)
            third = readiness.snapshot(now=102.5)

            self.assertFalse(third["cached"])
            self.assertEqual(probe.calls, 2)

    def test_concurrent_snapshots_share_one_probe(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_config(root)
            write_inventory(root)
            calls: list[int] = []

            def slow_probe() -> dict:
                calls.append(1)
                time.sleep(0.05)
                return {"ok": True}

            readiness = health.Readiness(
                root, "http://engine", "secret", engine_probe=slow_probe, ttl=2.0
            )
            results: list[dict] = []
            threads = [
                threading.Thread(target=lambda: results.append(readiness.snapshot()))
                for _ in range(4)
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()

            self.assertEqual(len(calls), 1)
            self.assertTrue(all(result["ok"] for result in results))

    def test_readiness_http_status(self) -> None:
        self.assertEqual(health.readiness_status({"ok": True, "code": "ok"}), 200)
        self.assertEqual(health.readiness_status({"ok": False, "code": "engine_unavailable"}), 503)


class EngineProbeTests(unittest.TestCase):
    def test_probe_engine_succeeds(self) -> None:
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"{}")

            def log_message(self, *_args: object) -> None:
                return

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            url = f"http://127.0.0.1:{server.server_port}"
            result = health.probe_engine(url, "secret", timeout=1.0)
        finally:
            server.shutdown()
            server.server_close()

        self.assertTrue(result["ok"])

    def test_probe_engine_reports_http_error(self) -> None:
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                self.send_response(401)
                self.end_headers()

            def log_message(self, *_args: object) -> None:
                return

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            url = f"http://127.0.0.1:{server.server_port}"
            result = health.probe_engine(url, "secret", timeout=1.0)
        finally:
            server.shutdown()
            server.server_close()

        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "HTTP 401")

    def test_probe_engine_reports_connection_refused(self) -> None:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]

        result = health.probe_engine(f"http://127.0.0.1:{port}", "secret", timeout=0.5)

        self.assertFalse(result["ok"])
        self.assertTrue(result["error"])


class ModelReadinessTests(unittest.TestCase):
    READY = {"ok": True, "code": "ok"}

    def test_model_missing(self) -> None:
        result = health.model_readiness(None, "ghost", self.READY)

        self.assertEqual(result["code"], "model_missing")
        self.assertFalse(result["ready"])
        self.assertEqual(health.model_readiness_status(result), 404)

    def test_model_too_big(self) -> None:
        result = health.model_readiness({"id": "big", "verdict": "too_big"}, "big", self.READY)

        self.assertEqual(result["code"], "model_not_runnable")
        self.assertFalse(result["ready"])
        self.assertEqual(health.model_readiness_status(result), 503)

    def test_model_ready_but_engine_down(self) -> None:
        result = health.model_readiness(
            {"id": "m", "verdict": "fits"}, "m", {"ok": False, "code": "engine_unavailable"}
        )

        self.assertEqual(result["code"], "engine_unavailable")
        self.assertEqual(health.model_readiness_status(result), 503)

    def test_model_ready_but_auth_missing(self) -> None:
        result = health.model_readiness(
            {"id": "m", "verdict": "fits"}, "m", {"ok": False, "code": "auth_missing"}
        )

        self.assertEqual(result["code"], "auth_missing")
        self.assertEqual(health.model_readiness_status(result), 503)

    def test_model_ready(self) -> None:
        result = health.model_readiness({"id": "m", "verdict": "fits"}, "m", self.READY)

        self.assertEqual(result["code"], "ok")
        self.assertTrue(result["ready"])
        self.assertEqual(health.model_readiness_status(result), 200)


if __name__ == "__main__":
    unittest.main()
