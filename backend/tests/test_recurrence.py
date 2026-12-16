"""Repeating events: validation, expansion, the API and iCalendar output."""

from __future__ import annotations

import datetime
from typing import Any

import pytest

from asfcalendar import ics, recurrence
from asfcalendar.models import Event, OccurrenceException, ValidationError, parse_event_payload, to_iso

HOUR = 3600
DAY = 86400


def epoch(text: str, zone: str = "UTC") -> int:
    import zoneinfo

    return int(datetime.datetime.fromisoformat(text).replace(tzinfo=zoneinfo.ZoneInfo(zone)).timestamp())


def make_event(**overrides: Any) -> Event:
    start = epoch("2026-03-02T15:00:00")  # a Monday
    fields: dict[str, Any] = {
        "id": 1,
        "shortlink": "AbCd2345",
        "title": "Roundtable",
        "category": "foundation",
        "visibility": "public",
        "start": start,
        "end": start + HOUR,
        "all_day": False,
        "description": "",
        "location": "",
        "url": "",
        "project": None,
        "timezone": "UTC",
        "owner": "carol",
        "created_at": start,
        "updated_at": start,
        "repeat": "weekly",
    }
    fields.update(overrides)
    return Event(**fields)


def starts(event: Event, window_start: str, window_end: str) -> list[str]:
    found = recurrence.occurrences(event, epoch(window_start), epoch(window_end))
    return [to_iso(occurrence.start) for occurrence in found]


class TestValidation:
    def payload(self, **fields: Any) -> dict[str, Any]:
        body = {"title": "Roundtable", "category": "foundation", "start": "2026-03-02T15:00:00Z"}
        body.update(fields)
        return body

    def test_defaults_to_no_repeat(self) -> None:
        data = parse_event_payload(self.payload())
        assert (data.repeat, data.repeat_interval, data.repeat_until) == ("none", 1, None)

    def test_weekly_every_two_weeks_until_a_date(self) -> None:
        data = parse_event_payload(self.payload(repeat="weekly", repeat_interval=2, repeat_until="2026-06-30"))
        assert (data.repeat, data.repeat_interval) == ("weekly", 2)
        # A bare date runs to the end of that day.
        assert data.repeat_until == epoch("2026-06-30T23:59:59")

    def test_a_bare_date_is_read_in_the_event_timezone(self) -> None:
        data = parse_event_payload(
            self.payload(
                repeat="daily", repeat_until="2026-03-10", timezone="Europe/Berlin", start="2026-03-02T15:00:00"
            )
        )
        assert data.repeat_until == epoch("2026-03-10T23:59:59", "Europe/Berlin")

    def test_none_discards_the_other_fields(self) -> None:
        data = parse_event_payload(self.payload(repeat="none", repeat_interval=5, repeat_until="2027-01-01"))
        assert (data.repeat, data.repeat_interval, data.repeat_until) == ("none", 1, None)

    @pytest.mark.parametrize(
        ("fields", "field"),
        [
            ({"repeat": "yearly"}, "repeat"),
            ({"repeat": "weekly", "repeat_interval": 0}, "repeat_interval"),
            ({"repeat": "weekly", "repeat_interval": 100}, "repeat_interval"),
            ({"repeat": "weekly", "repeat_interval": "2"}, "repeat_interval"),
            ({"repeat": "weekly", "repeat_interval": True}, "repeat_interval"),
            ({"repeat": "weekly", "repeat_until": "2026-01-01"}, "repeat_until"),
            ({"repeat": "weekly", "repeat_until": "soon"}, "repeat_until"),
        ],
    )
    def test_rejects_nonsense(self, fields: dict[str, Any], field: str) -> None:
        with pytest.raises(ValidationError) as caught:
            parse_event_payload(self.payload(**fields))
        assert caught.value.field == field


class TestExpansion:
    def test_one_off_events_are_unchanged(self) -> None:
        event = make_event(repeat="none")
        assert starts(event, "2026-03-01T00:00:00", "2026-03-31T00:00:00") == ["2026-03-02T15:00:00Z"]
        assert starts(event, "2026-04-01T00:00:00", "2026-04-30T00:00:00") == []

    def test_weekly(self) -> None:
        assert starts(make_event(), "2026-03-01T00:00:00", "2026-03-31T00:00:00") == [
            "2026-03-02T15:00:00Z",
            "2026-03-09T15:00:00Z",
            "2026-03-16T15:00:00Z",
            "2026-03-23T15:00:00Z",
            "2026-03-30T15:00:00Z",
        ]

    def test_every_other_week_stays_on_the_same_cycle_far_from_the_start(self) -> None:
        event = make_event(repeat_interval=2)
        assert starts(event, "2027-03-01T00:00:00", "2027-03-31T00:00:00") == [
            "2027-03-01T15:00:00Z",
            "2027-03-15T15:00:00Z",
            "2027-03-29T15:00:00Z",
        ]

    def test_daily(self) -> None:
        event = make_event(repeat="daily", repeat_interval=3)
        assert starts(event, "2026-03-02T00:00:00", "2026-03-12T00:00:00") == [
            "2026-03-02T15:00:00Z",
            "2026-03-05T15:00:00Z",
            "2026-03-08T15:00:00Z",
            "2026-03-11T15:00:00Z",
        ]

    def test_monthly_keeps_the_day_of_the_month(self) -> None:
        event = make_event(repeat="monthly")
        assert starts(event, "2026-03-01T00:00:00", "2026-06-30T00:00:00") == [
            "2026-03-02T15:00:00Z",
            "2026-04-02T15:00:00Z",
            "2026-05-02T15:00:00Z",
            "2026-06-02T15:00:00Z",
        ]

    def test_monthly_on_the_31st_skips_short_months(self) -> None:
        start = epoch("2026-01-31T10:00:00")
        event = make_event(repeat="monthly", start=start, end=start + HOUR)
        assert starts(event, "2026-01-01T00:00:00", "2026-06-01T00:00:00") == [
            "2026-01-31T10:00:00Z",
            "2026-03-31T10:00:00Z",
            "2026-05-31T10:00:00Z",
        ]

    def test_second_tuesday_of_the_month(self) -> None:
        start = epoch("2026-03-10T15:00:00")  # the 2nd Tuesday
        event = make_event(repeat="monthly_weekday", start=start, end=start + HOUR)
        assert starts(event, "2026-03-01T00:00:00", "2026-08-01T00:00:00") == [
            "2026-03-10T15:00:00Z",
            "2026-04-14T15:00:00Z",
            "2026-05-12T15:00:00Z",
            "2026-06-09T15:00:00Z",
            "2026-07-14T15:00:00Z",
        ]

    def test_first_monday_every_third_month(self) -> None:
        start = epoch("2026-03-02T15:00:00")
        event = make_event(repeat="monthly_weekday", repeat_interval=3, start=start, end=start + HOUR)
        assert starts(event, "2026-03-01T00:00:00", "2027-01-01T00:00:00") == [
            "2026-03-02T15:00:00Z",
            "2026-06-01T15:00:00Z",
            "2026-09-07T15:00:00Z",
            "2026-12-07T15:00:00Z",
        ]

    def test_a_fifth_weekday_means_the_last_one(self) -> None:
        start = epoch("2026-03-31T15:00:00")  # the 5th Tuesday, and the last
        event = make_event(repeat="monthly_weekday", start=start, end=start + HOUR)
        assert starts(event, "2026-03-01T00:00:00", "2026-07-01T00:00:00") == [
            "2026-03-31T15:00:00Z",
            "2026-04-28T15:00:00Z",
            "2026-05-26T15:00:00Z",
            "2026-06-30T15:00:00Z",
        ]

    def test_until_is_inclusive(self) -> None:
        event = make_event(repeat_until=epoch("2026-03-16T15:00:00"))
        assert starts(event, "2026-03-01T00:00:00", "2026-12-31T00:00:00") == [
            "2026-03-02T15:00:00Z",
            "2026-03-09T15:00:00Z",
            "2026-03-16T15:00:00Z",
        ]

    def test_nothing_before_the_first_occurrence(self) -> None:
        assert starts(make_event(), "2026-01-01T00:00:00", "2026-03-01T00:00:00") == []

    def test_an_occurrence_that_began_before_the_window_still_shows(self) -> None:
        start = epoch("2026-03-02T23:00:00")
        event = make_event(start=start, end=start + 3 * HOUR)
        assert starts(event, "2026-03-09T00:00:00", "2026-03-10T00:00:00") == ["2026-03-09T23:00:00Z"]

    def test_keeps_the_wall_clock_across_daylight_saving(self) -> None:
        # Berlin moves to summer time on 2026-03-29, so 15:00 there is 14:00 UTC afterwards.
        start = epoch("2026-03-23T15:00:00", "Europe/Berlin")
        event = make_event(start=start, end=start + HOUR, timezone="Europe/Berlin")
        assert starts(event, "2026-03-23T00:00:00", "2026-04-07T00:00:00") == [
            "2026-03-23T14:00:00Z",
            "2026-03-30T13:00:00Z",
            "2026-04-06T13:00:00Z",
        ]

    def test_all_day_events_repeat_on_whole_days(self) -> None:
        start = epoch("2026-03-02T00:00:00")
        event = make_event(all_day=True, start=start, end=start + DAY)
        assert starts(event, "2026-03-01T00:00:00", "2026-03-20T00:00:00") == [
            "2026-03-02T00:00:00Z",
            "2026-03-09T00:00:00Z",
            "2026-03-16T00:00:00Z",
        ]

    def test_occurrences_know_their_series(self) -> None:
        event = make_event()
        found = list(recurrence.occurrences(event, epoch("2026-03-09T00:00:00"), epoch("2026-03-10T00:00:00")))
        assert len(found) == 1
        assert found[0].series_start == event.start
        assert found[0].series_end == event.end
        assert found[0].key == f"1@{found[0].start}"
        assert event.key == "1"

    def test_a_very_wide_window_is_capped(self) -> None:
        event = make_event(repeat="daily")
        found = list(recurrence.occurrences(event, epoch("2026-01-01T00:00:00"), epoch("2046-01-01T00:00:00")))
        assert len(found) == recurrence.MAX_OCCURRENCES_PER_EVENT


class TestApi:
    async def create(self, client: Any, **fields: Any) -> Any:
        body = {
            "title": "Roundtable",
            "category": "project",
            "project": "httpd",
            "start": "2026-03-02T15:00:00Z",
            "repeat": "weekly",
        }
        body.update(fields)
        response = await client.post("/api/events", json=body)
        assert response.status_code == 201, await response.get_data()
        return (await response.get_json())["event"]

    async def test_round_trips_the_rule(self, client: Any, login: Any) -> None:
        await login("alice")
        event = await self.create(client, repeat_interval=2, repeat_until="2026-12-31")
        assert event["repeat"] == "weekly"
        assert event["repeat_interval"] == 2
        assert event["repeat_until"] == "2026-12-31T23:59:59Z"
        assert event["series_start"] is None
        fetched = (await (await client.get(f"/api/events/{event['id']}")).get_json())["event"]
        assert fetched["repeat"] == "weekly"

    async def test_a_window_lists_each_occurrence(self, client: Any, login: Any) -> None:
        await login("alice")
        event = await self.create(client)
        response = await client.get("/api/events?start=2026-03-01T00:00:00Z&end=2026-03-22T00:00:00Z")
        body = await response.get_json()
        assert body["count"] == 3
        assert [e["start"] for e in body["events"]] == [
            "2026-03-02T15:00:00Z",
            "2026-03-09T15:00:00Z",
            "2026-03-16T15:00:00Z",
        ]
        assert {e["id"] for e in body["events"]} == {event["id"]}
        assert len({e["key"] for e in body["events"]}) == 3
        assert all(e["series_start"] == "2026-03-02T15:00:00Z" for e in body["events"])

    async def test_a_window_after_the_first_occurrence_still_finds_the_series(self, client: Any, login: Any) -> None:
        await login("alice")
        await self.create(client)
        response = await client.get("/api/events?start=2027-01-01T00:00:00Z&end=2027-01-15T00:00:00Z")
        body = await response.get_json()
        assert [e["start"] for e in body["events"]] == ["2027-01-04T15:00:00Z", "2027-01-11T15:00:00Z"]

    async def test_a_series_that_has_ended_is_not_listed(self, client: Any, login: Any) -> None:
        await login("alice")
        await self.create(client, repeat_until="2026-03-31")
        response = await client.get("/api/events?start=2026-06-01T00:00:00Z&end=2026-07-01T00:00:00Z")
        assert (await response.get_json())["count"] == 0

    async def test_without_a_window_the_event_is_listed_once(self, client: Any, login: Any) -> None:
        await login("alice")
        await self.create(client)
        body = await (await client.get("/api/events")).get_json()
        assert body["count"] == 1
        assert body["events"][0]["start"] == "2026-03-02T15:00:00Z"

    async def test_editing_changes_the_rule(self, client: Any, login: Any) -> None:
        await login("alice")
        event = await self.create(client)
        response = await client.put(
            f"/api/events/{event['id']}",
            json={**event, "repeat": "monthly", "repeat_until": None, "repeat_interval": 1},
        )
        assert (await response.get_json())["event"]["repeat"] == "monthly"
        response = await client.put(f"/api/events/{event['id']}", json={**event, "repeat": "none"})
        assert (await response.get_json())["event"]["repeat"] == "none"

    async def test_a_bad_rule_is_a_400(self, client: Any, login: Any) -> None:
        await login("alice")
        response = await client.post(
            "/api/events",
            json={
                "title": "x",
                "category": "project",
                "project": "httpd",
                "start": "2026-03-02T15:00:00Z",
                "repeat": "hourly",
            },
        )
        assert response.status_code == 400
        assert (await response.get_json())["field"] == "repeat"

    async def test_the_feed_carries_the_rule_not_the_occurrences(self, client: Any, login: Any) -> None:
        await login("alice")
        await self.create(client, repeat_until="2026-12-31")
        response = await client.get("/api/events.ics?start=2026-03-01T00:00:00Z&end=2026-04-01T00:00:00Z")
        text = (await response.get_data()).decode()
        assert text.count("BEGIN:VEVENT") == 1
        assert "RRULE:FREQ=WEEKLY;UNTIL=20261231T235959Z" in text


class TestIcs:
    def test_rrule_with_an_interval(self) -> None:
        lines = ics.event_lines(make_event(repeat_interval=2))
        assert "RRULE:FREQ=WEEKLY;INTERVAL=2" in lines

    def test_second_tuesday_rrule(self) -> None:
        event = make_event(repeat="monthly_weekday", start=epoch("2026-03-10T15:00:00"))
        assert "RRULE:FREQ=MONTHLY;BYDAY=2TU" in ics.event_lines(event)

    def test_last_weekday_rrule(self) -> None:
        event = make_event(repeat="monthly_weekday", start=epoch("2026-03-31T15:00:00"))
        assert "RRULE:FREQ=MONTHLY;BYDAY=-1TU" in ics.event_lines(event)

    def test_no_rrule_for_a_one_off(self) -> None:
        assert not any(line.startswith("RRULE") for line in ics.event_lines(make_event(repeat="none")))

    def test_a_repeating_event_in_a_zone_uses_a_local_start(self) -> None:
        start = epoch("2026-03-23T15:00:00", "Europe/Berlin")
        lines = ics.event_lines(make_event(start=start, end=start + HOUR, timezone="Europe/Berlin"))
        assert "DTSTART;TZID=Europe/Berlin:20260323T150000" in lines
        assert "DTEND;TZID=Europe/Berlin:20260323T160000" in lines

    def test_a_one_off_in_a_zone_stays_in_utc(self) -> None:
        start = epoch("2026-03-23T15:00:00", "Europe/Berlin")
        lines = ics.event_lines(make_event(repeat="none", start=start, end=start + HOUR, timezone="Europe/Berlin"))
        assert "DTSTART:20260323T140000Z" in lines

    def test_all_day_until_is_a_date(self) -> None:
        start = epoch("2026-03-02T00:00:00")
        event = make_event(all_day=True, start=start, end=start + DAY, repeat_until=epoch("2026-04-01T00:00:00"))
        assert "RRULE:FREQ=WEEKLY;UNTIL=20260401" in ics.event_lines(event)


class TestSingleOccurrences:
    def change(self, original: str, **fields: Any) -> OccurrenceException:
        return OccurrenceException(event_id=1, original_start=epoch(original), **fields)

    def expand(self, event: Event, changes: list[OccurrenceException], start: str, end: str) -> list[Event]:
        by_start = {change.original_start: change for change in changes}
        return recurrence.expand([event], epoch(start), epoch(end), {event.id: by_start})

    def test_a_cancelled_occurrence_is_left_out(self) -> None:
        found = self.expand(
            make_event(),
            [self.change("2026-03-09T15:00:00", cancelled=True)],
            "2026-03-01T00:00:00",
            "2026-03-20T00:00:00",
        )
        assert [to_iso(e.start) for e in found] == ["2026-03-02T15:00:00Z", "2026-03-16T15:00:00Z"]

    def test_a_changed_occurrence_is_marked_and_keeps_its_name(self) -> None:
        change = self.change(
            "2026-03-09T15:00:00",
            title="Special",
            start=epoch("2026-03-10T09:00:00"),
            end=epoch("2026-03-10T11:00:00"),
        )
        found = self.expand(make_event(), [change], "2026-03-01T00:00:00", "2026-03-20T00:00:00")
        moved = found[1]
        assert (moved.title, moved.modified) == ("Special", True)
        assert to_iso(moved.start) == "2026-03-10T09:00:00Z"
        assert moved.occurrence_start == epoch("2026-03-09T15:00:00")
        assert moved.key == f"1@{epoch('2026-03-09T15:00:00')}"
        assert [e.modified for e in found] == [False, True, False]
        # Fields left alone come from the series.
        assert moved.location == ""

    def test_an_occurrence_moved_out_of_the_window_goes_with_it(self) -> None:
        change = self.change(
            "2026-03-09T15:00:00", start=epoch("2026-04-20T09:00:00"), end=epoch("2026-04-20T10:00:00")
        )
        found = self.expand(make_event(), [change], "2026-03-01T00:00:00", "2026-03-20T00:00:00")
        assert [to_iso(e.start) for e in found] == ["2026-03-02T15:00:00Z", "2026-03-16T15:00:00Z"]

    def test_an_occurrence_moved_into_the_window_from_outside_it(self) -> None:
        change = self.change(
            "2026-03-09T15:00:00", start=epoch("2026-03-25T09:00:00"), end=epoch("2026-03-25T10:00:00")
        )
        found = self.expand(make_event(), [change], "2026-03-24T00:00:00", "2026-03-27T00:00:00")
        assert [to_iso(e.start) for e in found] == ["2026-03-25T09:00:00Z"]
        assert found[0].modified

    def test_is_occurrence(self) -> None:
        event = make_event()
        assert recurrence.is_occurrence(event, epoch("2026-03-09T15:00:00"))
        assert not recurrence.is_occurrence(event, epoch("2026-03-10T15:00:00"))
        assert not recurrence.is_occurrence(event, epoch("2026-02-23T15:00:00"))


class TestOccurrenceApi:
    START = "2026-03-02T15:00:00Z"

    async def series(self, client: Any, **fields: Any) -> Any:
        body = {
            "title": "Roundtable",
            "category": "project",
            "project": "httpd",
            "start": self.START,
            "repeat": "weekly",
            "location": "Room 1",
        }
        body.update(fields)
        response = await client.post("/api/events", json=body)
        return (await response.get_json())["event"]

    def url(self, event: Any, when: str) -> str:
        return f"/api/events/{event['id']}/occurrences/{epoch(when.removesuffix('Z'))}"

    async def listing(self, client: Any, end: str = "2026-03-22") -> list[Any]:
        response = await client.get(f"/api/events?start=2026-03-01T00:00:00Z&end={end}T00:00:00Z")
        events: list[Any] = (await response.get_json())["events"]
        return events

    async def test_change_one_occurrence(self, client: Any, login: Any) -> None:
        await login("alice")
        event = await self.series(client)
        response = await client.put(
            self.url(event, "2026-03-09T15:00:00Z"),
            json={"title": "Roundtable (extra long)", "start": "2026-03-09T16:00:00Z", "end": "2026-03-09T18:00:00Z"},
        )
        assert response.status_code == 200, await response.get_data()
        events = await self.listing(client)
        assert [e["title"] for e in events] == ["Roundtable", "Roundtable (extra long)", "Roundtable"]
        changed = events[1]
        assert changed["modified"] is True
        assert changed["start"] == "2026-03-09T16:00:00Z"
        assert changed["occurrence_start"] == "2026-03-09T15:00:00Z"
        assert changed["location"] == "Room 1"
        assert changed["id"] == event["id"]

    async def test_moving_without_an_end_keeps_the_length(self, client: Any, login: Any) -> None:
        await login("alice")
        event = await self.series(client, end="2026-03-02T17:00:00Z")
        await client.put(self.url(event, "2026-03-09T15:00:00Z"), json={"start": "2026-03-09T10:00:00Z"})
        moved = (await self.listing(client))[1]
        assert (moved["start"], moved["end"]) == ("2026-03-09T10:00:00Z", "2026-03-09T12:00:00Z")

    async def test_cancel_and_restore(self, client: Any, login: Any) -> None:
        await login("alice")
        event = await self.series(client)
        url = self.url(event, "2026-03-09T15:00:00Z")
        assert (await client.put(url, json={"cancelled": True})).status_code == 200
        assert [e["start"] for e in await self.listing(client)] == ["2026-03-02T15:00:00Z", "2026-03-16T15:00:00Z"]
        assert (await client.delete(url)).status_code == 200
        assert len(await self.listing(client)) == 3

    async def test_reset_a_changed_occurrence(self, client: Any, login: Any) -> None:
        await login("alice")
        event = await self.series(client)
        url = self.url(event, "2026-03-09T15:00:00Z")
        await client.put(url, json={"title": "Different"})
        await client.delete(url)
        assert {e["title"] for e in await self.listing(client)} == {"Roundtable"}

    async def test_the_series_itself_is_untouched(self, client: Any, login: Any) -> None:
        await login("alice")
        event = await self.series(client)
        await client.put(self.url(event, "2026-03-09T15:00:00Z"), json={"cancelled": True})
        fetched = (await (await client.get(f"/api/events/{event['id']}")).get_json())["event"]
        assert fetched["title"] == "Roundtable"
        assert fetched["start"] == self.START

    async def test_only_someone_who_can_edit_the_series_may_change_it(self, client: Any, login: Any) -> None:
        await login("alice")
        event = await self.series(client)
        url = self.url(event, "2026-03-09T15:00:00Z")
        await login("dave")
        assert (await client.put(url, json={"cancelled": True})).status_code == 403
        assert (await client.delete(url)).status_code == 403
        await login(None)
        assert (await client.put(url, json={"cancelled": True})).status_code == 401

    async def test_must_be_a_real_occurrence_of_a_repeating_event(self, client: Any, login: Any) -> None:
        await login("alice")
        event = await self.series(client)
        wrong = await client.put(self.url(event, "2026-03-10T15:00:00Z"), json={"cancelled": True})
        assert wrong.status_code == 404
        one_off = await self.series(client, repeat="none")
        response = await client.put(self.url(one_off, self.START), json={"cancelled": True})
        assert response.status_code == 400

    async def test_bad_changes_are_rejected(self, client: Any, login: Any) -> None:
        await login("alice")
        event = await self.series(client)
        url = self.url(event, "2026-03-09T15:00:00Z")
        for body in (
            {},
            {"title": ""},
            {"url": "ftp://x"},
            {"cancelled": "yes"},
            {"start": "2026-03-09T16:00:00Z", "end": "2026-03-09T15:00:00Z"},
        ):
            assert (await client.put(url, json=body)).status_code == 400, body

    async def test_a_rename_keeps_the_changes_but_a_new_time_drops_them(self, client: Any, login: Any) -> None:
        await login("alice")
        event = await self.series(client)
        await client.put(self.url(event, "2026-03-09T15:00:00Z"), json={"cancelled": True})
        await client.put(f"/api/events/{event['id']}", json={**event, "title": "Renamed"})
        assert [e["start"] for e in await self.listing(client)] == ["2026-03-02T15:00:00Z", "2026-03-16T15:00:00Z"]
        await client.put(
            f"/api/events/{event['id']}", json={**event, "start": "2026-03-02T16:00:00Z", "end": "2026-03-02T17:00:00Z"}
        )
        assert len(await self.listing(client)) == 3

    async def test_deleting_the_series_deletes_its_changes(self, client: Any, login: Any, store: Any) -> None:
        await login("alice")
        event = await self.series(client)
        await client.put(self.url(event, "2026-03-09T15:00:00Z"), json={"cancelled": True})
        await client.delete(f"/api/events/{event['id']}")
        assert await store.exceptions_for([event["id"]]) == {}

    async def test_the_feed_carries_the_changes(self, client: Any, login: Any) -> None:
        await login("alice")
        event = await self.series(client)
        await client.put(self.url(event, "2026-03-09T15:00:00Z"), json={"cancelled": True})
        await client.put(self.url(event, "2026-03-16T15:00:00Z"), json={"title": "Moved one"})
        response = await client.get(f"/api/events/{event['id']}.ics")
        text = (await response.get_data()).decode()
        assert text.count("BEGIN:VEVENT") == 2
        assert "EXDATE:20260309T150000Z" in text
        assert "RECURRENCE-ID:20260316T150000Z" in text
        assert "SUMMARY:Moved one" in text


class TestIcsExceptions:
    def test_cancelled_and_changed_occurrences(self) -> None:
        event = make_event()
        cancelled = OccurrenceException(event_id=1, original_start=epoch("2026-03-09T15:00:00"), cancelled=True)
        changed = OccurrenceException(
            event_id=1,
            original_start=epoch("2026-03-16T15:00:00"),
            title="Special",
            start=epoch("2026-03-16T17:00:00"),
            end=epoch("2026-03-16T18:00:00"),
        )
        lines = ics.event_lines(event, None, [cancelled, changed])
        assert lines.count("BEGIN:VEVENT") == 2
        assert "EXDATE:20260309T150000Z" in lines
        second = lines[lines.index("END:VEVENT") + 1 :]
        assert "RECURRENCE-ID:20260316T150000Z" in second
        assert "SUMMARY:Special" in second
        assert "DTSTART:20260316T170000Z" in second
        assert not any(line.startswith("RRULE") for line in second)

    def test_the_recurrence_id_matches_the_series_style(self) -> None:
        start = epoch("2026-03-23T15:00:00", "Europe/Berlin")
        event = make_event(start=start, end=start + HOUR, timezone="Europe/Berlin")
        cancelled = OccurrenceException(
            event_id=1, original_start=epoch("2026-03-30T15:00:00", "Europe/Berlin"), cancelled=True
        )
        assert "EXDATE;TZID=Europe/Berlin:20260330T150000" in ics.event_lines(event, None, [cancelled])
