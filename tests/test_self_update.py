import json
import tempfile
import unittest
from pathlib import Path

from self_update import read_local_version, version_key
from bot import _redact_text, _safe_url


class VersionParsingTests(unittest.TestCase):
    def test_reads_version_from_installation_folder(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "app_version.json").write_text(
                json.dumps({"version": "2026.12.26.1", "repository": "nddovatok/zoom"}),
                encoding="utf-8",
            )
            self.assertEqual(read_local_version(root), "2026.12.26.1")

    def test_invalid_or_missing_version_falls_back_safely(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            self.assertEqual(read_local_version(root), "0.0.0")
            (root / "app_version.json").write_text("{broken", encoding="utf-8")
            self.assertEqual(read_local_version(root), "0.0.0")

    def test_version_ordering_is_numeric(self):
        self.assertGreater(version_key("2026.12.26.10"), version_key("2026.12.26.2"))
        self.assertGreater(version_key("2027.1.1"), version_key("2026.12.31"))
        with self.assertRaises(ValueError):
            version_key("../main")


class BrowserLogRedactionTests(unittest.TestCase):
    def test_url_redaction_removes_query_and_meeting_id(self):
        safe = _safe_url("https://us05web.zoom.us/j/12345678901?pwd=secret-token#fragment")
        self.assertNotIn("12345678901", safe)
        self.assertNotIn("secret-token", safe)
        self.assertNotIn("fragment", safe)
        self.assertIn("<id>", safe)

    def test_text_redaction_masks_password_id_email_and_url_query(self):
        value = _redact_text(
            "Passcode: Ab12Cd, ID 123 4567 8901, user@example.com, "
            "https://zoom.us/j/12345678901?pwd=private-token"
        )
        for secret in ("Ab12Cd", "123 4567 8901", "user@example.com", "private-token"):
            self.assertNotIn(secret, value)
        self.assertIn("<redacted>", value)
        self.assertIn("<email>", value)


if __name__ == "__main__":
    unittest.main()
