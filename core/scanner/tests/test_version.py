from __future__ import annotations

import re
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]

SECTION_RE = re.compile(
    r"^## \[(?P<version>\d+\.\d+\.\d+)\] - (?P<date>\d{4}-\d{2}-\d{2})$",
    re.MULTILINE,
)


class VersionTests(unittest.TestCase):
    def test_version_file_is_semver(self) -> None:
        file_version = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
        self.assertRegex(file_version, r"^\d+\.\d+\.\d+$")

    def test_latest_changelog_section_matches_version(self) -> None:
        expected = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
        for name in ("CHANGELOG.md", "CHANGELOG.ru.md"):
            text = (ROOT / name).read_text(encoding="utf-8")
            match = SECTION_RE.search(text)
            self.assertIsNotNone(match, f"{name} has no released version section")
            assert match is not None
            self.assertEqual(match.group("version"), expected, name)

    def test_changelog_dates_match(self) -> None:
        dates = {}
        for name in ("CHANGELOG.md", "CHANGELOG.ru.md"):
            text = (ROOT / name).read_text(encoding="utf-8")
            match = SECTION_RE.search(text)
            self.assertIsNotNone(match, name)
            assert match is not None
            dates[name] = match.group("date")
        self.assertEqual(dates["CHANGELOG.md"], dates["CHANGELOG.ru.md"])


if __name__ == "__main__":
    unittest.main()
