"""End-to-end join flow in a real Chromium against local pages.

The markup copies the structure of the Zoom pages the bot has to handle (no real
meeting data): the web client lives in an iframe, the button label is wrapped in
a span, the button stays disabled until a name is typed and a camera/microphone
dialog covers the form. No request leaves the computer.

The tests are skipped when Playwright or its Chromium is not installed.
"""
import unittest
from unittest import mock

import bot

try:
    from playwright import sync_api

    with sync_api.sync_playwright() as _playwright:
        _playwright.chromium.launch(args=["--no-sandbox"]).close()
except Exception:
    sync_api = None

LAUNCH_PAGE = """
<button type="button">Join from Zoom Workplace app</button>
<button type="button" onclick="location.href='https://app.zoom.us/wc/12345678901/join'">Join from browser</button>
"""
OUTER_PAGE = '<iframe id="webclient" style="width:900px;height:600px" src="/wc/frame"></iframe>'
CLIENT_PAGE = """
<input id="input-for-name" type="text" maxlength="128">
%(extra)s
<button type="button" class="preview-join-button disabled" aria-disabled="true" aria-label="Join">
  <span>Join</span>
</button>
%(dialog)s
<script>
const button = document.querySelector('.preview-join-button');
document.getElementById('input-for-name').addEventListener('input', event => {
  button.setAttribute('aria-disabled', event.target.value ? 'false' : 'true');
  button.classList.toggle('disabled', !event.target.value);
});
button.addEventListener('click', () => { if (button.getAttribute('aria-disabled') === 'false') { %(on_join)s } });
</script>
"""
MEDIA_DIALOG = """
<div id="overlay" style="position:fixed;inset:0;background:#0008">
  <span class="pepc-permission-dialog__footer-button" role="button"
        onclick="document.getElementById('overlay').remove()">Continue without microphone and camera</span>
</div>
"""
SHOW_LEAVE = "document.body.innerHTML = '<button aria-label=Leave>Leave</button>';"
SHOW_WAITING_ROOM = "document.body.innerHTML = '<p>Please wait, the meeting host will let you in soon.</p>';"
SHOW_INVALID_PASSCODE = "document.body.innerHTML = '<div role=alert>Incorrect passcode</div>';"
ASK_PASSCODE = (
    "document.body.innerHTML = '<input id=input-for-pwd type=password>"
    "<button class=preview-join-button id=send><span>Join</span></button>';"
    "document.getElementById('send').onclick = () => {"
    " if (document.getElementById('input-for-pwd').value === 'Ab12Cd') "
    "document.body.innerHTML = '<button aria-label=Leave>Leave</button>'; };"
)


@unittest.skipIf(sync_api is None, "Playwright Chromium is not installed")
class BrowserFlowTests(unittest.TestCase):
    def join(self, *, on_join=SHOW_LEAVE, dialog="", extra="", passcode="", launch=LAUNCH_PAGE):
        requested = []
        client = CLIENT_PAGE % {"on_join": on_join, "dialog": dialog, "extra": extra}

        def handle(route):
            path = route.request.url.split("zoom.us", 1)[-1].split("?")[0]
            requested.append(path)
            if path.startswith("/j/"):
                body = launch
            elif path.endswith("/join"):
                body = OUTER_PAGE
            elif path == "/wc/frame":
                body = client
            else:
                body = ""
            route.fulfill(status=200, content_type="text/html", body="<!doctype html><body>" + body)

        real_new_context = sync_api.Browser.new_context

        def new_context(browser, **options):
            context = real_new_context(browser, **options)
            context.route("**/*", handle)
            return context

        config = bot.validate_config(
            {
                "meetings": [
                    {
                        "zoom_url": "https://us05web.zoom.us/j/12345678901?pwd=token",
                        "start": "09:00",
                        "days": ["mon"],
                        "passcode": passcode,
                    }
                ]
            }
        )
        config["meetings"][0]["duration_min"] = 0.01
        with mock.patch.object(sync_api.Browser, "new_context", new_context):
            bot.join_meeting(config, 0, manual=True)
        return requested

    def test_joins_through_launch_page_and_web_client(self):
        requested = self.join()
        self.assertIn("/wc/12345678901/join", requested)

    def test_closes_camera_dialog_that_covers_the_join_button(self):
        self.join(dialog=MEDIA_DIALOG)

    def test_waiting_room_is_not_reported_as_actual_meeting_admission(self):
        with self.assertLogs("zoom", level="WARNING") as logs:
            self.join(on_join=SHOW_WAITING_ROOM)
        output = "\n".join(logs.output)
        self.assertIn("НЕ подтверждение входа", output)
        self.assertIn("не допустил его в конференцию", output)
        self.assertNotIn("Подтверждено реальное подключение", output)

    def test_late_passcode_prompt_without_configured_passcode_fails_clearly(self):
        with self.assertRaisesRegex(RuntimeError, "код не задан"):
            self.join(on_join=ASK_PASSCODE)

    def test_invalid_passcode_message_is_detected(self):
        with self.assertRaisesRegex(RuntimeError, "отклонил код доступа"):
            self.join(on_join=SHOW_INVALID_PASSCODE, passcode="incorrect")

    def test_passcode_embedded_in_link_does_not_require_a_passcode_prompt(self):
        self.join(passcode="Ab12Cd")

    def test_answers_a_separate_passcode_prompt(self):
        self.join(on_join=ASK_PASSCODE, passcode="Ab12Cd")

    def test_opens_web_client_directly_when_browser_link_is_missing(self):
        with mock.patch.object(bot, "ENTRY_TIMEOUT_MS", 500):
            requested = self.join(launch="<p>nothing to click</p>")
        self.assertIn("/wc/12345678901/join", requested)

    def test_hidden_recaptcha_badge_is_not_reported_as_a_captcha(self):
        badge = (
            '<div style="visibility:hidden"><iframe title="reCAPTCHA" '
            'src="/recaptcha/enterprise/anchor"></iframe></div>'
        )
        with self.assertLogs("zoom", level="ERROR") as logs, mock.patch.object(bot, "STATE_TIMEOUT_S", 2):
            with self.assertRaises(RuntimeError):
                self.join(on_join="", extra=badge)
        self.assertNotIn("CAPTCHA", "\n".join(logs.output))


if __name__ == "__main__":
    unittest.main()
