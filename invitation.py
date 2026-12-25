"""Recognise and read the text of a standard (English) Zoom meeting invitation.

Error and warning messages are shown in the local panel. They never repeat the
pasted text, because it contains the meeting link and passcode.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from datetime import datetime
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError, available_timezones

from bot import ConfigError, _validate_zoom_url

MAX_INVITATION_CHARS = 10_000
MONTHS = {
    name: number
    for number, name in enumerate(
        ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"),
        start=1,
    )
}
TIMEZONE_ALIASES = {
    "kiev": "Europe/Kyiv",
    "utc": "UTC",
    "universal time utc": "UTC",
    "eastern time (us and canada)": "America/New_York",
    "central time (us and canada)": "America/Chicago",
    "mountain time (us and canada)": "America/Denver",
    "pacific time (us and canada)": "America/Los_Angeles",
}
CITY_REGIONS = ("Africa", "America", "Asia", "Atlantic", "Australia", "Europe", "Indian", "Pacific")
URL_RE = re.compile(r"https?://[^\s<>\"']+")
JOIN_PATH_RE = re.compile(r"/(?:j|w)/\d+/?|/my/[^/]+/?")
TIME_RE = re.compile(r"([A-Za-z]{3}) (\d{1,2}), (\d{4}),? (\d{1,2}):(\d{2}) ?([AaPp][Mm]) (.+)")
RECURRING_RE = re.compile(
    r"recurring meeting|occurrence\(s\)|^[ \t]*(?:every (?:\d+ )?(?:day|week|month)|daily|weekly|monthly)\b",
    re.IGNORECASE | re.MULTILINE,
)


class InvitationError(ValueError):
    """The text is not a usable Zoom invitation; the message is safe to show."""


@dataclass
class Invitation:
    zoom_url: str
    meeting_id: str = ""
    passcode: str = ""
    topic: str = ""
    start: str = ""
    source_timezone: str = ""
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


def _line(text: str, *labels: str) -> str | None:
    """Return the value of the first "Label: value" line, or None when absent."""
    pattern = r"^[ \t]*(?:%s):[ \t]*(.*?)\s*$" % "|".join(labels)
    match = re.search(pattern, text, re.IGNORECASE | re.MULTILINE)
    return None if match is None else match.group(1)


def _join_url(text: str) -> str:
    urls = [url.rstrip(".,;:)]}") for url in URL_RE.findall(text)]
    found: dict[tuple[str, str], str] = {}
    rejected = registration = False
    for url in urls:
        try:
            parsed = urlsplit(url)
            host = (parsed.hostname or "").lower()
        except ValueError:
            rejected = True
            continue
        if "/register" in parsed.path:
            registration = True
        if not JOIN_PATH_RE.fullmatch(parsed.path):
            continue
        try:
            _validate_zoom_url(url)
        except ConfigError:
            rejected = True
            continue
        found.setdefault((host, parsed.path.rstrip("/")), url)

    if len(found) > 1:
        raise InvitationError("Найдено несколько разных ссылок на встречи. Вставляйте по одному приглашению.")
    if found:
        return next(iter(found.values()))
    if rejected:
        raise InvitationError("Ссылка для входа должна начинаться с https:// и вести на домен Zoom.")
    if registration:
        raise InvitationError("Встреча требует регистрации: такие ссылки не поддерживаются.")
    raise InvitationError("Это не похоже на приглашение Zoom: не найдена ссылка вида https://…zoom.us/j/….")


def _zone_for_label(label: str, moment: datetime) -> ZoneInfo | None:
    """Map a Zoom time zone label to an IANA zone, without guessing."""
    key = label.strip().lower()
    if key in TIMEZONE_ALIASES:
        return ZoneInfo(TIMEZONE_ALIASES[key])
    names = available_timezones()
    exact = [name for name in names if name.lower() == key]
    if exact:
        return ZoneInfo(exact[0])
    city = key.replace(" ", "_")
    zones = [
        ZoneInfo(name)
        for name in sorted(names)
        if name.split("/")[0] in CITY_REGIONS and name.split("/")[-1].lower() == city
    ]
    offsets = {moment.replace(tzinfo=zone).utcoffset() for zone in zones}
    return zones[0] if len(offsets) == 1 else None


def _read_start(text: str, invitation: Invitation, target: ZoneInfo, now: datetime | None) -> None:
    value = _line(text, "Time")
    if RECURRING_RE.search(text):
        invitation.warnings.append("Повторяющаяся встреча: укажите дни недели и время вручную.")
        return
    if not value:
        invitation.warnings.append("Время встречи не найдено: укажите его вручную.")
        return
    match = TIME_RE.fullmatch(value)
    month = MONTHS.get(match.group(1).lower()) if match else None
    if match is None or month is None:
        invitation.warnings.append("Формат строки Time не поддерживается: укажите дату и время вручную.")
        return

    _, day, year, hour, minute, half, label = match.groups()
    try:
        if not 1 <= int(hour) <= 12:
            raise ValueError
        hour_24 = int(hour) % 12 + (12 if half.lower() == "pm" else 0)
        moment = datetime(int(year), month, int(day), hour_24, int(minute))
    except ValueError:
        raise InvitationError("В строке Time указаны несуществующие дата или время.") from None

    source = _zone_for_label(label, moment)
    if source is None:
        invitation.warnings.append("Часовой пояс приглашения не распознан: укажите дату и время вручную.")
        return
    scheduled = moment.replace(tzinfo=source)
    invitation.source_timezone = source.key
    invitation.start = scheduled.astimezone(target).strftime("%Y-%m-%d %H:%M")
    if scheduled < (now or datetime.now(target)):
        invitation.warnings.append(
            "Время встречи уже прошло: по расписанию она не запустится, используйте немедленное подключение."
        )


def parse_invitation(
    text: object, *, target_timezone: str = "Europe/Kyiv", now: datetime | None = None
) -> Invitation:
    """Read link, ID, passcode, topic and start time from invitation text."""
    if not isinstance(text, str) or not text.strip():
        raise InvitationError("Вставьте текст приглашения Zoom.")
    if len(text) > MAX_INVITATION_CHARS:
        raise InvitationError("Текст слишком длинный для приглашения Zoom.")
    try:
        target = ZoneInfo(target_timezone)
    except (ZoneInfoNotFoundError, ValueError, TypeError):
        raise InvitationError("Укажите корректный часовой пояс расписания.") from None

    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = text.translate({0x00A0: " ", 0x202F: " ", 0x200B: None, 0xFEFF: None})
    invitation = Invitation(zoom_url=_join_url(text))

    url_id = re.search(r"/(?:j|w)/(\d+)", urlsplit(invitation.zoom_url).path)
    invitation.meeting_id = url_id.group(1) if url_id else ""
    listed_id = _line(text, "Meeting ID", "Webinar ID")
    if listed_id is not None:
        digits = re.sub(r"[ -]", "", listed_id)
        if not re.fullmatch(r"\d{9,11}", digits):
            raise InvitationError("Идентификатор встречи в приглашении повреждён.")
        if invitation.meeting_id and digits != invitation.meeting_id:
            raise InvitationError("Идентификатор встречи не совпадает со ссылкой. Проверьте приглашение.")
        invitation.meeting_id = digits

    passcode = _line(text, "Passcode", "Password")
    if passcode is not None:
        if not passcode or len(passcode) > 64 or any(ord(char) < 32 for char in passcode):
            raise InvitationError("Код доступа в приглашении пуст или повреждён.")
        invitation.passcode = passcode
    elif "pwd=" not in urlsplit(invitation.zoom_url).query:
        invitation.warnings.append("Код доступа не найден: если встреча защищена, введите его вручную.")

    invitation.topic = (_line(text, "Topic") or "")[:200]
    _read_start(text, invitation, target, now)
    return invitation
