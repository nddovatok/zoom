import json
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import desktop_app
from desktop_app import (
    DEVICE_CODE_RE,
    _friendly_gh_error,
    _repo_view_command,
    validate_repository,
    validate_submission,
)


class DesktopSubmissionTests(unittest.TestCase):
    def setUp(self):
        self.config = {
            "timezone": "Europe/Kyiv",
            "meetings": [
                {
                    "zoom_url": "https://zoom.us/j/12345678901?pwd=SECRET_NOT_FOR_LOGS",
                    "start": "09:30",
                    "days": ["mon", "wed"],
                    "duration_min": 50,
                    "join_lead_min": 5,
                    "join_grace_min": 5,
                    "display_name": "Guest",
                    "passcode": "",
                }
            ],
        }

    def test_valid_submission_normalizes_config_and_selected_index(self):
        config, selected = validate_submission({"config": self.config, "launch_index": 0})
        self.assertEqual(config["timezone"], "Europe/Kyiv")
        self.assertEqual(config["meetings"][0]["start"], "09:30")
        self.assertEqual(selected, 0)

    def test_one_time_meeting_is_accepted(self):
        config = {
            "timezone": "Europe/Kyiv",
            "meetings": [
                {
                    "zoom_url": "https://zoom.us/j/12345678901",
                    "start": "2027-01-12 09:30",
                    "days": [],
                    "duration_min": 60,
                }
            ],
        }
        normalized, selected = validate_submission({"config": config, "launch_index": 0})
        self.assertEqual(normalized["meetings"][0]["days"], [])
        self.assertEqual(selected, 0)

    def test_invalid_url_is_reported_without_echoing_secret(self):
        config = dict(self.config)
        config["meetings"] = [dict(self.config["meetings"][0], zoom_url="https://evil.example/SECRET")]
        with self.assertRaises(ValueError) as ctx:
            validate_submission({"config": config, "launch_index": 0})
        self.assertNotIn("SECRET", str(ctx.exception))

    def test_invalid_selected_index_is_rejected(self):
        with self.assertRaises(ValueError):
            validate_submission({"config": self.config, "launch_index": True})
        with self.assertRaises(ValueError):
            validate_submission({"config": self.config, "launch_index": 9})

    def test_device_code_parser_matches_cli_device_code(self):
        match = DEVICE_CODE_RE.search("First copy your one-time code: AB12-CD34")
        self.assertIsNotNone(match)
        self.assertEqual(match.group(0), "AB12-CD34")

    def test_github_permission_error_is_sanitized(self):
        secret = "do-not-print-this-token"
        message = _friendly_gh_error("HTTP 403: resource not accessible " + secret)
        self.assertIn("недостаточно прав", message)
        self.assertNotIn(secret, message)


    def test_repository_name_is_optional_when_git_auto_detection_is_available(self):
        self.assertEqual(validate_repository(""), "")

    def test_repository_name_accepts_owner_and_name(self):
        self.assertEqual(validate_repository("nddovatok/zoom"), "nddovatok/zoom")

    def test_repository_name_rejects_url_or_invalid_format(self):
        for value in ("https://github.com/nddovatok/zoom", "owner", "../zoom", "owner/name/extra"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    validate_repository(value)

    def test_gh_repo_view_uses_explicit_repository_when_provided(self):
        command = _repo_view_command("gh.exe", "nddovatok/zoom")
        self.assertEqual(command[:4], ["gh.exe", "repo", "view", "nddovatok/zoom"])
        self.assertEqual(command[-4:], ["--json", "nameWithOwner", "--jq", ".nameWithOwner"])

    def test_gh_repo_view_can_still_auto_detect_repository(self):
        command = _repo_view_command("gh.exe")
        self.assertEqual(command, ["gh.exe", "repo", "view", "--json", "nameWithOwner", "--jq", ".nameWithOwner"])

    def test_missing_git_metadata_points_user_to_repository_field(self):
        message = _friendly_gh_error("fatal: not a git repository")
        self.assertIn("в интерфейсе", message)
        self.assertIn("владелец/название", message)


class LocalDashboardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), desktop_app.Handler)
        desktop_app.PORT = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base_url = "http://127.0.0.1:" + str(desktop_app.PORT)

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=3)

    def test_dashboard_page_renders_without_local_config_file(self):
        with urlopen(self.base_url + "/", timeout=3) as response:
            body = response.read().decode("utf-8")
        self.assertIn("Параметры конференции", body)
        self.assertIn("Приглашение Zoom — вставьте текст целиком", body)
        self.assertIn("Сборка: " + desktop_app.APP_BUILD, body)
        self.assertIn('id="updateStatus"', body)
        self.assertIn("nddovatok/zoom", body)
        self.assertIn('id="repository"', body)
        self.assertIn("владелец/название", body)
        self.assertIn("Авторизовать через GitHub", body)
        self.assertIn("Сохранить расписание и подключиться сейчас", body)

    def test_private_api_rejects_missing_local_token(self):
        with self.assertRaises(HTTPError):
            urlopen(self.base_url + "/api/state", timeout=3)

    def test_private_api_returns_job_state_with_local_token(self):
        request = Request(self.base_url + "/api/state", headers={"X-Local-Token": desktop_app.TOKEN})
        with urlopen(request, timeout=3) as response:
            data = json.loads(response.read().decode("utf-8"))
        self.assertIn("status", data)
        self.assertIn("active", data)

    def test_update_status_api_returns_current_version(self):
        request = Request(self.base_url + "/api/update", headers={"X-Local-Token": desktop_app.TOKEN})
        with urlopen(request, timeout=3) as response:
            data = json.loads(response.read().decode("utf-8"))
        self.assertIn("status", data)
        self.assertEqual(data["current_version"], desktop_app.APP_BUILD)


    def _post_invitation(self, text):
        return Request(
            self.base_url + "/api/invitation",
            data=json.dumps({"text": text, "timezone": "Europe/Kyiv"}).encode("utf-8"),
            headers={"X-Local-Token": desktop_app.TOKEN, "Content-Type": "application/json"},
        )

    def test_invitation_endpoint_reads_the_link_without_logging_it(self):
        with mock.patch.object(desktop_app.logger, "handle") as handled:
            text = "Join https://zoom.us/j/12345678901?pwd=SECRET_NOT_FOR_LOGS\nPasscode: Ab12Cd"
            with urlopen(self._post_invitation(text), timeout=3) as response:
                data = json.loads(response.read().decode("utf-8"))
        self.assertEqual(data["invitation"]["passcode"], "Ab12Cd")
        handled.assert_not_called()

    def test_invitation_endpoint_returns_a_readable_error(self):
        with self.assertRaises(HTTPError) as caught:
            urlopen(self._post_invitation("hello"), timeout=3)
        self.assertEqual(caught.exception.code, 400)
        self.assertIn("не похоже на приглашение", json.loads(caught.exception.read())["error"])


class LogViewTests(unittest.TestCase):
    def test_traceback_lines_stay_with_their_record(self):
        text = (
            "2026-12-25 03:00:06 | ERROR    | failed\n"
            "  def f(a: str | None = None) -> str | None:\n"
            "2026-12-25 03:00:07 | INFO     | next\n"
        )
        with tempfile.TemporaryDirectory() as folder:
            log = Path(folder) / "zoom.log"
            log.write_text(text, encoding="utf-8")
            with mock.patch.object(desktop_app, "LOG_FILE", log):
                entries = desktop_app.log_entries()
        self.assertEqual([entry["level"] for entry in entries], ["ERROR", "INFO"])
        self.assertIn("def f(", entries[0]["message"])


if __name__ == "__main__":
    unittest.main()
