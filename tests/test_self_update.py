import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock
from urllib.error import URLError

import self_update
from self_update import check_latest_version, read_local_version, stage_update, version_key


COMMIT = "a" * 40
VERSION = "2026.12.27.2"


def make_archive(version=VERSION, *, include_required=True, extra_entries=()):
    payload = io.BytesIO()
    with zipfile.ZipFile(payload, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
        root = f"zoom-{COMMIT[:7]}/"
        files = {
            "app_version.json": json.dumps({
                "version": version, "repository": "nddovatok/zoom", "channel": "stable"
            }),
            "desktop_app.py": "APP_BUILD = 'test'\n",
            "bot.py": "def join():\n    return True\n",
            "updater_runner.py": "def main():\n    return 0\n",
            "self_update.py": "VERSION = 'test'\n",
            "app_logging.py": "import logging\n",
            "invitation.py": "class InvitationError(Exception): pass\n",
            "configure_meetings.py": "def main(): pass\n",
            "Запустить Zoom Attendance.bat": "@echo off\n",
            "README.md": "# test\n",
            "requirements.txt": "playwright==1.66.1\n",
        }
        if not include_required:
            files.pop("bot.py")
        for name, content in files.items():
            bundle.writestr(root + name, content)
        for name, content in extra_entries:
            bundle.writestr(root + name, content)
    return payload.getvalue()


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

    def test_check_pins_manifest_to_the_commit_sha(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "app_version.json").write_text(
                json.dumps({"version": "2026.12.26.1"}), encoding="utf-8"
            )
            responses = [
                json.dumps({"sha": COMMIT}).encode("utf-8"),
                json.dumps({
                    "version": VERSION, "repository": "nddovatok/zoom", "channel": "stable"
                }).encode("utf-8"),
            ]
            with mock.patch.object(self_update, "_request", side_effect=responses) as request:
                result = check_latest_version(root=root)
            self.assertTrue(result["available"])
            self.assertEqual(result["commit_sha"], COMMIT)
            self.assertIn(COMMIT, request.call_args_list[1].args[0])

    def test_unavailable_update_service_is_reported_as_error(self):
        with mock.patch.object(self_update, "_request", side_effect=URLError("offline")):
            with self.assertRaises(URLError):
                check_latest_version()


class StagedDownloadTests(unittest.TestCase):
    def test_valid_archive_is_extracted_and_compile_checked(self):
        archive = make_archive(extra_entries=[("helpers.py", "VALUE = 1\n")])
        with mock.patch.object(self_update, "_request", return_value=archive):
            stage = stage_update(COMMIT, VERSION)
        try:
            self.assertTrue((stage / "desktop_app.py").is_file())
            self.assertEqual(read_local_version(stage), VERSION)
        finally:
            import shutil
            shutil.rmtree(stage, ignore_errors=True)

    def test_incomplete_archive_is_rejected(self):
        with mock.patch.object(self_update, "_request", return_value=make_archive(include_required=False)):
            with self.assertRaisesRegex(ValueError, "incomplete"):
                stage_update(COMMIT, VERSION)

    def test_metadata_mismatch_is_rejected(self):
        with mock.patch.object(self_update, "_request", return_value=make_archive(version="2026.12.27.1")):
            with self.assertRaisesRegex(ValueError, "does not match"):
                stage_update(COMMIT, VERSION)

    def test_path_traversal_is_rejected(self):
        with mock.patch.object(
            self_update, "_request",
            return_value=make_archive(extra_entries=[("../escape.py", "raise SystemExit")]),
        ):
            with self.assertRaises(ValueError):
                stage_update(COMMIT, VERSION)

    def test_invalid_zip_is_rejected(self):
        with mock.patch.object(self_update, "_request", return_value=b"not a zip archive"):
            with self.assertRaises(zipfile.BadZipFile):
                stage_update(COMMIT, VERSION)


if __name__ == "__main__":
    unittest.main()
