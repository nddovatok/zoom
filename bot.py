from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from datetime import date, datetime, time as clock_time, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

WEEKDAYS = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}
ZOOM_HOSTS = ("zoom.us", "zoom.com", "zoomgov.com")
MAX_MEETINGS = 100
MAX_DURATION_MIN = 180


class ConfigError(ValueError):
    """A configuration problem with a deliberately non-sensitive message."""


def _safe_text(value: Any, *, max_length: int, default: str = "") -> str:
    if value is None:
        return default
    if not isinstance(value, str):
        raise ConfigError("Configuration is invalid.")
    value = value.strip()
    if len(value) > max_length or any(ord(char) < 32 for char in value):
        raise ConfigError("Configuration is invalid.")
    return value


def _bounded_int(value: Any, low: int, high: int, default: int) -> int:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ConfigError("Configuration is invalid.")
    return value


def _validate_zoom_url(value: Any) -> str:
    url = _safe_text(value, max_length=2048)
    try:
        parsed = urlsplit(url)
        hostname = (parsed.hostname or "").lower().rstrip(".")
    except ValueError:
        raise ConfigError("Configuration is invalid.") from None
    allowed = any(hostname == root or hostname.endswith("." + root) for root in ZOOM_HOSTS)
    if parsed.scheme != "https" or not allowed or not parsed.path or parsed.username or parsed.password:
        raise ConfigError("Configuration is invalid.")
    return url


def _parse_start(value: Any) -> tuple[str, datetime | None, clock_time | None]:
    raw = _safe_text(value, max_length=16)
    try:
        one_time = datetime.strptime(raw, "%Y-%m-%d %H:%M")
        return raw, one_time, None
    except ValueError:
        pass
    try:
        weekly = datetime.strptime(raw, "%H:%M").time()
        return raw, None, weekly
    except ValueError:
        raise ConfigError("Configuration is invalid.") from None


def validate_config(data: Any) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise ConfigError("Configuration is invalid.")

    timezone_name = _safe_text(data.get("timezone", "Europe/Kyiv"), max_length=64)
    try:
        ZoneInfo(timezone_name)
    except (ZoneInfoNotFoundError, ValueError):
        raise ConfigError("Configuration is invalid.") from None

    meetings = data.get("meetings")
    if not isinstance(meetings, list) or not 1 <= len(meetings) <= MAX_MEETINGS:
        raise ConfigError("Configuration is invalid.")

    normalized: list[dict[str, Any]] = []
    for item in meetings:
        if not isinstance(item, dict):
            raise ConfigError("Configuration is invalid.")
        zoom_url = _validate_zoom_url(item.get("zoom_url"))
        start, one_time, _weekly_time = _parse_start(item.get("start"))

        days_value = item.get("days", [])
        if one_time is None:
            if not isinstance(days_value, list) or not days_value:
                raise ConfigError("Configuration is invalid.")
            days = [_safe_text(day, max_length=3).lower() for day in days_value]
            if len(set(days)) != len(days) or any(day not in WEEKDAYS for day in days):
                raise ConfigError("Configuration is invalid.")
        else:
            if days_value not in (None, []):
                raise ConfigError("Configuration is invalid.")
            days = []

        duration = _bounded_int(item.get("duration_min"), 1, MAX_DURATION_MIN, 60)
        lead = _bounded_int(item.get("join_lead_min"), 0, 15, 5)
        grace = _bounded_int(item.get("join_grace_min"), 0, 15, 5)
        display_name = _safe_text(item.get("display_name"), max_length=64, default="Guest") or "Guest"
        passcode = _safe_text(item.get("passcode"), max_length=64)

        normalized.append(
            {
                "zoom_url": zoom_url,
                "start": start,
                "days": days,
                "duration_min": duration,
                "join_lead_min": lead,
                "join_grace_min": grace,
                "display_name": display_name,
                "passcode": passcode,
            }
        )

    return {"timezone": timezone_name, "meetings": normalized}


def load_config(config_path: str | None = None) -> dict[str, Any]:
    raw = os.environ.get("ZOOM_MEETINGS_JSON", "")
    if not raw:
        path = Path(config_path or "config.json")
        try:
            raw = path.read_text(encoding="utf-8")
        except OSError:
            raise ConfigError("Configuration is unavailable.") from None
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        raise ConfigError("Configuration is invalid.") from None
    return validate_config(data)


def due_meeting_indices(config: dict[str, Any], now: datetime | None = None) -> list[int]:
    zone = ZoneInfo(config["timezone"])
    current = now or datetime.now(zone)
    if current.tzinfo is None:
        current = current.replace(tzinfo=zone)
    else:
        current = current.astimezone(zone)

    matches: list[int] = []
    for index, meeting in enumerate(config["meetings"]):
        start = meeting["start"]
        if len(start) > 5:
            scheduled = datetime.strptime(start, "%Y-%m-%d %H:%M").replace(tzinfo=zone)
            if current.date() != scheduled.date():
                continue
        else:
            if WEEKDAYS_INV[current.weekday()] not in meeting["days"]:
                continue
            scheduled_time = datetime.strptime(start, "%H:%M").time()
            scheduled = datetime.combine(current.date(), scheduled_time, tzinfo=zone)

        delta_minutes = (current - scheduled).total_seconds() / 60
        if -meeting["join_lead_min"] <= delta_minutes <= meeting["join_grace_min"]:
            matches.append(index)

    return matches


WEEKDAYS_INV = {value: key for key, value in WEEKDAYS.items()}


def _write_check_output(due: bool, meeting_index: int | None) -> None:
    output_path = os.environ.get("GITHUB_OUTPUT")
    if output_path:
        with open(output_path, "a", encoding="utf-8") as output:
            output.write(f"due={'true' if due else 'false'}\n")
            if meeting_index is not None:
                output.write(f"meeting_index={meeting_index}\n")
    else:
        print("DUE" if due else "NOT_DUE")


ZOOM_NAME_SELECTORS = [
    "input#inputname",
    "input[name='inputname']",
    "input[placeholder*='name' i]",
    "input[aria-label*='name' i]",
    "input[autocomplete='name']",
    "input[id*='name' i]",
    "input[name*='name' i]",
]
ZOOM_BROWSER_JOIN_SELECTORS = [
    "a:has-text('Join from your browser')",
    "button:has-text('Join from your browser')",
    "a:has-text('Join from browser')",
    "button:has-text('Join from browser')",
    "text=/join\\s+from\\s+(your\\s+)?browser/i",
]
ZOOM_APP_LAUNCH_MARKERS = [
    "text=/Open Zoom Meetings|Open zoom\\.us|Launch Meeting/i",
]
ZOOM_CANCEL_SELECTORS = [
    "button:has-text('Cancel')",
    "a:has-text('Cancel')",
    "text=/^\\s*Cancel\\s*$/i",
]


def _first_visible(page: Any, selectors: list[str]) -> Any | None:
    scopes = [page]
    try:
        main_frame = getattr(page, "main_frame", None)
        scopes.extend(frame for frame in page.frames if frame is not main_frame)
    except Exception:
        pass

    for scope in scopes:
        for selector in selectors:
            try:
                locator = scope.locator(selector).first
                if locator.count() and locator.is_visible():
                    return locator
            except Exception:
                continue
    return None


def _wait_for_visible(context: Any, selectors: list[str], timeout_ms: int = 15000) -> tuple[Any | None, Any | None]:
    """Wait for a visible control in any current tab or child frame."""
    deadline = time.monotonic() + max(timeout_ms, 0) / 1000
    while True:
        try:
            pages = list(context.pages)
        except Exception:
            pages = []

        for candidate in reversed(pages):
            locator = _first_visible(candidate, selectors)
            if locator is not None:
                return candidate, locator

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None, None

        wait_ms = min(250, max(1, int(remaining * 1000)))
        if pages:
            try:
                pages[-1].wait_for_timeout(wait_ms)
                continue
            except Exception:
                pass
        time.sleep(wait_ms / 1000)


def _dismiss_zoom_app_prompt(context: Any) -> bool:
    """Click Cancel only when a Zoom application-launch prompt is visible."""
    try:
        pages = list(context.pages)
    except Exception:
        pages = []

    for candidate in reversed(pages):
        if _first_visible(candidate, ZOOM_APP_LAUNCH_MARKERS) is None:
            continue
        if _click_first(candidate, ZOOM_CANCEL_SELECTORS):
            return True
    return False


def _click_first(page: Any, selectors: list[str], timeout_ms: int = 4000) -> bool:
    locator = _first_visible(page, selectors)
    if locator is None:
        return False
    try:
        locator.click(timeout=timeout_ms)
        return True
    except Exception:
        return False


def _fill_first(page: Any, selectors: list[str], value: str) -> bool:
    locator = _first_visible(page, selectors)
    if locator is None:
        return False
    try:
        locator.fill(value, timeout=5000)
        return True
    except Exception:
        return False


def _scheduled_datetime(config: dict[str, Any], meeting: dict[str, Any], now: datetime) -> datetime:
    zone = ZoneInfo(config["timezone"])
    if len(meeting["start"]) > 5:
        return datetime.strptime(meeting["start"], "%Y-%m-%d %H:%M").replace(tzinfo=zone)
    return datetime.combine(now.astimezone(zone).date(), datetime.strptime(meeting["start"], "%H:%M").time(), tzinfo=zone)


def join_meeting(config: dict[str, Any], meeting_index: int) -> None:
    if not 0 <= meeting_index < len(config["meetings"]):
        raise ConfigError("Configuration is invalid.")

    meeting = config["meetings"][meeting_index]
    now = datetime.now(ZoneInfo(config["timezone"]))
    scheduled = _scheduled_datetime(config, meeting, now)
    end_timestamp = (scheduled + timedelta(minutes=meeting["duration_min"])).timestamp()

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        raise RuntimeError("Browser dependency is unavailable.") from None

    stage = "starting Playwright"
    browser = None
    context = None
    print("Starting browser session.", flush=True)

    try:
        with sync_playwright() as playwright:
            stage = "launching Chromium"
            print("Diagnostic: launching Chromium.", flush=True)
            browser = playwright.chromium.launch(
                headless=True,
                args=["--no-sandbox", "--disable-dev-shm-usage"],
            )
            print("Diagnostic: Chromium launched.", flush=True)

            stage = "creating browser context"
            context = browser.new_context(permissions=[])
            page = context.new_page()
            print("Diagnostic: browser context created.", flush=True)

            stage = "opening meeting page"
            page.goto(meeting["zoom_url"], wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(500)
            print("Diagnostic: meeting page loaded.", flush=True)

            if _dismiss_zoom_app_prompt(context):
                print("Diagnostic: Zoom application prompt dismissed.", flush=True)

            stage = "finding Zoom browser-join link or display-name form"
            entry_page, _entry_locator = _wait_for_visible(
                context,
                ZOOM_NAME_SELECTORS + ZOOM_BROWSER_JOIN_SELECTORS,
                timeout_ms=15000,
            )
            if entry_page is None and _dismiss_zoom_app_prompt(context):
                print("Diagnostic: Zoom application prompt dismissed.", flush=True)
                entry_page, _entry_locator = _wait_for_visible(
                    context,
                    ZOOM_NAME_SELECTORS + ZOOM_BROWSER_JOIN_SELECTORS,
                    timeout_ms=15000,
                )

            if entry_page is None:
                print(
                    "Diagnostic: no browser-join link or display-name form appeared; "
                    "browser joining may be disabled by host settings or meeting security.",
                    file=sys.stderr,
                    flush=True,
                )
                raise RuntimeError("Zoom browser joining is unavailable.")

            if _first_visible(entry_page, ZOOM_NAME_SELECTORS) is not None:
                name_page = entry_page
                print("Diagnostic: display-name form is already available.", flush=True)
            else:
                stage = "opening browser join form"
                browser_join_clicked = _click_first(entry_page, ZOOM_BROWSER_JOIN_SELECTORS)
                if not browser_join_clicked and _dismiss_zoom_app_prompt(context):
                    print("Diagnostic: Zoom application prompt dismissed.", flush=True)
                    join_page, _join_locator = _wait_for_visible(
                        context,
                        ZOOM_BROWSER_JOIN_SELECTORS,
                        timeout_ms=15000,
                    )
                    if join_page is not None:
                        browser_join_clicked = _click_first(join_page, ZOOM_BROWSER_JOIN_SELECTORS)
                if not browser_join_clicked:
                    raise RuntimeError("Zoom browser-join link could not be opened.")
                print("Diagnostic: browser join link clicked.", flush=True)

                stage = "waiting for display-name form"
                name_page, _name_locator = _wait_for_visible(
                    context,
                    ZOOM_NAME_SELECTORS,
                    timeout_ms=30000,
                )
                if name_page is None:
                    raise RuntimeError("Zoom display-name form did not appear.")

            stage = "finding display-name field"
            name_ok = _fill_first(name_page, ZOOM_NAME_SELECTORS, meeting["display_name"])
            if not name_ok:
                raise RuntimeError("Zoom display-name field could not be filled.")
            print("Diagnostic: display-name field filled.", flush=True)

            if meeting["passcode"]:
                stage = "finding and filling passcode field"
                passcode_ok = _fill_first(
                    name_page,
                    [
                        "input#inputpasscode",
                        "input[name='inputpasscode']",
                        "input[type='password']",
                        "input[placeholder*='passcode' i]",
                    ],
                    meeting["passcode"],
                )
                print(
                    "Diagnostic: separate passcode field filled."
                    if passcode_ok
                    else "Diagnostic: separate passcode field not found.",
                    flush=True,
                )

            stage = "submitting join form"
            join_clicked = _click_first(
                name_page,
                [
                    "button:has-text('Join')",
                    "button:has-text('Join Meeting')",
                    "input[type='submit']",
                ],
                timeout_ms=10000,
            )
            print(
                "Diagnostic: join button clicked."
                if join_clicked
                else "Diagnostic: join button not found.",
                flush=True,
            )

            stage = "waiting for meeting or waiting room"
            joined_or_waiting = False
            join_deadline = time.monotonic() + 180
            state_selectors = [
                "button[aria-label*='Leave' i]",
                "button:has-text('Leave')",
                "text=/Waiting for the host|Please wait for the host|Waiting Room/i",
                "text=/Mute|Unmute/i",
            ]
            while time.monotonic() < join_deadline:
                state_page, _state_locator = _wait_for_visible(
                    context,
                    state_selectors,
                    timeout_ms=1000,
                )
                if state_page is not None:
                    page = state_page
                    joined_or_waiting = True
                    break

            if not joined_or_waiting:
                raise RuntimeError("Meeting join could not be confirmed.")

            print("Join flow reached the meeting or waiting room.", flush=True)
            stage = "keeping meeting session open"
            while time.time() < end_timestamp:
                page.wait_for_timeout(5000)
            print("Session finished.", flush=True)

    except Exception as exc:
        # Log only a fixed stage label and exception class. Never print exception text,
        # page content, URLs, meeting IDs, names, or passcodes.
        print(
            f"Diagnostic: failed during {stage} ({type(exc).__name__}).",
            file=sys.stderr,
            flush=True,
        )
        raise
    finally:
        if context is not None:
            try:
                context.close()
            except Exception as exc:
                print(
                    f"Diagnostic: browser context cleanup failed ({type(exc).__name__}).",
                    file=sys.stderr,
                    flush=True,
                )
        if browser is not None:
            try:
                browser.close()
            except Exception as exc:
                print(
                    f"Diagnostic: browser cleanup failed ({type(exc).__name__}).",
                    file=sys.stderr,
                    flush=True,
                )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Join a configured Zoom meeting on schedule.")
    parser.add_argument("--check", action="store_true", help="Check whether a meeting is due.")
    parser.add_argument("--config", help="Optional local configuration file (never commit it).")
    args = parser.parse_args(argv)

    try:
        config = load_config(args.config)
        if args.check:
            due = due_meeting_indices(config)
            if len(due) > 1:
                raise ConfigError("More than one meeting is due at the same time.")
            _write_check_output(bool(due), due[0] if due else None)
            return 0

        raw_index = os.environ.get("ZOOM_MEETING_INDEX", "")
        if not raw_index.isdigit():
            raise ConfigError("Configuration is invalid.")
        join_meeting(config, int(raw_index))
        return 0
    except ConfigError:
        print("Configuration is unavailable or invalid.", file=sys.stderr)
        return 2
    except Exception:
        # Do not print exception text: browser errors can contain invite URLs or meeting data.
        print("Execution failed. Sensitive diagnostics were suppressed.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
