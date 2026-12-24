import unittest
from datetime import datetime
from zoneinfo import ZoneInfo

from bot import ConfigError, due_meeting_indices, validate_config


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.weekly = {
            "timezone": "Europe/Kyiv",
            "meetings": [
                {
                    "zoom_url": "https://zoom.us/j/12345678901?pwd=REDACTED",
                    "start": "09:00",
                    "days": ["thu"],
                    "duration_min": 60,
                }
            ],
        }

    def test_valid_weekly_configuration(self):
        config = validate_config(self.weekly)
        self.assertEqual(config["timezone"], "Europe/Kyiv")
        self.assertEqual(config["meetings"][0]["display_name"], "Guest")
        self.assertEqual(config["meetings"][0]["join_lead_min"], 5)

    def test_rejects_non_https_url(self):
        config = {**self.weekly, "meetings": [{**self.weekly["meetings"][0], "zoom_url": "http://zoom.us/j/123"}]}
        with self.assertRaises(ConfigError):
            validate_config(config)

    def test_rejects_non_zoom_host(self):
        config = {**self.weekly, "meetings": [{**self.weekly["meetings"][0], "zoom_url": "https://zoom.example.invalid/j/123"}]}
        with self.assertRaises(ConfigError):
            validate_config(config)

    def test_rejects_invalid_duration(self):
        config = {**self.weekly, "meetings": [{**self.weekly["meetings"][0], "duration_min": 999}]}
        with self.assertRaises(ConfigError):
            validate_config(config)

    def test_rejects_weekly_schedule_without_days(self):
        config = {**self.weekly, "meetings": [{**self.weekly["meetings"][0], "days": []}]}
        with self.assertRaises(ConfigError):
            validate_config(config)

    def test_meeting_is_due_inside_lead_window(self):
        config = validate_config(self.weekly)
        now = datetime(2026, 12, 24, 8, 56, tzinfo=ZoneInfo("Europe/Kyiv"))
        self.assertEqual(due_meeting_indices(config, now), [0])

    def test_meeting_is_due_inside_grace_window(self):
        config = validate_config(self.weekly)
        now = datetime(2026, 12, 24, 9, 4, tzinfo=ZoneInfo("Europe/Kyiv"))
        self.assertEqual(due_meeting_indices(config, now), [0])

    def test_meeting_is_not_due_outside_window(self):
        config = validate_config(self.weekly)
        now = datetime(2026, 12, 24, 9, 7, tzinfo=ZoneInfo("Europe/Kyiv"))
        self.assertEqual(due_meeting_indices(config, now), [])

    def test_weekday_must_match(self):
        config = validate_config(self.weekly)
        now = datetime(2026, 12, 25, 9, 0, tzinfo=ZoneInfo("Europe/Kyiv"))
        self.assertEqual(due_meeting_indices(config, now), [])

    def test_one_time_meeting_is_due_only_on_selected_date(self):
        config = validate_config(
            {
                "timezone": "Europe/Kyiv",
                "meetings": [
                    {
                        "zoom_url": "https://zoom.us/j/12345678901",
                        "start": "2026-12-24 09:00",
                        "duration_min": 45,
                    }
                ],
            }
        )
        same_day = datetime(2026, 12, 24, 9, 1, tzinfo=ZoneInfo("Europe/Kyiv"))
        next_day = datetime(2026, 12, 25, 9, 1, tzinfo=ZoneInfo("Europe/Kyiv"))
        self.assertEqual(due_meeting_indices(config, same_day), [0])
        self.assertEqual(due_meeting_indices(config, next_day), [])

    def test_multiple_meetings_can_have_separate_schedules(self):
        config = validate_config(
            {
                "timezone": "Europe/Kyiv",
                "meetings": [
                    {"zoom_url": "https://zoom.us/j/12345678901", "start": "09:00", "days": ["thu"]},
                    {"zoom_url": "https://zoom.us/j/12345678902", "start": "10:00", "days": ["thu"]},
                ],
            }
        )
        now = datetime(2026, 12, 24, 9, 1, tzinfo=ZoneInfo("Europe/Kyiv"))
        self.assertEqual(due_meeting_indices(config, now), [0])


if __name__ == "__main__":
    unittest.main()
