from __future__ import annotations

import contextlib
import io
import json
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import logutil  # noqa: E402


def capture(callable_) -> str:
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        callable_()
    return buffer.getvalue()


class LogEventTests(unittest.TestCase):
    def test_emits_one_parsable_json_line(self) -> None:
        output = capture(
            lambda: logutil.log_event(
                "info", "control", "scan", models=3, duration_ms=42, request_id="abc"
            )
        )

        self.assertEqual(output.count("\n"), 1)
        record = json.loads(output)
        self.assertTrue(record["ts"].endswith("Z"))
        self.assertEqual(record["level"], "info")
        self.assertEqual(record["component"], "control")
        self.assertEqual(record["op"], "scan")
        self.assertEqual(record["models"], 3)
        self.assertEqual(record["duration_ms"], 42)
        self.assertEqual(record["request_id"], "abc")

    def test_redacts_secret_fields(self) -> None:
        output = capture(
            lambda: logutil.log_event(
                "info",
                "control",
                "http",
                api_key="super-secret",
                Authorization="Bearer super-secret",
                token="token-value",
                password="hunter2",
                model="qwen3-14b",
            )
        )

        self.assertNotIn("super-secret", output)
        self.assertNotIn("token-value", output)
        self.assertNotIn("hunter2", output)
        record = json.loads(output)
        self.assertEqual(record["api_key"], "[REDACTED]")
        self.assertEqual(record["Authorization"], "[REDACTED]")
        self.assertEqual(record["model"], "qwen3-14b")

    def test_redacts_secrets_inside_message(self) -> None:
        output = capture(
            lambda: logutil.log_event(
                "warning",
                "control",
                "engine",
                message="request failed: Authorization: Bearer abc123 api_key=def456",
            )
        )

        self.assertNotIn("abc123", output)
        self.assertNotIn("def456", output)
        self.assertIn("[REDACTED]", output)

    def test_redacts_nested_lists_and_dicts(self) -> None:
        output = capture(
            lambda: logutil.log_event(
                "info",
                "control",
                "http",
                headers=[{"Authorization": "Bearer super-secret"}],
                extra={"token": "token-value", "model": "m"},
            )
        )

        self.assertNotIn("super-secret", output)
        self.assertNotIn("token-value", output)
        record = json.loads(output)
        self.assertEqual(record["headers"][0]["Authorization"], "[REDACTED]")
        self.assertEqual(record["extra"]["token"], "[REDACTED]")

    def test_reserved_fields_cannot_be_overwritten(self) -> None:
        output = capture(lambda: logutil.log_event("info", "control", "scan", ts="fake"))

        record = json.loads(output)
        self.assertNotEqual(record["ts"], "fake")
        self.assertEqual(record["level"], "info")
        self.assertEqual(record["op"], "scan")

    def test_request_id_is_accepted_or_generated(self) -> None:
        self.assertEqual(logutil.clean_request_id("abc-123.d:e"), "abc-123.d:e")
        generated = logutil.clean_request_id(None)
        self.assertEqual(len(generated), 32)
        self.assertTrue(all(char in "0123456789abcdef" for char in generated))
        self.assertNotEqual(logutil.clean_request_id("bad id\n"), "bad id\n")

    def test_iso_timestamp_is_utc(self) -> None:
        self.assertRegex(logutil.utc_now(), r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")


if __name__ == "__main__":
    unittest.main()
