"""iCalendar (RFC 5545) export.

Just enough of the format to hand a single event, or a filtered list of them,
to Thunderbird / Google Calendar / Apple Calendar.
"""

from __future__ import annotations

import dataclasses
import datetime
import zoneinfo
from collections.abc import Iterable, Mapping, Sequence

from .models import Event, OccurrenceException

PRODID = "-//Apache Software Foundation//ASF Community Calendar//EN"
LINE_LIMIT = 75
WEEKDAYS = ("MO", "TU", "WE", "TH", "FR", "SA", "SU")


def _stamp(epoch: int) -> str:
    return datetime.datetime.fromtimestamp(epoch, tz=datetime.UTC).strftime("%Y%m%dT%H%M%SZ")


def _date(epoch: int) -> str:
    return datetime.datetime.fromtimestamp(epoch, tz=datetime.UTC).strftime("%Y%m%d")


def _local(epoch: int, zone: str) -> str:
    moment = datetime.datetime.fromtimestamp(epoch, tz=zoneinfo.ZoneInfo(zone))
    return moment.strftime("%Y%m%dT%H%M%S")


def _rrule(event: Event) -> str:
    if event.repeat == "monthly_weekday":
        local = datetime.datetime.fromtimestamp(
            event.start, tz=datetime.UTC if event.all_day else zoneinfo.ZoneInfo(event.timezone)
        )
        ordinal = (local.day - 1) // 7 + 1
        parts = ["FREQ=MONTHLY", f"BYDAY={-1 if ordinal == 5 else ordinal}{WEEKDAYS[local.weekday()]}"]
    else:
        parts = [f"FREQ={event.repeat.upper()}"]
    if event.repeat_interval > 1:
        parts.append(f"INTERVAL={event.repeat_interval}")
    if event.repeat_until is not None:
        # UNTIL has to match the type of DTSTART: a date for all-day events,
        # otherwise a UTC instant.
        parts.append(f"UNTIL={_date(event.repeat_until) if event.all_day else _stamp(event.repeat_until)}")
    return "RRULE:" + ";".join(parts)


def escape(text: str) -> str:
    """Escapes a value for a TEXT property (RFC 5545 section 3.3.11)."""
    return (
        text.replace("\\", "\\\\")
        .replace(";", r"\;")
        .replace(",", "\\,")
        .replace("\r\n", "\\n")
        .replace("\n", "\\n")
        .replace("\r", "\\n")
    )


def fold(line: str) -> str:
    """Folds a content line to 75 octets, continuation lines starting with a space."""
    encoded = line.encode("utf-8")
    if len(encoded) <= LINE_LIMIT:
        return line
    pieces: list[str] = []
    chunk = bytearray()
    limit = LINE_LIMIT
    for character in line:
        raw = character.encode("utf-8")
        if len(chunk) + len(raw) > limit:
            pieces.append(chunk.decode("utf-8"))
            chunk = bytearray()
            limit = LINE_LIMIT - 1  # continuation lines carry a leading space
        chunk.extend(raw)
    pieces.append(chunk.decode("utf-8"))
    return "\r\n ".join(pieces)


def _instant(event: Event, epoch: int) -> str:
    """The parameters and value of a date-time property, typed like the series' DTSTART."""
    if event.all_day:
        return f";VALUE=DATE:{_date(epoch)}"
    if event.repeat != "none" and event.timezone != "UTC":
        return f";TZID={event.timezone}:{_local(epoch, event.timezone)}"
    return f":{_stamp(epoch)}"


def _override(event: Event, change: OccurrenceException) -> Event:
    return dataclasses.replace(
        event,
        title=event.title if change.title is None else change.title,
        start=event.start if change.start is None else change.start,
        end=event.end if change.end is None else change.end,
        description=event.description if change.description is None else change.description,
        location=event.location if change.location is None else change.location,
        url=event.url if change.url is None else change.url,
        repeat="none",
        repeat_until=None,
    )


def event_lines(
    event: Event,
    shortlink_url: str | None = None,
    exceptions: Sequence[OccurrenceException] = (),
) -> list[str]:
    """The VEVENT block for an event, followed by one for each changed occurrence.

    A cancelled occurrence becomes an EXDATE on the series. A changed one is a
    separate VEVENT with the series' UID and a RECURRENCE-ID naming the
    occurrence it replaces.
    """
    lines = _series_lines(event, shortlink_url)
    if event.repeat == "none":
        return lines
    for change in exceptions:
        if change.cancelled:
            # Slot the EXDATE in just before the end of the series' VEVENT.
            lines.insert(lines.index("END:VEVENT"), f"EXDATE{_instant(event, change.original_start)}")
    for change in exceptions:
        if change.cancelled or not change.changes_anything:
            continue
        replacement = _series_lines(_override(event, change), shortlink_url)
        replacement.insert(3, f"RECURRENCE-ID{_instant(event, change.original_start)}")
        lines.extend(replacement)
    return lines


def _series_lines(event: Event, shortlink_url: str | None = None) -> list[str]:
    """The VEVENT block for a single event."""
    lines = [
        "BEGIN:VEVENT",
        f"UID:event-{event.id}-{event.shortlink}@calendar.apache.org",
        f"DTSTAMP:{_stamp(event.updated_at)}",
        f"SUMMARY:{escape(event.title)}",
    ]
    recurring = event.repeat != "none"
    if event.all_day:
        # DTEND is exclusive for all-day events.
        lines.append(f"DTSTART;VALUE=DATE:{_date(event.start)}")
        lines.append(f"DTEND;VALUE=DATE:{_date(event.end)}")
    elif recurring and event.timezone != "UTC":
        # A repeating meeting keeps its wall-clock time through daylight-saving
        # changes, which a fixed UTC start cannot express.
        lines.append(f"DTSTART;TZID={event.timezone}:{_local(event.start, event.timezone)}")
        lines.append(f"DTEND;TZID={event.timezone}:{_local(event.end, event.timezone)}")
    else:
        lines.append(f"DTSTART:{_stamp(event.start)}")
        lines.append(f"DTEND:{_stamp(event.end)}")

    if recurring:
        lines.append(_rrule(event))

    description = event.description
    if shortlink_url:
        description = f"{description}\n\n{shortlink_url}".strip()
    if description:
        lines.append(f"DESCRIPTION:{escape(description)}")
    if event.location:
        lines.append(f"LOCATION:{escape(event.location)}")
    if event.url or shortlink_url:
        lines.append(f"URL:{escape(event.url or shortlink_url or '')}")

    categories: list[str] = [event.category]
    if event.project:
        categories.append(event.project)
    lines.append(f"CATEGORIES:{escape(','.join(categories))}")
    if not event.all_day and event.timezone and event.timezone != "UTC":
        # DTSTART/DTEND above are in UTC, which every client understands. This
        # extra property records the zone the organiser entered the times in,
        # for anyone who cares which working day the event belongs to.
        lines.append(f"X-ASF-EVENT-TIMEZONE:{escape(event.timezone)}")
    lines.append("CLASS:" + ("PUBLIC" if event.visibility == "public" else "PRIVATE"))
    lines.append("END:VEVENT")
    return lines


def render(
    events: Iterable[Event],
    name: str = "ASF Community Calendar",
    shortlinks: dict[int, str] | None = None,
    exceptions: Mapping[int, Sequence[OccurrenceException]] | None = None,
) -> str:
    """Renders a full VCALENDAR document."""
    shortlinks = shortlinks or {}
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        f"PRODID:{PRODID}",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        f"X-WR-CALNAME:{escape(name)}",
    ]
    for event in events:
        lines.extend(event_lines(event, shortlinks.get(event.id), (exceptions or {}).get(event.id, ())))
    lines.append("END:VCALENDAR")
    return "\r\n".join(fold(line) for line in lines) + "\r\n"
