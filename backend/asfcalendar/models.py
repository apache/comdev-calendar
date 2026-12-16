"""Event data model and payload validation.

Times are stored as integer epoch seconds in UTC. The API accepts and returns
ISO 8601 strings; the conversion happens here so the storage layer only ever
deals with plain integers, which keeps range queries simple.
"""

from __future__ import annotations

import dataclasses
import datetime
import re
import zoneinfo
from collections.abc import Mapping
from typing import Any, Final, Literal, get_args

Category = Literal["personal", "project", "foundation"]
Visibility = Literal["public", "private"]
Repeat = Literal["none", "daily", "weekly", "monthly", "monthly_weekday"]

CATEGORIES: Final[tuple[str, ...]] = get_args(Category)
VISIBILITIES: Final[tuple[str, ...]] = get_args(Visibility)
REPEATS: Final[tuple[str, ...]] = get_args(Repeat)
MAX_REPEAT_INTERVAL: Final = 99

MAX_TITLE_LENGTH: Final = 200
MAX_DESCRIPTION_LENGTH: Final = 20000
MAX_LOCATION_LENGTH: Final = 300
MAX_URL_LENGTH: Final = 2048
MAX_TIMEZONE_LENGTH: Final = 64
DEFAULT_TIMEZONE: Final = "UTC"
# 20 years either side of "now" is plenty and keeps obvious nonsense out.
MAX_DURATION_SECONDS: Final = 366 * 24 * 3600

# Projects are LDAP-ish names: lowercase letters, digits, dashes.
PROJECT_RE: Final = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
DAY_SECONDS: Final = 86400


class ValidationError(ValueError):
    """Raised when a client-supplied event payload cannot be used."""

    def __init__(self, message: str, field: str | None = None):
        super().__init__(message)
        self.message = message
        self.field = field


@dataclasses.dataclass(frozen=True, slots=True)
class EventInput:
    """A validated event payload, ready to be stored."""

    title: str
    category: Category
    visibility: Visibility
    start: int
    end: int
    all_day: bool
    description: str = ""
    location: str = ""
    url: str = ""
    project: str | None = None
    # The IANA zone the organiser entered the times in. The times themselves
    # are always stored in UTC; this records what the organiser meant, so the
    # UI can say "15:00 Europe/Berlin" alongside the viewer's own clock.
    timezone: str = DEFAULT_TIMEZONE
    # Simple recurrence: every ``repeat_interval`` days, weeks or months, from
    # ``start``, until ``repeat_until`` (an inclusive limit on when an
    # occurrence may start) or for ever when that is None.
    repeat: Repeat = "none"
    repeat_interval: int = 1
    repeat_until: int | None = None


@dataclasses.dataclass(frozen=True, slots=True)
class Event:
    """An event as it exists in the database."""

    id: int
    shortlink: str
    title: str
    category: Category
    visibility: Visibility
    start: int
    end: int
    all_day: bool
    description: str
    location: str
    url: str
    project: str | None
    timezone: str
    owner: str
    created_at: int
    updated_at: int
    repeat: Repeat = "none"
    repeat_interval: int = 1
    repeat_until: int | None = None
    # Set only on an occurrence expanded from a repeating event: the start and
    # end of the first occurrence, which is what editing the series changes.
    series_start: int | None = None
    series_end: int | None = None
    # Also only on an occurrence: when the series' rule generated it, which is
    # how it is addressed even after it has been moved, and whether somebody
    # has changed it.
    occurrence_start: int | None = None
    modified: bool = False

    @property
    def key(self) -> str:
        """Unique among the events in one listing, occurrences included."""
        return str(self.id) if self.occurrence_start is None else f"{self.id}@{self.occurrence_start}"

    def to_json(self, shortlink_url: str | None = None) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "id": self.id,
            "shortlink": self.shortlink,
            "title": self.title,
            "category": self.category,
            "visibility": self.visibility,
            "start": to_iso(self.start),
            "end": to_iso(self.end),
            "all_day": self.all_day,
            "description": self.description,
            "location": self.location,
            "url": self.url,
            "project": self.project,
            "timezone": self.timezone,
            "owner": self.owner,
            "created_at": to_iso(self.created_at),
            "updated_at": to_iso(self.updated_at),
            "key": self.key,
            "repeat": self.repeat,
            "repeat_interval": self.repeat_interval,
            "repeat_until": None if self.repeat_until is None else to_iso(self.repeat_until),
            "series_start": None if self.series_start is None else to_iso(self.series_start),
            "series_end": None if self.series_end is None else to_iso(self.series_end),
            "occurrence_start": None if self.occurrence_start is None else to_iso(self.occurrence_start),
            "modified": self.modified,
        }
        if shortlink_url is not None:
            payload["shortlink_url"] = shortlink_url
        return payload


@dataclasses.dataclass(frozen=True, slots=True)
class OccurrenceException:
    """What has been changed about one occurrence of a repeating event.

    ``original_start`` is when the series' rule generated the occurrence. A
    field left as None is inherited from the series.
    """

    event_id: int
    original_start: int
    cancelled: bool = False
    title: str | None = None
    start: int | None = None
    end: int | None = None
    description: str | None = None
    location: str | None = None
    url: str | None = None

    @property
    def changes_anything(self) -> bool:
        return self.cancelled or any(
            value is not None for value in (self.title, self.start, self.end, self.description, self.location, self.url)
        )


def to_iso(epoch: int) -> str:
    """Formats epoch seconds as an ISO 8601 UTC timestamp."""
    return datetime.datetime.fromtimestamp(epoch, tz=datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_timestamp(value: Any, field: str, default_zone: str = DEFAULT_TIMEZONE) -> int:
    """Accepts an ISO 8601 string, a date string, or epoch seconds.

    A string carrying no offset is read in ``default_zone``, which is the
    event's own timezone, so that ``{"start": "2026-07-10T15:00:00",
    "timezone": "Europe/Berlin"}`` means what it looks like it means. Anything
    with an explicit offset, or a trailing "Z", is taken at face value.
    """
    if isinstance(value, bool):  # bool is an int subclass; reject it explicitly.
        raise ValidationError(f"'{field}' must be a timestamp", field)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if not isinstance(value, str) or not value.strip():
        raise ValidationError(f"'{field}' must be an ISO 8601 timestamp or epoch seconds", field)
    text = value.strip()
    # datetime.fromisoformat() on 3.11+ handles "Z", but be explicit for clarity.
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.datetime.fromisoformat(text)
    except ValueError as exc:
        raise ValidationError(f"'{field}' is not a valid ISO 8601 timestamp: {value!r}", field) from exc
    if parsed.tzinfo is None:
        try:
            parsed = parsed.replace(tzinfo=zoneinfo.ZoneInfo(default_zone))
        except (zoneinfo.ZoneInfoNotFoundError, ValueError, KeyError):
            parsed = parsed.replace(tzinfo=datetime.UTC)
    return int(parsed.timestamp())


def day_bounds(epoch: int) -> tuple[int, int]:
    """Returns the UTC midnight-to-midnight bounds of the day containing epoch."""
    start = epoch - (epoch % DAY_SECONDS)
    return start, start + DAY_SECONDS


def _text(payload: Mapping[str, Any], field: str, *, maximum: int, required: bool = False) -> str:
    raw = payload.get(field, "")
    if raw is None:
        raw = ""
    if not isinstance(raw, str):
        raise ValidationError(f"'{field}' must be a string", field)
    value = raw.strip()
    if required and not value:
        raise ValidationError(f"'{field}' is required", field)
    if len(value) > maximum:
        raise ValidationError(f"'{field}' must be at most {maximum} characters", field)
    return value


def _choice(payload: Mapping[str, Any], field: str, allowed: tuple[str, ...], default: str | None = None) -> str:
    raw = payload.get(field, default)
    if raw is None:
        raise ValidationError(f"'{field}' is required", field)
    if not isinstance(raw, str) or raw not in allowed:
        raise ValidationError(f"'{field}' must be one of: {', '.join(allowed)}", field)
    return raw


def parse_timezone(value: Any, field: str = "timezone") -> str:
    """Validates an IANA timezone name such as "Europe/Berlin"."""
    if value in (None, ""):
        return DEFAULT_TIMEZONE
    if not isinstance(value, str):
        raise ValidationError(f"'{field}' must be an IANA timezone name", field)
    name = value.strip()
    if len(name) > MAX_TIMEZONE_LENGTH:
        raise ValidationError(f"'{field}' must be at most {MAX_TIMEZONE_LENGTH} characters", field)
    try:
        zoneinfo.ZoneInfo(name)
    except (zoneinfo.ZoneInfoNotFoundError, ValueError, KeyError) as exc:
        raise ValidationError(f"'{name}' is not a known timezone", field) from exc
    return name


def parse_repeat(payload: Mapping[str, Any], start: int, timezone: str) -> tuple[Repeat, int, int | None]:
    """Validates the recurrence fields, returning (repeat, interval, until).

    ``repeat_until`` may be a date ("2026-12-31"), which means the end of that
    day in the event's timezone, or a full timestamp.
    """
    repeat = _choice(payload, "repeat", REPEATS, "none")
    if repeat == "none":
        return "none", 1, None

    interval = payload.get("repeat_interval", 1)
    if interval is None:
        interval = 1
    if isinstance(interval, bool) or not isinstance(interval, int) or not 1 <= interval <= MAX_REPEAT_INTERVAL:
        raise ValidationError(
            f"'repeat_interval' must be a whole number from 1 to {MAX_REPEAT_INTERVAL}", "repeat_interval"
        )

    until: int | None = None
    raw = payload.get("repeat_until")
    if raw not in (None, ""):
        until = parse_timestamp(raw, "repeat_until", timezone)
        if isinstance(raw, str) and _DATE_ONLY_RE.match(raw.strip()):
            until += DAY_SECONDS - 1
        if until < start:
            raise ValidationError("'repeat_until' must not be before 'start'", "repeat_until")
    return repeat, interval, until  # type: ignore[return-value]


_DATE_ONLY_RE: Final = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def parse_event_payload(payload: Any) -> EventInput:
    """Validates a JSON body into an EventInput, or raises ValidationError."""
    if not isinstance(payload, Mapping):
        raise ValidationError("Request body must be a JSON object")

    category = _choice(payload, "category", CATEGORIES)
    title = _text(payload, "title", maximum=MAX_TITLE_LENGTH, required=True)
    description = _text(payload, "description", maximum=MAX_DESCRIPTION_LENGTH)
    location = _text(payload, "location", maximum=MAX_LOCATION_LENGTH)
    url = _text(payload, "url", maximum=MAX_URL_LENGTH)
    if url and not url.startswith(("http://", "https://")):
        raise ValidationError("'url' must be an http(s) URL", "url")

    all_day = payload.get("all_day", False)
    if not isinstance(all_day, bool):
        raise ValidationError("'all_day' must be a boolean", "all_day")

    # All-day events are whole UTC days, the way iCalendar treats a date-only
    # event, so there is no organiser timezone to record for them.
    timezone = DEFAULT_TIMEZONE if all_day else parse_timezone(payload.get("timezone"))

    if "start" not in payload:
        raise ValidationError("'start' is required", "start")
    start = parse_timestamp(payload["start"], "start", timezone)
    if all_day:
        # Snap to whole UTC days so day-grid rendering is unambiguous. DTEND is
        # exclusive, so a single-day event ends at midnight of the next day.
        start = day_bounds(start)[0]

    explicit_end = payload.get("end") not in (None, "")
    if not explicit_end:
        # An event without an explicit end lasts one hour, or one day if all-day.
        end = start + (DAY_SECONDS if all_day else 3600)
    else:
        end = parse_timestamp(payload["end"], "end", timezone)
        if all_day:
            end = day_bounds(max(end - 1, start))[1]

    if end <= start:
        raise ValidationError("'end' must be after 'start'", "end")
    if end - start > MAX_DURATION_SECONDS:
        raise ValidationError("Events may not span more than a year", "end")

    # Personal events are always private to their owner; there is no public
    # variant, so we do not let a client claim otherwise.
    visibility = "private" if category == "personal" else _choice(payload, "visibility", VISIBILITIES, "public")

    project_raw = payload.get("project")
    project: str | None = None
    if category == "project":
        if not isinstance(project_raw, str) or not project_raw.strip():
            raise ValidationError("'project' is required for project events", "project")
        project = project_raw.strip().lower()
        if not PROJECT_RE.match(project):
            raise ValidationError(f"'{project}' is not a valid project name", "project")
    elif project_raw:
        raise ValidationError(f"'project' may only be set on project events, not {category} events", "project")

    repeat, repeat_interval, repeat_until = parse_repeat(payload, start, timezone)

    return EventInput(
        title=title,
        category=category,  # type: ignore[arg-type]
        visibility=visibility,  # type: ignore[arg-type]
        start=start,
        end=end,
        all_day=all_day,
        description=description,
        location=location,
        url=url,
        project=project,
        timezone=timezone,
        repeat=repeat,
        repeat_interval=repeat_interval,
        repeat_until=repeat_until,
    )


def parse_occurrence_payload(payload: Any, event: Event | EventInput, original_start: int) -> OccurrenceException:
    """Validates the changes to one occurrence of ``event``.

    Only what belongs to a single meeting can change: title, times,
    description, location and link. The calendar, visibility, project and
    schedule belong to the series. A field that is absent, or null, stays as
    the series has it; ``{"cancelled": true}`` removes the occurrence.
    """
    if not isinstance(payload, Mapping):
        raise ValidationError("Request body must be a JSON object")
    event_id = event.id if isinstance(event, Event) else 0

    cancelled = payload.get("cancelled", False)
    if not isinstance(cancelled, bool):
        raise ValidationError("'cancelled' must be a boolean", "cancelled")

    def text(field: str, maximum: int, *, required: bool = False) -> str | None:
        if payload.get(field) is None:
            return None
        return _text(payload, field, maximum=maximum, required=required)

    title = text("title", MAX_TITLE_LENGTH, required=True)
    description = text("description", MAX_DESCRIPTION_LENGTH)
    location = text("location", MAX_LOCATION_LENGTH)
    url = text("url", MAX_URL_LENGTH)
    if url and not url.startswith(("http://", "https://")):
        raise ValidationError("'url' must be an http(s) URL", "url")

    start: int | None = None
    end: int | None = None
    duration = event.end - event.start
    if payload.get("start") not in (None, ""):
        start = parse_timestamp(payload["start"], "start", event.timezone)
        if event.all_day:
            start = day_bounds(start)[0]
    if payload.get("end") not in (None, ""):
        end = parse_timestamp(payload["end"], "end", event.timezone)
        if event.all_day:
            end = day_bounds(max(end - 1, start if start is not None else original_start))[1]
    if start is not None and end is None:
        end = start + duration  # moving an occurrence keeps its length
    if end is not None and start is None:
        start = original_start
    if start is not None and end is not None:
        if end <= start:
            raise ValidationError("'end' must be after 'start'", "end")
        if end - start > MAX_DURATION_SECONDS:
            raise ValidationError("Events may not span more than a year", "end")

    return OccurrenceException(
        event_id=event_id,
        original_start=original_start,
        cancelled=cancelled,
        title=title,
        start=start,
        end=end,
        description=description,
        location=location,
        url=url,
    )
