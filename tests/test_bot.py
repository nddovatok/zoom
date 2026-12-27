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


    def test_one_time_meeting_is_due_before_midnight_when_lead_window_crosses_day(self):
        config = validate_config(
            {
                "timezone": "Europe/Kyiv",
                "meetings": [
                    {
                        "zoom_url": "https://zoom.us/j/12345678901",
                        "start": "2026-12-25 00:03",
                        "duration_min": 45,
                    }
                ],
            }
        )
        now = datetime(2026, 12, 24, 23, 59, tzinfo=ZoneInfo("Europe/Kyiv"))
        self.assertEqual(due_meeting_indices(config, now), [0])

    def test_one_time_meeting_is_due_after_midnight_during_grace_window(self):
        config = validate_config(
            {
                "timezone": "Europe/Kyiv",
                "meetings": [
                    {
                        "zoom_url": "https://zoom.us/j/12345678901",
                        "start": "2026-12-24 23:58",
                        "duration_min": 45,
                    }
                ],
            }
        )
        now = datetime(2026, 12, 25, 0, 2, tzinfo=ZoneInfo("Europe/Kyiv"))
        self.assertEqual(due_meeting_indices(config, now), [0])

    def test_weekly_meeting_is_due_before_midnight_on_scheduled_weekday(self):
        config = validate_config(
            {
                "timezone": "Europe/Kyiv",
                "meetings": [
                    {
                        "zoom_url": "https://zoom.us/j/12345678901",
                        "start": "00:03",
                        "days": ["fri"],
                    }
                ],
            }
        )
        now = datetime(2026, 12, 24, 23, 59, tzinfo=ZoneInfo("Europe/Kyiv"))
        self.assertEqual(due_meeting_indices(config, now), [0])

    def test_weekly_meeting_grace_window_can_cross_midnight(self):
        config = validate_config(
            {
                "timezone": "Europe/Kyiv",
                "meetings": [
                    {
                        "zoom_url": "https://zoom.us/j/12345678901",
                        "start": "23:58",
                        "days": ["thu"],
                    }
                ],
            }
        )
        now = datetime(2026, 12, 25, 0, 2, tzinfo=ZoneInfo("Europe/Kyiv"))
        self.assertEqual(due_meeting_indices(config, now), [0])

    def test_scheduled_datetime_uses_previous_day_occurrence_after_midnight(self):
        from bot import _scheduled_datetime

        config = validate_config(
            {
                "timezone": "Europe/Kyiv",
                "meetings": [
                    {
                        "zoom_url": "https://zoom.us/j/12345678901",
                        "start": "23:58",
                        "days": ["thu"],
                    }
                ],
            }
        )
        now = datetime(2026, 12, 25, 0, 2, tzinfo=ZoneInfo("Europe/Kyiv"))
        scheduled = _scheduled_datetime(config, config["meetings"][0], now)
        self.assertEqual(scheduled.date().isoformat(), "2026-12-24")
        self.assertEqual(scheduled.hour, 23)
        self.assertEqual(scheduled.minute, 58)

    def test_scheduled_datetime_keeps_occurrence_if_browser_setup_crosses_grace_boundary(self):
        from bot import _scheduled_datetime

        config = validate_config(
            {
                "timezone": "Europe/Kyiv",
                "meetings": [
                    {
                        "zoom_url": "https://zoom.us/j/12345678901",
                        "start": "09:00",
                        "days": ["thu"],
                    }
                ],
            }
        )
        now = datetime(2026, 12, 24, 9, 12, tzinfo=ZoneInfo("Europe/Kyiv"))
        scheduled = _scheduled_datetime(config, config["meetings"][0], now)
        self.assertEqual(scheduled.hour, 9)
        self.assertEqual(scheduled.minute, 0)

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


class BrowserJoinHelperTests(unittest.TestCase):
    class Locator:
        def __init__(self, visible=True):
            self.visible = visible
            self.clicked = False

        @property
        def first(self):
            return self

        def count(self):
            return 1

        def is_visible(self):
            return self.visible

        def click(self, **_kwargs):
            self.clicked = True

    class Scope:
        def __init__(self, selectors=None):
            self.selectors = selectors or {}

        def locator(self, selector):
            return self.selectors.get(selector, BrowserJoinHelperTests.Locator(False))

    class Page(Scope):
        def __init__(self, selectors=None, frames=None):
            super().__init__(selectors)
            self.frames = frames or []
            self.main_frame = None

        def wait_for_timeout(self, _milliseconds):
            pass

    class Context:
        def __init__(self, pages):
            self.pages = pages

    def test_wait_finds_delayed_name_form_in_another_tab(self):
        from bot import ZOOM_NAME_SELECTORS, _wait_for_visible

        name_locator = self.Locator()
        first_page = self.Page()
        popup_page = self.Page({ZOOM_NAME_SELECTORS[0]: name_locator})
        context = self.Context([first_page, popup_page])

        found_page, found_locator = _wait_for_visible(context, ZOOM_NAME_SELECTORS, timeout_ms=10)

        self.assertIs(found_page, popup_page)
        self.assertIs(found_locator, name_locator)

    def test_wait_finds_name_form_inside_child_frame(self):
        from bot import ZOOM_NAME_SELECTORS, _wait_for_visible

        name_locator = self.Locator()
        frame = self.Scope({ZOOM_NAME_SELECTORS[0]: name_locator})
        page = self.Page(frames=[frame])

        found_page, found_locator = _wait_for_visible(
            self.Context([page]), ZOOM_NAME_SELECTORS, timeout_ms=10
        )

        self.assertIs(found_page, page)
        self.assertIs(found_locator, name_locator)

    def test_app_prompt_cancel_is_only_clicked_when_prompt_is_visible(self):
        from bot import ZOOM_APP_LAUNCH_MARKERS, ZOOM_CANCEL_SELECTORS, _dismiss_zoom_app_prompt

        cancel = self.Locator()
        page_without_prompt = self.Page({ZOOM_CANCEL_SELECTORS[0]: cancel})
        self.assertFalse(_dismiss_zoom_app_prompt(self.Context([page_without_prompt])))
        self.assertFalse(cancel.clicked)

        marker = self.Locator()
        page_with_prompt = self.Page({
            ZOOM_APP_LAUNCH_MARKERS[0]: marker,
            ZOOM_CANCEL_SELECTORS[0]: cancel,
        })
        self.assertTrue(_dismiss_zoom_app_prompt(self.Context([page_with_prompt])))
        self.assertTrue(cancel.clicked)

    def test_web_client_url_uses_the_web_client_host_and_keeps_the_query(self):
        from bot import _web_client_url

        self.assertEqual(
            _web_client_url("https://us02web.zoom.us/j/12345678901?pwd=abc#x"),
            "https://app.zoom.us/wc/12345678901/join?pwd=abc",
        )
        self.assertEqual(
            _web_client_url("https://agency.zoomgov.com/j/12345678901"),
            "https://agency.zoomgov.com/wc/join/12345678901",
        )

    def test_web_client_url_is_not_guessed_for_other_links(self):
        from bot import _web_client_url

        for url in ("https://zoom.us/my/room", "https://zoom.us/w/12345678901", "https://zoom.us/j/abc"):
            with self.subTest(url=url):
                self.assertIsNone(_web_client_url(url))


class ManualJoinTests(unittest.TestCase):
    def test_manual_join_does_not_require_a_nearby_scheduled_day(self):
        import sys
        from unittest import mock

        import bot

        config = validate_config(
            {"meetings": [{"zoom_url": "https://zoom.us/j/12345678901", "start": "09:00", "days": ["mon"]}]}
        )
        friday = datetime(2026, 12, 25, 12, 0, tzinfo=ZoneInfo("Europe/Kyiv"))
        # A missing Playwright module stops the call right after the schedule handling.
        with mock.patch.object(bot, "datetime", wraps=datetime) as clock, mock.patch.dict(
            sys.modules, {"playwright.sync_api": None}
        ):
            clock.now.return_value = friday
            with self.assertRaisesRegex(RuntimeError, "Browser dependency"):
                bot.join_meeting(config, 0, manual=True)


class JoinFailureReportTests(unittest.TestCase):
    def test_refusal_is_published_as_github_actions_annotation(self):
        import io
        from contextlib import redirect_stdout
        from unittest import mock

        import bot

        config = {"meetings": [{}]}
        refusal = bot.ZoomJoinError("sign_in_required", "Zoom requires sign in.")
        output = io.StringIO()
        with mock.patch.object(bot, "load_config", return_value=config), mock.patch.object(
            bot, "join_meeting", side_effect=refusal
        ) as joined, mock.patch.dict("os.environ", {"GITHUB_ACTIONS": "true"}), redirect_stdout(output):
            status = bot.main(["--run-now"])
        self.assertEqual(status, 1)
        self.assertIn("::error title=Zoom join::Zoom requires sign in.", output.getvalue())
        self.assertTrue(joined.call_args.kwargs["headless"])
        self.assertIsNone(joined.call_args.kwargs["profile_dir"])


if __name__ == "__main__":
    unittest.main()
