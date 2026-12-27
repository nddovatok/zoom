from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
import time
import traceback
import uuid
from contextlib import ExitStack
from datetime import datetime, time as clock_time, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

WEEKDAYS = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}
WEEKDAYS_INV = {value: key for key, value in WEEKDAYS.items()}
ZOOM_HOSTS = ("zoom.us", "zoom.com", "zoomgov.com")
MAX_MEETINGS = 100
MAX_DURATION_MIN = 180
logger = logging.getLogger('zoom')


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


def _localize(value: datetime, zone: ZoneInfo) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=zone)
    return value.astimezone(zone)


def _scheduled_occurrences(
    config: dict[str, Any], meeting: dict[str, Any], current: datetime
) -> list[datetime]:
    """Return nearby occurrences, including meetings whose join window crosses midnight."""
    zone = ZoneInfo(config["timezone"])
    local_current = _localize(current, zone)
    start = meeting["start"]

    if len(start) > 5:
        scheduled = datetime.strptime(start, "%Y-%m-%d %H:%M").replace(tzinfo=zone)
        return [scheduled]

    scheduled_time = datetime.strptime(start, "%H:%M").time()
    occurrences: list[datetime] = []
    for day_offset in (-1, 0, 1):
        scheduled_date = local_current.date() + timedelta(days=day_offset)
        weekday = WEEKDAYS_INV[scheduled_date.weekday()]
        if weekday in meeting["days"]:
            occurrences.append(datetime.combine(scheduled_date, scheduled_time, tzinfo=zone))
    return occurrences


def due_meeting_indices(config: dict[str, Any], now: datetime | None = None) -> list[int]:
    zone = ZoneInfo(config["timezone"])
    current = _localize(now or datetime.now(zone), zone)

    matches: list[int] = []
    for index, meeting in enumerate(config["meetings"]):
        for scheduled in _scheduled_occurrences(config, meeting, current):
            # Timestamps compare elapsed time correctly across daylight-saving changes.
            delta_minutes = (current.timestamp() - scheduled.timestamp()) / 60
            if -meeting["join_lead_min"] <= delta_minutes <= meeting["join_grace_min"]:
                matches.append(index)
                break

    return matches


def _write_check_output(due: bool, meeting_index: int | None) -> None:
    output_path = os.environ.get("GITHUB_OUTPUT")
    if output_path:
        with open(output_path, "a", encoding="utf-8") as output:
            output.write(f"due={'true' if due else 'false'}\n")
            if meeting_index is not None:
                output.write(f"meeting_index={meeting_index}\n")
    else:
        print("DUE" if due else "NOT_DUE")


ENTRY_TIMEOUT_MS = 15000
STATE_TIMEOUT_S = 180
ZOOM_NAME_SELECTORS = [
    "input#input-for-name",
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
ZOOM_LAUNCH_SELECTORS = [
    "button:has-text('Launch Meeting')",
    "a:has-text('Launch Meeting')",
    "[role='button']:has-text('Launch Meeting')",
]
ZOOM_PASSCODE_SELECTORS = [
    "input#input-for-pwd",
    "input#inputpasscode",
    "input[name='inputpasscode']",
    "input[type='password']",
    "input[placeholder*='passcode' i]",
    "input[placeholder*='password' i]",
    "input[aria-label*='passcode' i]",
    "input[name*='password' i]",
]
ZOOM_JOIN_BUTTON_SELECTORS = [
    "button.preview-join-button",
    "button[aria-label='Join']",
    "button:has-text('Join Meeting')",
    "button:text-is('Join')",
    "input[type='submit'][value*='Join' i]",
]
ZOOM_NO_MEDIA_SELECTORS = [
    "text=/Continue without microphone and camera|Continue without audio|Continue without video/i",
]
ZOOM_WAITING_ROOM_SELECTORS = [
    "text=/Waiting Room|Waiting for the host|Please wait for the host|host will let you in|host has been notified|waiting for host to start/i",
]
# A participant is admitted only when both a Leave control and an in-meeting
# media control are visible. Participants/Chat controls are not admission evidence.
ZOOM_LEAVE_SELECTORS = [
    "button[aria-label*='Leave' i]",
    "button:has-text('Leave')",
]
ZOOM_MEDIA_CONTROL_SELECTORS = [
    "button[aria-label*='mute' i]",
    "button[aria-label*='unmute' i]",
    "button[aria-label*='start video' i]",
    "button[aria-label*='stop video' i]",
]
ZOOM_NON_EVIDENCE_TOOLBAR_SELECTORS = [
    "button[aria-label*='participants list' i]",
    "button[aria-label*='chat panel' i]",
]
ZOOM_JOINED_SELECTORS = ZOOM_LEAVE_SELECTORS
ZOOM_SIGN_IN_URL = "https://zoom.us/signin"
BROWSER_CHANNELS = ("chrome", "msedge", None)

ZOOM_INVALID_PASSCODE_SELECTORS = [
    "text=/Incorrect passcode|Invalid passcode|Wrong passcode|passcode is incorrect|incorrect meeting password/i",
]
ZOOM_CAPTCHA_SELECTORS = [
    "iframe[src*='/bframe']",
    "iframe[title*='captcha' i]",
    "text=/Verify you are (a )?human|Complete the security check|Security verification/i",
]
ZOOM_AUTH_SELECTORS = [
    "text=/Sign in to join|Sign in to continue|Only authenticated users|authorized attendees/i",
]
ZOOM_BLOCKERS = [
    ("bot_blocked", "Zoom отклонил вход: браузер распознан как автоматизированный. Обход не выполняется.",
     ["text=/automated bots are(n't| not) allowed|automated participants are not allowed/i"]),
    ("sign_in_required", "Zoom требует входа в учётную запись. Используйте кнопку «Войти в аккаунт Zoom» и повторите подключение.",
     ["text=/sign in to your zoom account to join|please sign in to join|only authenticated users|authorized attendees/i"]),
    ("registration_required", "Для этой встречи требуется регистрация; регистрация через приложение не поддерживается.",
     ["text=/registration is required|register to join/i"]),
    ("invalid_link", "Zoom не нашёл встречу: ссылка или идентификатор недействительны.",
     ["text=/meeting link is invalid|invalid meeting id|meeting ID is not valid/i"]),
    ("invalid_passcode", "Zoom отклонил код доступа. Проверьте приглашение.",
     ["text=/(wrong|incorrect|invalid) (meeting )?passcode|passcode (is )?(wrong|incorrect)/i"]),
    ("unsupported_browser", "Zoom не поддерживает этот браузер.",
     ["text=/browser is not supported|unsupported browser/i"]),
    ("removed", "Организатор удалил участника или отклонил вход.",
     ["text=/you have been removed|host has removed you/i"]),
    ("meeting_ended", "Конференция уже завершена.",
     ["text=/meeting has been ended|meeting has ended/i"]),
]
ZOOM_REGISTRATION_SELECTORS = [
    "text=/(meeting|webinar) registration required|Register to join/i",
]
ZOOM_PAGE_PROBLEMS = [
    ("ссылка или идентификатор встречи недействительны", ["text=/meeting link is invalid|invalid meeting id|meeting ID is not valid/i"]),
    ("требуется вход в учётную запись Zoom", ZOOM_AUTH_SELECTORS),
    ("требуется регистрация", ZOOM_REGISTRATION_SELECTORS),
    ("есть проверка CAPTCHA", ZOOM_CAPTCHA_SELECTORS),
    ("показаны условия использования, требующие согласия", ["button:has-text('I Agree')"]),
    ("браузер не поддерживается", ["text=/browser is not supported|unsupported browser/i"]),
    ("неверный код доступа", ZOOM_INVALID_PASSCODE_SELECTORS),
]
ZOOM_MESSAGE_SELECTORS = [
    "[role='alert']", "[aria-live='assertive']", "[aria-live='polite']",
    ".zm-modal", ".zm-modal__content", ".error-message", ".alert",
    ".meeting-info-container", ".waiting-room-content",
]
DIAGNOSTICS_DIR = Path(__file__).resolve().parent / "diagnostics" / "screenshots"


class ZoomJoinError(RuntimeError):
    """A Zoom refusal with a stable code and non-sensitive user-facing message."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _web_client_url(url: str) -> str | None:
    """Return the Zoom web client address for a standard /j/<id> invitation."""
    parsed = urlsplit(url)
    match = re.fullmatch(r"/j/(\d{9,12})/?", parsed.path)
    if match is None:
        return None
    host = (parsed.hostname or "").lower().rstrip(".")
    if host.endswith("zoomgov.com"):
        return urlunsplit(("https", parsed.netloc, f"/wc/join/{match.group(1)}", parsed.query, ""))
    return urlunsplit(("https", "app.zoom.us", f"/wc/{match.group(1)}/join", parsed.query, ""))


def _safe_url(value: str) -> str:
    """Return a log-safe URL without query strings, fragments or meeting IDs."""
    try:
        parsed = urlsplit(str(value))
        host = (parsed.hostname or "").lower()
        if not parsed.scheme or not host:
            return "<unavailable-url>"
        path = re.sub(r"\d{8,}", "<id>", parsed.path)
        path = re.sub(r"(?i)(/wc/)[^/]+(/join)", r"\1<meeting-id>\2", path)
        return f"{parsed.scheme}://{host}{path}"
    except Exception:
        return "<unavailable-url>"


def _redact_text(value: object, limit: int = 260) -> str:
    text = str(value or "").replace("\r", " ").replace("\n", " ").strip()
    text = re.sub(r"https?://[^\s<>\"']+", lambda match: _safe_url(match.group(0)), text)
    text = re.sub(r"(?i)\b(passcode|password|pwd)(\s*[:=]\s*)\S+", r"\1\2<redacted>", text)
    text = re.sub(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b", "<email>", text)
    text = re.sub(r"(?<!\w)\d(?:[\d -]{7,}\d)(?!\w)", "<id>", text)
    return text[:limit]


def _find_first_visible(page: Any, selectors: list[str]) -> tuple[Any, str, str] | None:
    scopes: list[tuple[str, Any]] = [("page", page)]
    try:
        main_frame = getattr(page, "main_frame", None)
        scopes.extend(
            ("frame:" + _safe_url(getattr(frame, "url", "")), frame)
            for frame in page.frames if frame is not main_frame
        )
    except Exception:
        pass
    for scope_name, scope in scopes:
        for selector in selectors:
            try:
                locator = scope.locator(selector).first
                if locator.count() and locator.is_visible():
                    return locator, selector, scope_name
            except Exception:
                continue
    return None


def _first_visible(page: Any, selectors: list[str]) -> Any | None:
    found = _find_first_visible(page, selectors)
    return found[0] if found else None


def _locator_details(locator: Any) -> str:
    try:
        info = locator.evaluate("""el => ({
            tag: (el.tagName || '').toLowerCase(),
            type: el.getAttribute('type') || '',
            id: el.id || '',
            name: el.getAttribute('name') || '',
            role: el.getAttribute('role') || '',
            aria: el.getAttribute('aria-label') || '',
            title: el.getAttribute('title') || '',
            text: (el.innerText || el.getAttribute('aria-label') || '').trim().slice(0, 160)
        })""")
        return _redact_text(json.dumps(info, ensure_ascii=False), 360)
    except Exception:
        return "element details unavailable"


def _log_dom_snapshot(context: Any, reason: str) -> None:
    try:
        pages = list(context.pages)
    except Exception:
        pages = []
    logger.info("DOM snapshot (%s): %d вкладок.", reason, len(pages))
    for page_index, page in enumerate(pages, start=1):
        logger.info("DOM page %d URL=%s", page_index, _safe_url(getattr(page, "url", "")))
        try:
            scopes = [("page", page)] + [
                ("frame:" + _safe_url(getattr(frame, "url", "")), frame)
                for frame in page.frames if frame is not page.main_frame
            ]
        except Exception:
            scopes = [("page", page)]
        for scope_name, scope in scopes:
            diagnostic_selectors = list(dict.fromkeys(
                ZOOM_MESSAGE_SELECTORS
                + ZOOM_WAITING_ROOM_SELECTORS
                + ZOOM_INVALID_PASSCODE_SELECTORS
                + ZOOM_CAPTCHA_SELECTORS
                + ZOOM_AUTH_SELECTORS
                + ZOOM_REGISTRATION_SELECTORS
            ))
            for selector in diagnostic_selectors:
                try:
                    elements = scope.locator(selector)
                    for index in range(min(elements.count(), 4)):
                        item = elements.nth(index)
                        if item.is_visible():
                            logger.info(
                                "DOM notification page=%d scope=%s selector=%s details=%s",
                                page_index, scope_name, selector, _locator_details(item),
                            )
                except Exception:
                    continue


def _record_browser_event(diagnostics: dict[str, Any], kind: str, **fields: object) -> None:
    """Keep a bounded, redacted event trail for one browser attempt."""
    try:
        events = diagnostics.setdefault("events", [])
        if len(events) < 300:
            events.append({"at": round(time.time(), 3), "kind": kind, **fields})
    except Exception:
        # Diagnostics must never affect the join operation.
        return


def _record_refusal(diagnostics: dict[str, Any], code: str, message: str) -> None:
    _record_browser_event(
        diagnostics,
        "refusal",
        code=code,
        message=_redact_text(message, 240),
    )


def _capture_diagnostics(
    context: Any, reason: str, diagnostics: dict[str, Any] | None = None
) -> list[str]:
    saved: list[str] = []
    try:
        DIAGNOSTICS_DIR.mkdir(parents=True, exist_ok=True)
        pages = list(context.pages)
    except Exception as exc:
        logger.warning("Не удалось подготовить диагностику Chromium (%s).", type(exc).__name__)
        return saved
    attempt_id = str((diagnostics or {}).get("attempt_id") or uuid.uuid4().hex[:12])
    for index, page in enumerate(pages, start=1):
        try:
            path = DIAGNOSTICS_DIR / f"zoom-{attempt_id}-page-{index}.png"
            page.screenshot(
                path=str(path), full_page=True, animations="disabled", timeout=12000,
                mask=[page.locator("input"), page.locator("textarea")],
            )
            saved.append(str(path))
            logger.error("Диагностический скриншот (%s, попытка %s): %s", reason, attempt_id, path)
        except Exception as exc:
            logger.warning("Не удалось сохранить скриншот вкладки %d (%s).", index, type(exc).__name__)
    if diagnostics is not None:
        diagnostics["screenshots"] = saved
    return saved


def _diagnose_browser_failure(
    context: Any, stage: str, exc_type: Any, diagnostics: dict[str, Any] | None = None
) -> None:
    """Persist failure context best-effort without replacing the join exception."""
    attempt_id = str((diagnostics or {}).get("attempt_id") or uuid.uuid4().hex[:12])
    try:
        _record_browser_event(
            diagnostics if diagnostics is not None else {},
            "attempt_failure",
            stage=_redact_text(stage, 100),
            exception_type=getattr(exc_type, "__name__", "none"),
        )
        _log_dom_snapshot(context, "failure at " + stage)
        screenshots = _capture_diagnostics(context, "failure at " + stage, diagnostics)
        try:
            pages = [
                {"index": index, "url": _safe_url(getattr(page, "url", ""))}
                for index, page in enumerate(context.pages, start=1)
            ]
        except Exception:
            pages = []
        payload = {
            "attempt_id": attempt_id,
            "stage": _redact_text(stage, 100),
            "exception_type": getattr(exc_type, "__name__", "none"),
            "pages": pages,
            "events": list((diagnostics or {}).get("events", [])),
            "screenshots": screenshots,
        }
        report_dir = DIAGNOSTICS_DIR.parent / "attempts"
        report_dir.mkdir(parents=True, exist_ok=True)
        report_path = report_dir / f"zoom-{attempt_id}.json"
        report_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        logger.error("Диагностика попытки %s сохранена: %s", attempt_id, report_path)
    except Exception as exc:
        logger.warning("Не удалось собрать диагностику браузера (%s); исходная ошибка сохранена.", type(exc).__name__)


def _attach_browser_diagnostics(
    context: Any, diagnostics: dict[str, Any] | None = None
) -> None:
    diagnostics = diagnostics if diagnostics is not None else {"attempt_id": uuid.uuid4().hex[:12], "events": []}
    attached: set[int] = set()

    def attach_page(page: Any) -> None:
        if id(page) in attached:
            return
        attached.add(id(page))
        page_url = _safe_url(getattr(page, "url", ""))
        _record_browser_event(diagnostics, "page_opened", url=page_url)
        logger.info("Chromium: открыта вкладка URL=%s", page_url)

        def on_navigate(frame: Any) -> None:
            kind = "main-frame" if getattr(frame, "parent_frame", None) is None else "child-frame"
            _record_browser_event(
                diagnostics, "navigation", frame=kind,
                name=_redact_text(getattr(frame, "name", ""), 80),
                url=_safe_url(getattr(frame, "url", "")),
            )
            logger.info(
                "Chromium navigation frame=%s name=%s URL=%s",
                kind, _redact_text(getattr(frame, "name", ""), 80),
                _safe_url(getattr(frame, "url", "")),
            )

        def on_domcontentloaded() -> None:
            _record_browser_event(diagnostics, "domcontentloaded", url=_safe_url(page.url))
            logger.info("Chromium document status=domcontentloaded URL=%s", _safe_url(page.url))

        def on_load() -> None:
            _record_browser_event(diagnostics, "load", url=_safe_url(page.url))
            logger.info("Chromium document status=load URL=%s", _safe_url(page.url))

        def on_console(message: Any) -> None:
            level = getattr(message, "type", "log")
            safe_message = _redact_text(getattr(message, "text", ""), 220)
            if level == "error":
                try:
                    location = getattr(message, "location", {}) or {}
                    location_url = _safe_url(location.get("url", ""))
                except Exception:
                    location_url = ""
                _record_browser_event(diagnostics, "console_error", message=safe_message, url=location_url)
                logger.warning("Chromium console error: %s", safe_message)
            else:
                logger.debug("Chromium console %s: %s", level, safe_message)

        def on_request_failed(request: Any) -> None:
            failure = getattr(request, "failure", None)
            method = str(getattr(request, "method", "?"))
            url = _safe_url(getattr(request, "url", ""))
            error = _redact_text(failure or "unknown", 120)
            _record_browser_event(diagnostics, "request_failed", method=method, url=url, error=error)
            logger.warning("Chromium network failure method=%s URL=%s error=%s", method, url, error)

        def on_response(response: Any) -> None:
            try:
                status = int(response.status)
                if status >= 400:
                    url = _safe_url(response.url)
                    _record_browser_event(diagnostics, "http_failure", status=status, url=url)
                    logger.warning("Chromium HTTP response=%d URL=%s", status, url)
            except Exception:
                pass

        def on_page_error(error: Any) -> None:
            message = _redact_text(error, 220)
            _record_browser_event(diagnostics, "page_error", message=message, url=_safe_url(getattr(page, "url", "")))
            logger.warning("Chromium page error: %s", message)

        def on_dialog(dialog: Any) -> None:
            try:
                logger.warning(
                    "Chromium JavaScript dialog type=%s text=%s; закрываю безопасным отказом.",
                    dialog.type, _redact_text(dialog.message, 180),
                )
                dialog.dismiss()
            except Exception as exc:
                logger.warning("Не удалось закрыть JavaScript dialog (%s).", type(exc).__name__)

        page.on("framenavigated", on_navigate)
        page.on("domcontentloaded", on_domcontentloaded)
        page.on("load", on_load)
        page.on("close", lambda: logger.info("Chromium tab closed URL=%s", _safe_url(getattr(page, "url", ""))))
        page.on("console", on_console)
        page.on("pageerror", on_page_error)
        page.on("requestfailed", on_request_failed)
        page.on("response", on_response)
        page.on("dialog", on_dialog)
        page.on("popup", attach_page)
        page.on("frameattached", lambda frame: logger.debug(
            "Chromium frame attached name=%s URL=%s",
            _redact_text(getattr(frame, "name", ""), 80), _safe_url(getattr(frame, "url", "")),
        ))

    context.on("page", attach_page)
    for existing_page in list(context.pages):
        attach_page(existing_page)

def _context_visible(context: Any, selectors: list[str]) -> tuple[Any, Any] | None:
    try:
        pages = list(context.pages)
    except Exception:
        pages = []
    for page in reversed(pages):
        found = _find_first_visible(page, selectors)
        if found:
            return page, found[0]
    return None


def _is_sign_in_url(url: str) -> bool:
    try:
        parsed = urlsplit(url)
        host = (parsed.hostname or "").lower()
        on_zoom = any(
            host == domain or host.endswith("." + domain)
            for domain in ("zoom.us", "zoom.com", "zoomgov.com")
        )
        return on_zoom and parsed.path.lower().startswith(("/signin", "/wc/signin", "/login"))
    except ValueError:
        return False


def _classify_zoom_state(context: Any) -> tuple[str, Any | None, Any | None]:
    """Classify admission using positive and negative evidence.

    Refusals and waiting-room status take precedence. A visible Join control
    explicitly rejects admission. Participants/Chat are weak toolbar markers
    and are never positive evidence by themselves.
    """
    for state, message, selectors in ZOOM_BLOCKERS:
        found = _context_visible(context, selectors)
        if found:
            return state, found[0], found[1]

    if any(
        _is_sign_in_url(getattr(page, "url", ""))
        for page in getattr(context, "pages", [])
    ):
        page = context.pages[-1]
        return "sign_in_required", page, None

    checks = [
        ("invalid_passcode", ZOOM_INVALID_PASSCODE_SELECTORS),
        ("captcha", ZOOM_CAPTCHA_SELECTORS),
        ("authentication_required", ZOOM_AUTH_SELECTORS),
        ("registration_required", ZOOM_REGISTRATION_SELECTORS),
        ("passcode", ZOOM_PASSCODE_SELECTORS),
        ("media_prompt", ZOOM_NO_MEDIA_SELECTORS),
        ("waiting_room", ZOOM_WAITING_ROOM_SELECTORS),
    ]
    for state, selectors in checks:
        found = _context_visible(context, selectors)
        if found:
            # Normalize the broader legacy auth selector into the stable blocker code.
            normalized_state = "sign_in_required" if state == "authentication_required" else state
            return normalized_state, found[0], found[1]

    join_control = _context_visible(context, ZOOM_JOIN_BUTTON_SELECTORS)
    if join_control:
        return "preview_join", join_control[0], join_control[1]

    leave_control = _context_visible(context, ZOOM_LEAVE_SELECTORS)
    media_control = _context_visible(context, ZOOM_MEDIA_CONTROL_SELECTORS)
    name_field = _context_visible(context, ZOOM_NAME_SELECTORS)
    if leave_control and media_control and not name_field:
        return "joined", leave_control[0], leave_control[1]

    if _context_visible(context, ZOOM_NON_EVIDENCE_TOOLBAR_SELECTORS):
        return "preview_toolbar", None, None
    if leave_control or media_control or name_field:
        return "preview_or_transition", None, None
    return "unknown", None, None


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
    found = _find_first_visible(page, selectors)
    if found is None:
        return False
    locator, selector, scope = found
    logger.info("DOM click: selector=%s scope=%s element=%s", selector, scope, _locator_details(locator))
    try:
        locator.click(timeout=timeout_ms)
        logger.info("DOM click completed: selector=%s", selector)
        return True
    except Exception as exc:
        logger.warning("DOM click failed: selector=%s error=%s", selector, type(exc).__name__)
        return False


def _fill_first(page: Any, selectors: list[str], value: str) -> bool:
    found = _find_first_visible(page, selectors)
    if found is None:
        return False
    locator, selector, scope = found
    logger.info("DOM fill: selector=%s scope=%s element=%s value=<redacted>", selector, scope, _locator_details(locator))
    try:
        locator.fill(value, timeout=5000)
        logger.info("DOM fill completed: selector=%s", selector)
        return True
    except Exception as exc:
        logger.warning("DOM fill failed: selector=%s error=%s", selector, type(exc).__name__)
        return False


def _dismiss_media_prompt(context: Any) -> None:
    """Close the camera/microphone dialog of the web client if it is shown."""
    page, _locator = _wait_for_visible(context, ZOOM_NO_MEDIA_SELECTORS, timeout_ms=0)
    if page is not None and _click_first(page, ZOOM_NO_MEDIA_SELECTORS, timeout_ms=2000):
        logger.info("Закрыт запрос камеры и микрофона: вход без них.")


def _click_join(
    context: Any, page: Any, display_name: str = "", timeout_s: float = 15
) -> bool:
    """Click Join, restoring a cleared name field after Zoom re-renders the form."""
    deadline = time.monotonic() + timeout_s
    while True:
        _dismiss_media_prompt(context)
        if display_name:
            name = _first_visible(page, ZOOM_NAME_SELECTORS)
            if name is not None:
                try:
                    if not name.input_value(timeout=1000):
                        name.fill(display_name, timeout=1000)
                except Exception:
                    pass
        if _click_first(page, ZOOM_JOIN_BUTTON_SELECTORS, timeout_ms=1000):
            return True
        if time.monotonic() >= deadline:
            return False
        page.wait_for_timeout(250)


def _log_page_problems(context: Any) -> None:
    for label, selectors in ZOOM_PAGE_PROBLEMS:
        if _context_visible(context, selectors):
            logger.error("Обнаружено на странице Zoom: %s.", label)
    _log_dom_snapshot(context, "page problem inspection")


def _wait_for_join_outcome(
    context: Any,
    meeting: dict[str, Any],
    end_timestamp: float,
    *,
    headless: bool,
    diagnostics: dict[str, Any],
) -> bool:
    """Return True only after meeting controls appear. Waiting room is not admission."""
    deadline = time.monotonic() + STATE_TIMEOUT_S
    last_state = ""
    waiting_room_seen = False
    captcha_seen = False
    passcode_attempts = 0
    form_retry_at = time.monotonic() + 8

    while True:
        state, page, locator = _classify_zoom_state(context)
        now = time.monotonic()
        if state != last_state:
            logger.info("Состояние Zoom изменилось: %s.", state)
            _record_browser_event(diagnostics, "admission_state", state=state)
            _log_dom_snapshot(context, "state=" + state)
            last_state = state

        if state in {code for code, _message, _selectors in ZOOM_BLOCKERS}:
            labels = {code: message for code, message, _selectors in ZOOM_BLOCKERS}
            message = labels[state]
            logger.error("Отказ Zoom (%s): %s", state, message)
            _record_refusal(diagnostics, state, message)
            raise ZoomJoinError(state, message)

        if state == "captcha":
            if not captcha_seen:
                captcha_seen = True
                logger.warning("Обнаружена видимая CAPTCHA. Автоматический обход не выполняется.")
                _capture_diagnostics(context, "captcha", diagnostics)
            if headless:
                message = "Zoom запросил CAPTCHA. Для ручного прохождения требуется видимое окно Chromium."
                _record_refusal(diagnostics, "captcha_requires_visible_browser", message)
                raise ZoomJoinError("captcha_requires_visible_browser", message)
            if time.time() >= end_timestamp:
                message = "CAPTCHA не была пройдена до окончания времени встречи."
                logger.error(message)
                _record_refusal(diagnostics, "captcha_not_completed", message)
                return False
            for candidate in reversed(list(context.pages)):
                try:
                    candidate.wait_for_timeout(1000)
                except Exception:
                    time.sleep(1)
            continue
        captcha_seen = False

        if state == "media_prompt":
            logger.info("Zoom запросил продолжение без камеры и микрофона.")
            _dismiss_media_prompt(context)
            continue

        if state == "passcode":
            if not meeting.get("passcode"):
                message = "Zoom запросил код доступа после нажатия Join, но код не задан в настройках встречи."
                logger.error(message)
                _capture_diagnostics(context, "passcode-required", diagnostics)
                _record_refusal(diagnostics, "passcode_required", message)
                raise ZoomJoinError("passcode_required", message)
            if passcode_attempts >= 2:
                message = "Zoom повторно показывает поле кода доступа после отправки. Проверьте код доступа."
                logger.error(message)
                _capture_diagnostics(context, "passcode-repeated", diagnostics)
                _record_refusal(diagnostics, "passcode_repeated", message)
                raise ZoomJoinError("passcode_repeated", message)
            logger.info("После нажатия Join обнаружено отдельное поле кода доступа.")
            if not _fill_first(page, ZOOM_PASSCODE_SELECTORS, meeting["passcode"]):
                raise RuntimeError("Не удалось заполнить появившееся поле кода доступа.")
            if not _click_join(context, page, str(meeting.get("display_name", "")), timeout_s=10):
                raise RuntimeError("Не удалось отправить отдельный код доступа.")
            passcode_attempts += 1
            logger.info("Отдельный код доступа отправлен (попытка %d).", passcode_attempts)
            last_state = "passcode-submitted"
            continue

        if state == "waiting_room":
            if not waiting_room_seen:
                waiting_room_seen = True
                logger.warning(
                    "Zoom поместил участника в комнату ожидания. Это НЕ подтверждение входа; ожидание допуска организатором."
                )
                _capture_diagnostics(context, "waiting-room", diagnostics)
            if time.time() >= end_timestamp:
                message = "Сессия завершилась, пока участник оставался в комнате ожидания; организатор не допустил его в конференцию."
                logger.error(message)
                _record_refusal(diagnostics, "waiting_room_not_admitted", message)
                return False
            for candidate in reversed(list(context.pages)):
                try:
                    candidate.wait_for_timeout(1000)
                except Exception:
                    time.sleep(1)
            continue

        if state == "joined":
            logger.info(
                "Подтверждено реальное подключение: одновременно видны Leave и элемент управления аудио/видео; кнопка Join отсутствует."
            )
            return True

        if now >= deadline:
            _log_dom_snapshot(context, "join state timeout")
            _capture_diagnostics(context, "join-state-timeout", diagnostics)
            message = "После нажатия Join не подтверждено подключение: экран предварительного входа не считается конференцией."
            _record_refusal(diagnostics, "admission_timeout", message)
            raise ZoomJoinError("admission_timeout", message)

        if now >= form_retry_at:
            current_page = page
            if current_page is None:
                try:
                    current_page = list(context.pages)[-1]
                except Exception:
                    current_page = None
            if current_page is not None and _first_visible(current_page, ZOOM_NAME_SELECTORS):
                logger.warning("Форма имени осталась после Join; повторно проверяю доступность кнопки.")
                if _click_join(context, current_page, str(meeting.get("display_name", "")), timeout_s=3):
                    form_retry_at = now + 8
                else:
                    form_retry_at = now + 3600

        try:
            candidates = list(context.pages)
        except Exception:
            candidates = []
        for candidate in reversed(candidates):
            try:
                candidate.wait_for_timeout(500)
            except Exception:
                time.sleep(0.5)


def _close_quietly(resource: Any, failure_message: str) -> None:
    try:
        resource.close()
    except Exception as exc:
        logger.error(failure_message, type(exc).__name__)


def default_profile_dir() -> Path:
    """Return the private per-user browser profile directory used for Zoom sign-in."""
    override = os.environ.get("ZOOM_PROFILE_DIR")
    if override:
        return Path(override).expanduser()
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        return Path(local_app_data) / "ZoomAttendance" / "browser-profile"
    return Path.home() / ".local" / "share" / "zoom-attendance" / "browser-profile"


def _open_context(
    playwright: Any, cleanup: ExitStack, *, headless: bool, profile_dir: Path | None
) -> Any:
    """Launch Chromium or a persistent installed-browser profile."""
    args = ["--disable-dev-shm-usage"]
    if profile_dir is None:
        browser = playwright.chromium.launch(
            headless=headless, args=["--no-sandbox", *args]
        )
        cleanup.callback(_close_quietly, browser, "Не удалось закрыть браузер (%s).")
        context = browser.new_context(permissions=[])
    else:
        context = None
        last_error: Exception | None = None
        for channel in BROWSER_CHANNELS:
            folder = Path(profile_dir) / (channel or "chromium")
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            try:
                context = playwright.chromium.launch_persistent_context(
                    str(folder),
                    channel=channel,
                    headless=headless,
                    args=args,
                    permissions=[],
                    chromium_sandbox=sys.platform in ("win32", "darwin"),
                )
                logger.info("Браузер для локального входа: %s.", channel or "Chromium Playwright")
                break
            except Exception as exc:
                last_error = exc
                missing_browser = channel is not None and (
                    f"Chromium distribution '{channel}' is not" in str(exc)
                    or "Executable doesn't exist" in str(exc)
                )
                if missing_browser:
                    continue
                # Do not silently switch to a different profile after a lock/error.
                break
        if context is None:
            raise RuntimeError(
                "Не удалось открыть сохранённый профиль браузера. Закройте его окна и повторите."
            ) from last_error
    cleanup.callback(_close_quietly, context, "Не удалось закрыть контекст браузера (%s).")
    return context


def sign_in(profile_dir: Path | None = None, *, timeout_s: float = 600) -> None:
    """Open Zoom's own sign-in page in the persistent local profile."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        raise RuntimeError("Browser dependency is unavailable.") from None

    with sync_playwright() as playwright, ExitStack() as cleanup:
        context = _open_context(
            playwright, cleanup, headless=False, profile_dir=profile_dir or default_profile_dir()
        )
        page = context.pages[0] if context.pages else context.new_page()
        page.goto(ZOOM_SIGN_IN_URL, wait_until="domcontentloaded", timeout=60000)
        logger.info("Открыто окно входа в Zoom. Введите пароль только на странице Zoom.")
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            try:
                pages = list(context.pages)
                if not pages:
                    break
                pages[-1].wait_for_timeout(500)
            except Exception:
                break
    logger.info("Окно входа в Zoom закрыто.")


def _scheduled_datetime(config: dict[str, Any], meeting: dict[str, Any], now: datetime) -> datetime:
    zone = ZoneInfo(config["timezone"])
    current = _localize(now, zone)
    candidates = _scheduled_occurrences(config, meeting, current)
    if not candidates:
        raise ConfigError("No scheduled occurrence is available.")
    # The initial schedule check may happen before browser setup finishes.
    # Keep the occurrence selected by that check even if setup crosses the grace boundary.
    return min(candidates, key=lambda scheduled: abs(current.timestamp() - scheduled.timestamp()))


def join_meeting(
    config: dict[str, Any],
    meeting_index: int,
    *,
    manual: bool = False,
    headless: bool = True,
    profile_dir: Path | None = None,
) -> bool:
    if not 0 <= meeting_index < len(config["meetings"]):
        raise ConfigError("Configuration is invalid.")

    meeting = config["meetings"][meeting_index]
    if manual:
        # A manual join is allowed on any day, so it must not depend on the schedule.
        end_timestamp = time.time() + meeting["duration_min"] * 60
    else:
        now = datetime.now(ZoneInfo(config["timezone"]))
        scheduled = _scheduled_datetime(config, meeting, now)
        end_timestamp = (scheduled + timedelta(minutes=meeting["duration_min"])).timestamp()

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        raise RuntimeError("Browser dependency is unavailable.") from None

    stage = "starting Playwright"
    diagnostics: dict[str, Any] = {"attempt_id": uuid.uuid4().hex[:12], "events": [], "screenshots": []}
    logger.info("Начало браузерной сессии; идентификатор попытки %s.", diagnostics["attempt_id"])

    try:
        with sync_playwright() as playwright, ExitStack() as cleanup:
            stage = "launching Chromium"
            logger.info("Запуск браузера (%s).", "скрытый режим" if headless else "видимое окно")
            context = _open_context(playwright, cleanup, headless=headless, profile_dir=profile_dir)
            logger.info("Браузер запущен.")

            stage = "creating browser context"
            cleanup.push(
                lambda exc_type, *_: _diagnose_browser_failure(context, stage, exc_type, diagnostics)
                if exc_type else None
            )
            page = context.pages[0] if context.pages else context.new_page()
            _attach_browser_diagnostics(context, diagnostics)
            logger.info("Контекст браузера создан; разрешения камеры и микрофона отключены.")

            stage = "opening meeting page"
            page.goto(meeting["zoom_url"], wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(500)
            logger.info("Страница встречи загружена.")

            if _dismiss_zoom_app_prompt(context):
                logger.info("Закрыто предложение открыть приложение Zoom.")

            stage = "finding Zoom browser-join link or display-name form"
            entry_page, _entry_locator = _wait_for_visible(
                context,
                ZOOM_NAME_SELECTORS + ZOOM_BROWSER_JOIN_SELECTORS,
                timeout_ms=ENTRY_TIMEOUT_MS,
            )
            if entry_page is None and _dismiss_zoom_app_prompt(context):
                logger.info("Закрыто предложение открыть приложение Zoom.")
                entry_page, _entry_locator = _wait_for_visible(
                    context,
                    ZOOM_NAME_SELECTORS + ZOOM_BROWSER_JOIN_SELECTORS,
                    timeout_ms=ENTRY_TIMEOUT_MS,
                )

            if entry_page is None:
                # Zoom may reveal the browser link only after "Launch Meeting" is clicked.
                launch_page, _launch_locator = _wait_for_visible(context, ZOOM_LAUNCH_SELECTORS, timeout_ms=0)
                if launch_page is not None and _click_first(launch_page, ZOOM_LAUNCH_SELECTORS):
                    logger.info("Нажата кнопка «Launch Meeting».")
                    _dismiss_zoom_app_prompt(context)
                    entry_page, _entry_locator = _wait_for_visible(
                        context,
                        ZOOM_NAME_SELECTORS + ZOOM_BROWSER_JOIN_SELECTORS,
                        timeout_ms=ENTRY_TIMEOUT_MS,
                    )

            web_client_url = _web_client_url(meeting["zoom_url"])
            if entry_page is None and web_client_url is not None:
                stage = "opening Zoom web client directly"
                logger.info("Ссылка входа через браузер не появилась; открывается веб-клиент Zoom напрямую.")
                page.goto(web_client_url, wait_until="domcontentloaded", timeout=60000)
                entry_page, _entry_locator = _wait_for_visible(
                    context,
                    ZOOM_NAME_SELECTORS + ZOOM_BROWSER_JOIN_SELECTORS,
                    timeout_ms=30000,
                )

            if entry_page is None:
                logger.error("Не найдена форма входа через браузер; проверьте настройки встречи и разрешение входа через браузер.")
                raise RuntimeError("Zoom browser joining is unavailable.")

            if _first_visible(entry_page, ZOOM_NAME_SELECTORS) is not None:
                name_page = entry_page
                logger.info("Форма имени участника уже доступна.")
            else:
                stage = "opening browser join form"
                browser_join_clicked = _click_first(entry_page, ZOOM_BROWSER_JOIN_SELECTORS)
                if not browser_join_clicked and _dismiss_zoom_app_prompt(context):
                    logger.info("Закрыто предложение открыть приложение Zoom.")
                    join_page, _join_locator = _wait_for_visible(
                        context,
                        ZOOM_BROWSER_JOIN_SELECTORS,
                        timeout_ms=15000,
                    )
                    if join_page is not None:
                        browser_join_clicked = _click_first(join_page, ZOOM_BROWSER_JOIN_SELECTORS)
                if not browser_join_clicked:
                    raise RuntimeError("Zoom browser-join link could not be opened.")
                logger.info("Ссылка входа через браузер нажата.")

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
            logger.info("Поле имени участника заполнено.")

            stage = "finding and filling passcode field"
            if meeting["passcode"]:
                initial_passcode = _context_visible(context, ZOOM_PASSCODE_SELECTORS)
                if initial_passcode:
                    passcode_page, _passcode_locator = initial_passcode
                    if not _fill_first(passcode_page, ZOOM_PASSCODE_SELECTORS, meeting["passcode"]):
                        raise RuntimeError("Не удалось заполнить начальное поле кода доступа.")
                    logger.info("Код доступа заполнен в форме предварительного входа.")

            stage = "submitting join form"
            if not _click_join(context, name_page, str(meeting.get("display_name", ""))):
                raise RuntimeError("Zoom join button could not be clicked.")
            logger.info("Кнопка входа нажата; ожидаю подтверждение состояния Zoom.")

            stage = "waiting for actual meeting admission"
            joined = _wait_for_join_outcome(
                context, meeting, end_timestamp, headless=headless, diagnostics=diagnostics
            )
            if not joined:
                logger.warning("Автоматическая сессия завершилась без подтверждённого допуска в конференцию.")
                _diagnose_browser_failure(context, "admission not confirmed", None, diagnostics)
                return False

            stage = "keeping confirmed meeting session open"
            logger.info("Сессия активна; контролирую состояние конференции до окончания времени.")
            while time.time() < end_timestamp:
                state, _, _ = _classify_zoom_state(context)
                if state == "waiting_room":
                    logger.warning("Соединение вернулось в комнату ожидания; вход в конференцию больше не подтверждён.")
                    _log_dom_snapshot(context, "returned-to-waiting-room")
                    message = "Во время сессии Zoom вернул участника в комнату ожидания."
                    _record_refusal(diagnostics, "returned_to_waiting_room", message)
                    raise ZoomJoinError("returned_to_waiting_room", message)
                if state == "removed":
                    message = "Организатор удалил участника из конференции."
                    _record_refusal(diagnostics, "removed", message)
                    raise ZoomJoinError("removed", message)
                if state == "meeting_ended":
                    logger.info("Zoom сообщил, что конференция завершена.")
                    break
                blocker_codes = {code for code, _message, _selectors in ZOOM_BLOCKERS}
                if state in blocker_codes:
                    labels = {code: message for code, message, _selectors in ZOOM_BLOCKERS}
                    _record_refusal(diagnostics, state, labels[state])
                    raise ZoomJoinError(state, labels[state])
                try:
                    page.wait_for_timeout(2000)
                except Exception:
                    time.sleep(2)
            logger.info("Сессия завершена по расписанию.")
            return True

    except Exception as exc:
        # Log only a fixed stage label and exception class. Never print exception text,
        # page content, URLs, meeting IDs, names, or passcodes.
        network_error = re.search(r"net::ERR_[A-Z_]+", str(exc))
        if network_error:
            logger.error("Код сетевой ошибки браузера: %s.", network_error.group(0))
        logger.error("Ошибка на этапе «%s» (%s).\n%s", stage, type(exc).__name__, "".join(traceback.format_tb(exc.__traceback__)))
        raise


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Join a configured Zoom meeting on schedule.")
    parser.add_argument("--check", action="store_true", help="Check whether a meeting is due.")
    parser.add_argument("--config", help="Optional local configuration file (never commit it).")
    parser.add_argument("--run-now", action="store_true", help="Run the selected meeting immediately.")
    parser.add_argument("--meeting-index", type=int, default=0, help="Zero-based meeting index for --run-now.")
    parser.add_argument("--visible", action="store_true", help="Open a visible browser window with a saved Zoom profile.")
    args = parser.parse_args(argv)

    try:
        config = load_config(args.config)
        if args.run_now:
            if not 0 <= args.meeting_index < len(config["meetings"]):
                raise ConfigError("Meeting selection is invalid.")
            logger.info("Ручной запуск встречи №%d.", args.meeting_index + 1)
            if not join_meeting(config, args.meeting_index, manual=True, headless=not args.visible,
                                profile_dir=default_profile_dir() if args.visible else None):
                logger.error("Встреча не была подтверждена как подключённая; участник не допущен.")
                return 3
            return 0
        if args.check:
            due = due_meeting_indices(config)
            if len(due) > 1:
                raise ConfigError("More than one meeting is due at the same time.")
            logger.info("Проверка расписания завершена: %s.", "найдена встреча" if due else "встреч сейчас нет")
            _write_check_output(bool(due), due[0] if due else None)
            return 0

        raw_index = os.environ.get("ZOOM_MEETING_INDEX", "")
        if not raw_index.isdigit():
            raise ConfigError("Configuration is invalid.")
        if not join_meeting(config, int(raw_index)):
            logger.error("Встреча не была подтверждена как подключённая; участник не допущен.")
            return 3
        return 0
    except ZoomJoinError as exc:
        logger.error("Не удалось подключиться (%s): %s", exc.code, exc)
        if os.environ.get("GITHUB_ACTIONS") == "true":
            annotation = str(exc).replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
            print(f"::error title=Zoom join::{annotation}")
        return 1
    except ConfigError as exc:
        logger.error("Конфигурация недоступна или некорректна: %s", str(exc))
        return 2
    except Exception as exc:
        logger.error("Выполнение завершилось ошибкой (%s). Чувствительные подробности скрыты.", type(exc).__name__)
        return 1


if __name__ == "__main__":
    from app_logging import configure_logging
    configure_logging()
    logger.info("Запуск Zoom Attendance.")
    try:
        raise SystemExit(main())
    finally:
        logger.info("Завершение процесса Zoom Attendance.")
