import unittest
from datetime import datetime
from zoneinfo import ZoneInfo

from invitation import InvitationError, parse_invitation

SAMPLE = """Example Host is inviting you to a scheduled Zoom meeting.

Topic: Example Host's Zoom Meeting
Time: Dec 25, 2026 03:30 AM Kyiv

Join Zoom Meeting
https://us05web.zoom.us/j/12345678901?pwd=ExampleToken.1

Meeting chat link
https://us05web.zoom.us/launch/jc/12345678901

Meeting ID: 123 4567 8901
Passcode: Ab12Cd
"""
BEFORE = datetime(2026, 12, 24, 12, 0, tzinfo=ZoneInfo("Europe/Kyiv"))


def parse(text=SAMPLE, **options):
    options.setdefault("now", BEFORE)
    return parse_invitation(text, **options)


class RecognitionTests(unittest.TestCase):
    def test_reads_every_field_of_a_standard_invitation(self):
        result = parse()
        self.assertEqual(result.zoom_url, "https://us05web.zoom.us/j/12345678901?pwd=ExampleToken.1")
        self.assertEqual(result.meeting_id, "12345678901")
        self.assertEqual(result.passcode, "Ab12Cd")
        self.assertEqual(result.topic, "Example Host's Zoom Meeting")
        self.assertEqual(result.start, "2026-12-25 03:30")
        self.assertEqual(result.source_timezone, "Europe/Kyiv")
        self.assertEqual(result.warnings, [])

    def test_tolerates_email_copy_artifacts(self):
        text = SAMPLE.replace("\n", "\r\n").replace("123 4567 8901", "123\u00a04567\u00a08901")
        text = text.replace("?pwd=ExampleToken.1", "?pwd=ExampleToken.1>")
        self.assertEqual(parse(text).zoom_url, "https://us05web.zoom.us/j/12345678901?pwd=ExampleToken.1")

    def test_converts_time_to_the_schedule_time_zone(self):
        text = SAMPLE.replace("Dec 25, 2026 03:30 AM Kyiv", "Dec 24, 2026 09:15 PM Eastern Time (US and Canada)")
        result = parse(text, target_timezone="Europe/Kyiv")
        self.assertEqual(result.start, "2026-12-25 04:15")
        self.assertEqual(result.source_timezone, "America/New_York")

    def test_twelve_oclock_is_read_correctly(self):
        for clock, expected in (("12:05 AM", "00:05"), ("12:05 PM", "12:05")):
            with self.subTest(clock=clock):
                result = parse(SAMPLE.replace("03:30 AM", clock))
                self.assertEqual(result.start, "2026-12-25 " + expected)

    def test_past_meeting_is_reported(self):
        result = parse(now=datetime(2026, 12, 25, 10, 0, tzinfo=ZoneInfo("Europe/Kyiv")))
        self.assertIn("уже прошло", " ".join(result.warnings))

    def test_recurring_meeting_keeps_link_but_not_time(self):
        for time_block in (
            "Time: Jan 5, 2027 09:00 AM Kyiv\n        Every week on Tue, until Mar 2, 2027, 9 occurrence(s)",
            "Time: This is a recurring meeting Meet anytime",
        ):
            with self.subTest(time_block=time_block):
                result = parse(SAMPLE.replace("Time: Dec 25, 2026 03:30 AM Kyiv", time_block))
                self.assertEqual(result.start, "")
                self.assertEqual(result.meeting_id, "12345678901")
                self.assertIn("Повторяющаяся", result.warnings[0])

    def test_unknown_time_zone_is_not_guessed(self):
        result = parse(SAMPLE.replace("AM Kyiv", "AM Somewhere Standard Time"))
        self.assertEqual(result.start, "")
        self.assertIn("пояс", result.warnings[0])

    def test_unsupported_time_format_is_not_guessed(self):
        result = parse(SAMPLE.replace("Dec 25, 2026 03:30 AM Kyiv", "25.12.2026 03:30"))
        self.assertEqual(result.start, "")
        self.assertIn("не поддерживается", result.warnings[0])

    def test_bare_link_is_recognised(self):
        result = parse("https://zoom.us/j/12345678901")
        self.assertEqual(result.meeting_id, "12345678901")
        self.assertEqual(result.start, "")
        self.assertEqual(len(result.warnings), 2)


class InvalidInvitationTests(unittest.TestCase):
    def assert_rejected(self, text, fragment, **options):
        with self.assertRaises(InvitationError) as caught:
            parse(text, **options)
        message = str(caught.exception)
        self.assertIn(fragment, message)
        for secret in ("ExampleToken", "Ab12Cd", "12345678901"):
            self.assertNotIn(secret, message)

    def test_invalid_input(self):
        cases = {
            "empty": ("   ", "Вставьте"),
            "not text": (None, "Вставьте"),
            "too long": (SAMPLE + "x" * 10_000, "слишком длинный"),
            "no link": ("Topic: hello", "не найдена ссылка"),
            "foreign host": (SAMPLE.replace("us05web.zoom.us/j/", "zoom.us.evil.example/j/"), "домен Zoom"),
            "plain http": (SAMPLE.replace("https://us05web.zoom.us/j/", "http://us05web.zoom.us/j/"), "https://"),
            "registration": ("https://zoom.us/meeting/register/abc", "регистрации"),
            "two meetings": (SAMPLE + "\nhttps://zoom.us/j/99999999999", "несколько"),
            "id mismatch": (SAMPLE.replace("123 4567 8901", "999 9999 9999"), "не совпадает"),
            "broken id": (SAMPLE.replace("123 4567 8901", "12ab"), "повреждён"),
            "empty passcode": (SAMPLE.replace("Passcode: Ab12Cd", "Passcode:"), "Код доступа"),
            "impossible date": (SAMPLE.replace("Dec 25", "Feb 30"), "несуществующие"),
            "impossible hour": (SAMPLE.replace("03:30 AM", "15:30 PM"), "несуществующие"),
        }
        for name, (text, fragment) in cases.items():
            with self.subTest(name):
                self.assert_rejected(text, fragment)

    def test_invalid_schedule_time_zone(self):
        self.assert_rejected(SAMPLE, "часовой пояс", target_timezone="Nowhere/Town")


if __name__ == "__main__":
    unittest.main()
