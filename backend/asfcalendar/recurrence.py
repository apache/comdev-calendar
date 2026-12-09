"""Expanding a repeating event into the occurrences inside a time window.

A repeating event is stored once. Its occurrences are worked out when somebody
asks for a window of time, so nothing is ever written for a day that nobody
looked at, and an event that repeats for ever costs no more than any other.

Occurrences keep the organiser's wall-clock time. A meeting at 15:00 in Berlin
stays at 15:00 Berlin time when the clocks change, which means its UTC instant
moves by an hour; this is what iCalendar clients do too. All-day events are
whole UTC days, so they have no clock to keep.
"""

from __future__ import annotations

import dataclasses
import datetime
import zoneinfo
from collections.abc import Iterator, Mapping

from .models import DAY_SECONDS, Event, OccurrenceException

# A guard against a daily event asked about over a very wide window.
MAX_OCCURRENCES_PER_EVENT = 1000

# Longest month, used to skip ahead without ever skipping past a real occurrence.
_LONGEST_MONTH_SECONDS = 31 * DAY_SECONDS


def _zone(event: Event) -> zoneinfo.ZoneInfo | datetime.tzinfo:
    if event.all_day:
        return datetime.UTC
    try:
        return zoneinfo.ZoneInfo(event.timezone)
    except (zoneinfo.ZoneInfoNotFoundError, ValueError, KeyError):
        return datetime.UTC


def _nth_weekday(year: int, month: int, first: datetime.datetime) -> datetime.date:
    """The same weekday, in the same place in the month, as ``first``.

    A first occurrence on the 2nd Tuesday gives the 2nd Tuesday of every month.
    One in the last seven days of a 31-day month (the 5th of its weekday) means
    the last such weekday, so every month has one.
    """
    ordinal = (first.day - 1) // 7
    weekday = first.weekday()
    if ordinal < 4:
        start = datetime.date(year, month, 1)
        return start + datetime.timedelta(days=(weekday - start.weekday()) % 7 + 7 * ordinal)
    following = datetime.date(year + month // 12, month % 12 + 1, 1)
    last = following - datetime.timedelta(days=1)
    return last - datetime.timedelta(days=(last.weekday() - weekday) % 7)


def _nth_start(
    first: datetime.datetime, repeat: str, interval: int, n: int, zone: datetime.tzinfo
) -> datetime.datetime | None:
    """The start of occurrence ``n`` (0 is the first), or None when it does not exist.

    A monthly event on the 31st has no occurrence in a month with 30 days, the
    same as the iCalendar rule FREQ=MONTHLY does.
    """
    if repeat == "daily":
        day = first.date() + datetime.timedelta(days=n * interval)
    elif repeat == "weekly":
        day = first.date() + datetime.timedelta(weeks=n * interval)
    elif repeat == "monthly_weekday":
        months = first.year * 12 + (first.month - 1) + n * interval
        day = _nth_weekday(months // 12, months % 12 + 1, first)
    else:
        months = first.year * 12 + (first.month - 1) + n * interval
        try:
            day = datetime.date(months // 12, months % 12 + 1, first.day)
        except ValueError:
            return None
    return datetime.datetime.combine(day, first.time(), tzinfo=zone)


def occurrences(event: Event, window_start: int, window_end: int) -> Iterator[Event]:
    """The occurrences of ``event`` that overlap [window_start, window_end).

    An event that does not repeat is its own single occurrence, if it overlaps.
    """
    if event.repeat == "none":
        if event.end > window_start and event.start < window_end:
            yield event
        return

    zone = _zone(event)
    first = datetime.datetime.fromtimestamp(event.start, tz=zone)
    duration = event.end - event.start
    interval = max(1, event.repeat_interval)

    # Skip the occurrences that finished before the window opened. The step is
    # a day, a week or the longest month, rounded down, so the skip can only
    # undershoot: a daylight-saving shift never lands us past a real one.
    step = {"daily": DAY_SECONDS, "weekly": 7 * DAY_SECONDS}.get(event.repeat, _LONGEST_MONTH_SECONDS)
    skip = (window_start - duration - event.start) // (step * interval) - 1
    n = max(0, skip)

    produced = 0
    while produced < MAX_OCCURRENCES_PER_EVENT:
        candidate = _nth_start(first, event.repeat, interval, n, zone)
        if candidate is None:
            # A month without that day. Months are at least 28 days long, so
            # this is the earliest the month could have started; if even that
            # is past the window, so is every later occurrence.
            if event.start + n * interval * 28 * DAY_SECONDS >= window_end:
                return
            n += 1
            continue
        n += 1
        start = int(candidate.timestamp())
        if start >= window_end:
            return
        if event.repeat_until is not None and start > event.repeat_until:
            return
        end = start + duration
        if end <= window_start:
            continue
        produced += 1
        yield dataclasses.replace(
            event, start=start, end=end, series_start=event.start, series_end=event.end, occurrence_start=start
        )


def _changed(occurrence: Event, change: OccurrenceException) -> Event:
    return dataclasses.replace(
        occurrence,
        title=occurrence.title if change.title is None else change.title,
        start=occurrence.start if change.start is None else change.start,
        end=occurrence.end if change.end is None else change.end,
        description=occurrence.description if change.description is None else change.description,
        location=occurrence.location if change.location is None else change.location,
        url=occurrence.url if change.url is None else change.url,
        modified=True,
    )


def is_occurrence(event: Event, original_start: int) -> bool:
    """Whether the series' rule generates an occurrence starting exactly then."""
    return any(found.start == original_start for found in occurrences(event, original_start, original_start + 1))


def expand(
    events: list[Event],
    window_start: int,
    window_end: int,
    exceptions: Mapping[int, Mapping[int, OccurrenceException]] | None = None,
) -> list[Event]:
    """Replaces every repeating event with its occurrences in the window.

    ``exceptions`` holds the changes made to single occurrences, by event id
    and then by the start time the rule generated. A cancelled occurrence is
    left out, and a changed one is listed as changed, wherever it was moved to.
    """
    expanded: list[Event] = []
    for event in events:
        if event.repeat == "none":
            expanded.extend(occurrences(event, window_start, window_end))
            continue
        changes = exceptions.get(event.id, {}) if exceptions else {}
        # An occurrence moved into the window may have been generated outside it,
        # so those are looked at separately below.
        seen: set[int] = set()
        for occurrence in occurrences(event, window_start, window_end):
            change = changes.get(occurrence.start)
            if change is None:
                expanded.append(occurrence)
                continue
            seen.add(occurrence.start)
            if change.cancelled:
                continue
            moved = _changed(occurrence, change)
            if moved.end > window_start and moved.start < window_end:
                expanded.append(moved)
        for original, change in changes.items():
            if original in seen or change.cancelled or change.start is None or change.end is None:
                continue
            if event.repeat_until is not None and original > event.repeat_until:
                continue
            if change.end <= window_start or change.start >= window_end:
                continue
            base = dataclasses.replace(
                event,
                start=original,
                end=original + (event.end - event.start),
                series_start=event.start,
                series_end=event.end,
                occurrence_start=original,
            )
            expanded.append(_changed(base, change))
    return expanded
