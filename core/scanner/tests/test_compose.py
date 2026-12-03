from __future__ import annotations

import unittest
from pathlib import Path

import yaml

HERE = Path(__file__).resolve()
ROOT = HERE.parents[3]


class ComposeLoggingTests(unittest.TestCase):
    def setUp(self) -> None:
        with open(ROOT / "compose.yaml", "r", encoding="utf-8") as f:
            self.compose = yaml.safe_load(f)

    def test_every_service_keeps_bounded_json_file_logging(self) -> None:
        for name, service in self.compose["services"].items():
            with self.subTest(service=name):
                logging = service.get("logging")
                self.assertIsInstance(logging, dict)
                self.assertEqual(logging.get("driver"), "json-file")
                options = logging.get("options") or {}
                self.assertEqual(options.get("max-size"), "20m")
                self.assertEqual(options.get("max-file"), "3")

    def test_control_gets_capture_settings_from_the_environment(self) -> None:
        env = self.compose["services"]["control"]["environment"]
        self.assertEqual(env["CAPTURE_BUFFER_MB"], "${CAPTURE_BUFFER_MB:-0}")
        self.assertEqual(
            env["CAPTURE_RETENTION_HOURS"], "${CAPTURE_RETENTION_HOURS:-24}"
        )


if __name__ == "__main__":
    unittest.main()
