import unittest

from desktop_app import DEVICE_CODE_RE, _friendly_gh_error, validate_submission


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


if __name__ == "__main__":
    unittest.main()
