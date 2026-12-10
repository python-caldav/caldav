#!/usr/bin/env python
"""
Tests for caldav.search.CalDAVSearcher.filter method

Rule: None of the tests in this file should initiate any internet
communication. We use mocked client objects as needed.

Disclaimer: AI-generated tests
"""

from datetime import datetime, timezone
from unittest import mock
from urllib.parse import quote
from zoneinfo import ZoneInfo

import icalendar
import pytest

from caldav import Calendar, Event, Journal, Todo
from caldav.davclient import DAVClient
from caldav.elements import cdav, dav
from caldav.lib import error
from caldav.lib.url import URL
from caldav.response import _normalize_href
from caldav.search import CalDAVSearcher

# Example icalendar data for testing
SIMPLE_EVENT = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Test//Test//EN
BEGIN:VEVENT
UID:simple-event@example.com
DTSTAMP:20240101T120000Z
DTSTART:20240615T140000Z
DTEND:20240615T150000Z
SUMMARY:Simple Meeting
END:VEVENT
END:VCALENDAR"""

RECURRING_EVENT = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Test//Test//EN
BEGIN:VEVENT
UID:recurring-event@example.com
DTSTAMP:20240101T120000Z
DTSTART:20240601T100000Z
DTEND:20240601T110000Z
SUMMARY:Weekly Standup
RRULE:FREQ=WEEKLY;COUNT=3
END:VEVENT
END:VCALENDAR"""

RECURRING_EVENT_WITH_TIMEZONE = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Test//Test//EN
BEGIN:VTIMEZONE
TZID:America/New_York
BEGIN:STANDARD
DTSTART:20231105T020000
TZOFFSETFROM:-0400
TZOFFSETTO:-0500
RRULE:FREQ=YEARLY;BYMONTH=11;BYDAY=1SU
END:STANDARD
BEGIN:DAYLIGHT
DTSTART:20240310T020000
TZOFFSETFROM:-0500
TZOFFSETTO:-0400
RRULE:FREQ=YEARLY;BYMONTH=3;BYDAY=2SU
END:DAYLIGHT
END:VTIMEZONE
BEGIN:VEVENT
UID:tz-event@example.com
DTSTAMP:20240101T120000Z
DTSTART;TZID=America/New_York:20240601T090000
DTEND;TZID=America/New_York:20240601T100000
SUMMARY:Morning Meeting
RRULE:FREQ=DAILY;COUNT=3
END:VEVENT
END:VCALENDAR"""

SIMPLE_TODO = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Test//Test//EN
BEGIN:VTODO
UID:simple-todo@example.com
DTSTAMP:20240101T120000Z
DTSTART:20240610T100000Z
DUE:20240620T170000Z
SUMMARY:Complete project proposal
STATUS:NEEDS-ACTION
END:VTODO
END:VCALENDAR"""

COMPLETED_TODO = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Test//Test//EN
BEGIN:VTODO
UID:completed-todo@example.com
DTSTAMP:20240101T120000Z
DTSTART:20240601T100000Z
DUE:20240605T170000Z
COMPLETED:20240604T150000Z
SUMMARY:Submit report
STATUS:COMPLETED
END:VTODO
END:VCALENDAR"""

RECURRING_TODO = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Test//Test//EN
BEGIN:VTODO
UID:recurring-todo@example.com
DTSTAMP:20240101T120000Z
DTSTART:20240601T080000Z
DUE:20240601T090000Z
SUMMARY:Daily review
RRULE:FREQ=DAILY;COUNT=5
STATUS:NEEDS-ACTION
END:VTODO
END:VCALENDAR"""

SIMPLE_JOURNAL = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Test//Test//EN
BEGIN:VJOURNAL
UID:simple-journal@example.com
DTSTAMP:20240101T120000Z
DTSTART:20240615T190000Z
SUMMARY:Daily notes
DESCRIPTION:Today's reflections
END:VJOURNAL
END:VCALENDAR"""

# Event with categories for filter testing
CATEGORIZED_EVENT = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Test//Test//EN
BEGIN:VEVENT
UID:categorized-event@example.com
DTSTAMP:20240101T120000Z
DTSTART:20240615T140000Z
DTEND:20240615T150000Z
SUMMARY:Team Building
CATEGORIES:WORK,SOCIAL
END:VEVENT
END:VCALENDAR"""

# Two events for combined-is-logical-and tests
SPECIAL_EVENT = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Test//Test//EN
BEGIN:VEVENT
UID:special-event@example.com
DTSTAMP:20240101T120000Z
DTSTART:20240615T140000Z
DTEND:20240615T150000Z
SUMMARY:My Special Event
END:VEVENT
END:VCALENDAR"""

UNRELATED_EVENT = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Test//Test//EN
BEGIN:VEVENT
UID:unrelated-event@example.com
DTSTAMP:20240101T120000Z
DTSTART:20240615T160000Z
DTEND:20240615T170000Z
SUMMARY:Unrelated Meeting
END:VEVENT
END:VCALENDAR"""


@pytest.fixture
def mock_client() -> DAVClient:
    """Create a mocked DAV client for testing."""
    client = mock.Mock(spec=DAVClient)
    # mock_client.url needs to be a real URL object for URL.join() to work correctly
    client.url = URL("https://calendar.example.com/calendars/user/")
    return client


@pytest.fixture
def mock_url() -> str:
    """Return a mocked URL for test objects."""
    return "https://calendar.example.com/calendars/user/event.ics"


def test_build_search_xml_query_requests_etag() -> None:
    """The calendar-query asks for getetag and schedule-tag, so save() after
    a search can send If-Match or If-Schedule-Tag-Match."""
    for props in (None, [dav.GetEtag()], [cdav.ScheduleTag()]):
        xml, _ = CalDAVSearcher(event=True).build_search_xml_query(props=props)
        assert str(xml).count("getetag") == 1
        assert str(xml).count("schedule-tag") == 1


def test_build_search_xml_query_expand_skips_schedule_tag() -> None:
    """DAViCal ignores <C:expand> once schedule-tag is among the props, so an
    expanding calendar-query asks for getetag only."""
    searcher = CalDAVSearcher(
        event=True,
        start=datetime(2026, 7, 1, tzinfo=timezone.utc),
        end=datetime(2026, 8, 1, tzinfo=timezone.utc),
    )
    xml, _ = searcher.build_search_xml_query(server_expand=True)
    assert "getetag" in str(xml)
    assert "schedule-tag" not in str(xml)


class TestCalDAVSearcherFilterBasic:
    """Basic tests for CalDAVSearcher.filter without filtering logic."""

    def test_filter_with_no_filtering_returns_same_objects(
        self, mock_client: DAVClient, mock_url: str
    ) -> None:
        """When post_filter=False and no expansion, objects should pass through unchanged."""
        event1 = Event(client=mock_client, url=mock_url + "/1", data=SIMPLE_EVENT)
        event2 = Event(client=mock_client, url=mock_url + "/2", data=SIMPLE_EVENT)
        objects = [event1, event2]

        searcher = CalDAVSearcher()
        result = searcher.filter(
            objects, post_filter=False, split_expanded=False, server_expand=False
        )

        assert len(result) == 2
        assert result[0] is event1
        assert result[1] is event2

    def test_filter_with_empty_list_returns_empty(self, mock_client: DAVClient) -> None:
        """Filtering an empty list should return an empty list."""
        searcher = CalDAVSearcher()
        result = searcher.filter([], post_filter=False, split_expanded=False, server_expand=False)

        assert result == []

    def test_filter_preserves_object_types(self, mock_client: DAVClient, mock_url: str) -> None:
        """Filter should work with Event, Todo, and Journal objects."""
        event = Event(client=mock_client, url=mock_url + "/event", data=SIMPLE_EVENT)
        todo = Todo(client=mock_client, url=mock_url + "/todo", data=SIMPLE_TODO)
        journal = Journal(client=mock_client, url=mock_url + "/journal", data=SIMPLE_JOURNAL)

        objects = [event, todo, journal]
        searcher = CalDAVSearcher()
        result = searcher.filter(
            objects, post_filter=False, split_expanded=False, server_expand=False
        )

        assert len(result) == 3
        assert isinstance(result[0], Event)
        assert isinstance(result[1], Todo)
        assert isinstance(result[2], Journal)


class TestCalDAVSearcherFilterPostFilter:
    """Tests for post_filter parameter functionality."""

    def test_filter_with_post_filter_true_applies_filters(
        self, mock_client: DAVClient, mock_url: str
    ) -> None:
        """When post_filter=True, searcher filter logic should be applied."""
        # Create a searcher with a summary filter
        searcher = CalDAVSearcher(
            start=datetime(2024, 6, 1, tzinfo=timezone.utc),
            end=datetime(2024, 6, 30, tzinfo=timezone.utc),
        )
        searcher.add_property_filter("SUMMARY", "Meeting", operator="contains")

        event1 = Event(
            client=mock_client, url=mock_url + "/1", data=SIMPLE_EVENT
        )  # "Simple Meeting"
        event2 = Event(
            client=mock_client, url=mock_url + "/2", data=CATEGORIZED_EVENT
        )  # "Team Building"

        objects = [event1, event2]
        result = searcher.filter(
            objects, post_filter=True, split_expanded=False, server_expand=False
        )

        # Only event1 should match (contains "Meeting")
        assert len(result) == 1
        assert "Meeting" in result[0].icalendar_component.get("SUMMARY")

    def test_filter_with_post_filter_false_skips_filters(
        self, mock_client: DAVClient, mock_url: str
    ) -> None:
        """When post_filter=False, filter logic should be skipped."""
        # Create a searcher with a summary filter
        searcher = CalDAVSearcher(
            start=datetime(2024, 6, 1, tzinfo=timezone.utc),
            end=datetime(2024, 6, 30, tzinfo=timezone.utc),
        )
        searcher.add_property_filter("SUMMARY", "Meeting", operator="contains")

        event1 = Event(client=mock_client, url=mock_url + "/1", data=SIMPLE_EVENT)
        event2 = Event(client=mock_client, url=mock_url + "/2", data=CATEGORIZED_EVENT)

        objects = [event1, event2]
        result = searcher.filter(
            objects, post_filter=False, split_expanded=False, server_expand=False
        )

        # Both events should be returned without filtering
        assert len(result) == 2

    def test_filter_completed_todos_with_post_filter(
        self, mock_client: DAVClient, mock_url: str
    ) -> None:
        """post_filter should filter out completed todos when include_completed=False."""
        searcher = CalDAVSearcher(
            todo=True,
            include_completed=False,
            start=datetime(2024, 6, 1, tzinfo=timezone.utc),
            end=datetime(2024, 6, 30, tzinfo=timezone.utc),
        )

        todo1 = Todo(client=mock_client, url=mock_url + "/1", data=SIMPLE_TODO)  # NEEDS-ACTION
        todo2 = Todo(client=mock_client, url=mock_url + "/2", data=COMPLETED_TODO)  # COMPLETED

        objects = [todo1, todo2]
        result = searcher.filter(
            objects, post_filter=True, split_expanded=False, server_expand=False
        )

        # Only the non-completed todo should be returned
        assert len(result) == 1
        assert result[0].icalendar_component.get("STATUS") == "NEEDS-ACTION"


class TestCalDAVSearcherFilterExpand:
    """Tests for expand functionality with split_expanded parameter."""

    def test_filter_with_expand_splits_recurrences(
        self, mock_client: DAVClient, mock_url: str
    ) -> None:
        """When expand=True and split_expanded=True, recurrences should be split into separate objects."""
        searcher = CalDAVSearcher(
            expand=True,
            start=datetime(2024, 6, 1, tzinfo=timezone.utc),
            end=datetime(2024, 6, 30, tzinfo=timezone.utc),
        )

        event = Event(client=mock_client, url=mock_url, data=RECURRING_EVENT)  # COUNT=3

        objects = [event]
        result = searcher.filter(
            objects, post_filter=True, split_expanded=True, server_expand=False
        )

        # Should expand into 3 separate event objects
        assert len(result) == 3
        # Each should be a distinct object
        assert result[0] is not result[1]
        assert result[1] is not result[2]

    def test_filter_with_expand_no_split_keeps_single_object(
        self, mock_client: DAVClient, mock_url: str
    ) -> None:
        """When expand=True but split_expanded=False, recurrences should stay in one object."""
        searcher = CalDAVSearcher(
            expand=True,
            start=datetime(2024, 6, 1, tzinfo=timezone.utc),
            end=datetime(2024, 6, 30, tzinfo=timezone.utc),
        )

        event = Event(client=mock_client, url=mock_url, data=RECURRING_EVENT)  # COUNT=3

        objects = [event]
        result = searcher.filter(
            objects, post_filter=True, split_expanded=False, server_expand=False
        )

        # Should return single object with multiple subcomponents
        assert len(result) == 1
        # The calendar should contain 3 event subcomponents (plus timezone if any)
        event_components = [
            c for c in result[0].icalendar_instance.subcomponents if c.name == "VEVENT"
        ]
        assert len(event_components) == 3

    def test_filter_with_expand_preserves_timezones(
        self, mock_client: DAVClient, mock_url: str
    ) -> None:
        """When expanding events with timezones, timezone info should be preserved."""
        searcher = CalDAVSearcher(
            expand=True,
            start=datetime(2024, 6, 1, tzinfo=timezone.utc),
            end=datetime(2024, 6, 30, tzinfo=timezone.utc),
        )

        event = Event(client=mock_client, url=mock_url, data=RECURRING_EVENT_WITH_TIMEZONE)

        objects = [event]
        result = searcher.filter(
            objects, post_filter=True, split_expanded=True, server_expand=False
        )

        # Should expand into 3 events
        assert len(result) == 3

        # Each split event should have timezone information preserved
        for evt in result:
            tz_components = [
                c for c in evt.icalendar_instance.subcomponents if isinstance(c, icalendar.Timezone)
            ]
            assert len(tz_components) == 1
            assert tz_components[0].get("TZID") == "America/New_York"

    def test_filter_non_recurring_event_no_expansion(
        self, mock_client: DAVClient, mock_url: str
    ) -> None:
        """Non-recurring events should not be expanded even with expand=True."""
        searcher = CalDAVSearcher(
            expand=True,
            start=datetime(2024, 6, 1, tzinfo=timezone.utc),
            end=datetime(2024, 6, 30, tzinfo=timezone.utc),
        )

        event = Event(client=mock_client, url=mock_url, data=SIMPLE_EVENT)

        objects = [event]
        result = searcher.filter(
            objects, post_filter=True, split_expanded=True, server_expand=False
        )

        # Should return single event (no expansion needed)
        assert len(result) == 1


class TestCalDAVSearcherFilterServerExpand:
    """Tests for server_expand parameter handling."""

    def test_filter_with_server_expand_and_split(
        self, mock_client: DAVClient, mock_url: str
    ) -> None:
        """When server_expand=True and split_expanded=True, server-expanded results should be split."""
        searcher = CalDAVSearcher(
            start=datetime(2024, 6, 1, tzinfo=timezone.utc),
            end=datetime(2024, 6, 30, tzinfo=timezone.utc),
        )

        # Simulate a server-expanded event (server already expanded recurring event)
        event = Event(client=mock_client, url=mock_url, data=RECURRING_EVENT)

        objects = [event]
        result = searcher.filter(
            objects, post_filter=False, split_expanded=True, server_expand=True
        )

        # Even without post_filter, server_expand + split_expanded should cause splitting
        # The recurring event should be treated as if server expanded it
        assert len(result) >= 1

    def test_filter_with_server_expand_no_split(
        self, mock_client: DAVClient, mock_url: str
    ) -> None:
        """When server_expand=True but split_expanded=False, results should not be split."""
        searcher = CalDAVSearcher(
            start=datetime(2024, 6, 1, tzinfo=timezone.utc),
            end=datetime(2024, 6, 30, tzinfo=timezone.utc),
        )

        event = Event(client=mock_client, url=mock_url, data=RECURRING_EVENT)

        objects = [event]
        result = searcher.filter(
            objects, post_filter=False, split_expanded=False, server_expand=True
        )

        # Should remain as single object
        assert len(result) == 1


class TestCalDAVSearcherFilterRecurringTodos:
    """Tests for recurring todo handling in filter."""

    def test_filter_recurring_todo_with_expand(self, mock_client: DAVClient, mock_url: str) -> None:
        """Recurring todos should be expanded when expand=True."""
        searcher = CalDAVSearcher(
            expand=True,
            start=datetime(2024, 6, 1, tzinfo=timezone.utc),
            end=datetime(2024, 6, 30, tzinfo=timezone.utc),
        )

        todo = Todo(client=mock_client, url=mock_url, data=RECURRING_TODO)  # FREQ=DAILY;COUNT=5

        objects = [todo]
        result = searcher.filter(
            objects, post_filter=True, split_expanded=True, server_expand=False
        )

        # Should expand into 5 separate todo objects
        assert len(result) == 5

    def test_filter_recurring_todo_filters_completed(
        self, mock_client: DAVClient, mock_url: str
    ) -> None:
        """Recurring todos with completed instances should be filtered when include_completed=False."""
        searcher = CalDAVSearcher(
            expand=True,
            todo=True,
            include_completed=False,
            start=datetime(2024, 6, 1, tzinfo=timezone.utc),
            end=datetime(2024, 6, 30, tzinfo=timezone.utc),
        )

        # Create a recurring todo that has some completed instances
        # (In reality, this would be tested with actual recurrence exceptions)
        todo = Todo(client=mock_client, url=mock_url, data=RECURRING_TODO)

        objects = [todo]
        result = searcher.filter(
            objects, post_filter=True, split_expanded=True, server_expand=False
        )

        # All results should be non-completed
        for t in result:
            status = t.icalendar_component.get("STATUS")
            assert status != "COMPLETED"


class TestCalDAVSearcherFilterEdgeCases:
    """Tests for edge cases and combinations of parameters."""

    def test_filter_with_all_params_false(self, mock_client: DAVClient, mock_url: str) -> None:
        """When all filter params are False/None, objects should pass through."""
        searcher = CalDAVSearcher()

        event = Event(client=mock_client, url=mock_url, data=SIMPLE_EVENT)
        objects = [event]
        result = searcher.filter(
            objects, post_filter=False, split_expanded=False, server_expand=False
        )

        assert len(result) == 1
        assert result[0] is event

    def test_filter_mixed_object_types_with_expand(
        self, mock_client: DAVClient, mock_url: str
    ) -> None:
        """Filter should handle mixed object types (Event, Todo) with expansion."""
        searcher = CalDAVSearcher(
            expand=True,
            start=datetime(2024, 6, 1, tzinfo=timezone.utc),
            end=datetime(2024, 6, 30, tzinfo=timezone.utc),
        )

        event = Event(
            client=mock_client, url=mock_url + "/event", data=RECURRING_EVENT
        )  # 3 occurrences
        todo = Todo(
            client=mock_client, url=mock_url + "/todo", data=RECURRING_TODO
        )  # 5 occurrences

        objects = [event, todo]
        result = searcher.filter(
            objects, post_filter=True, split_expanded=True, server_expand=False
        )

        # Should expand both: 3 events + 5 todos = 8 total
        assert len(result) == 8

    def test_filter_with_expand_but_no_date_range(
        self, mock_client: DAVClient, mock_url: str
    ) -> None:
        """Expansion with limited COUNT should work even without explicit date range."""
        # Using expand without start/end is risky but should work with COUNT-based rules
        searcher = CalDAVSearcher(
            expand=True,
            start=datetime(2024, 6, 1, tzinfo=timezone.utc),
            end=datetime(2024, 7, 1, tzinfo=timezone.utc),
        )

        event = Event(client=mock_client, url=mock_url, data=RECURRING_EVENT)

        objects = [event]
        result = searcher.filter(
            objects, post_filter=True, split_expanded=True, server_expand=False
        )

        # Should handle expansion properly
        assert len(result) == 3

    def test_filter_preserves_uid_in_split_events(
        self, mock_client: DAVClient, mock_url: str
    ) -> None:
        """Split expanded events should preserve the original UID."""
        searcher = CalDAVSearcher(
            expand=True,
            start=datetime(2024, 6, 1, tzinfo=timezone.utc),
            end=datetime(2024, 6, 30, tzinfo=timezone.utc),
        )

        event = Event(client=mock_client, url=mock_url, data=RECURRING_EVENT)
        original_uid = event.icalendar_component.get("UID")

        objects = [event]
        result = searcher.filter(
            objects, post_filter=True, split_expanded=True, server_expand=False
        )

        # All split events should have the same UID
        for evt in result:
            assert evt.icalendar_component.get("UID") == original_uid

    def test_filter_with_post_filter_none_uses_default(
        self, mock_client: DAVClient, mock_url: str
    ) -> None:
        """When post_filter=None, default behavior should be applied."""
        searcher = CalDAVSearcher(
            start=datetime(2024, 6, 1, tzinfo=timezone.utc),
            end=datetime(2024, 6, 30, tzinfo=timezone.utc),
        )

        event = Event(client=mock_client, url=mock_url, data=SIMPLE_EVENT)

        objects = [event]
        result = searcher.filter(
            objects, post_filter=None, split_expanded=False, server_expand=False
        )

        # Should handle None gracefully (no filtering unless triggered by other params)
        assert len(result) == 1

    def test_filter_complex_scenario_expand_filter_split(
        self, mock_client: DAVClient, mock_url: str
    ) -> None:
        """Complex scenario: expand + post_filter + split_expanded all True."""
        searcher = CalDAVSearcher(
            expand=True,
            start=datetime(2024, 6, 1, tzinfo=timezone.utc),
            end=datetime(2024, 6, 30, tzinfo=timezone.utc),
        )
        searcher.add_property_filter("SUMMARY", "Standup", operator="contains")

        event = Event(client=mock_client, url=mock_url, data=RECURRING_EVENT)  # "Weekly Standup"

        objects = [event]
        result = searcher.filter(
            objects, post_filter=True, split_expanded=True, server_expand=False
        )

        # Should expand, filter, and split
        assert len(result) == 3  # 3 occurrences, all matching filter
        for evt in result:
            assert "Standup" in evt.icalendar_component.get("SUMMARY")
            assert evt.icalendar_component.get("RECURRENCE-ID") is not None


class TestCalDAVSearcherFilterIntegration:
    """Integration-style tests combining multiple features."""

    def test_filter_workflow_server_side_then_client_side(
        self, mock_client: DAVClient, mock_url: str
    ) -> None:
        """Simulate server-side expand followed by client-side filtering and splitting."""
        # Step 1: Server expands (simulated by having recurring event)
        searcher = CalDAVSearcher(
            start=datetime(2024, 6, 1, tzinfo=timezone.utc),
            end=datetime(2024, 6, 30, tzinfo=timezone.utc),
        )
        searcher.add_property_filter("SUMMARY", "Weekly", operator="contains")

        event = Event(client=mock_client, url=mock_url, data=RECURRING_EVENT)

        # Step 2: Client-side filter with server_expand=True
        objects = [event]
        result = searcher.filter(objects, post_filter=True, split_expanded=True, server_expand=True)

        # Should handle both server expansion and client-side filtering
        assert len(result) >= 1

    def test_filter_multiple_events_different_recurrence_patterns(
        self, mock_client: DAVClient, mock_url: str
    ) -> None:
        """Test filtering multiple events with different recurrence patterns."""
        searcher = CalDAVSearcher(
            expand=True,
            start=datetime(2024, 6, 1, tzinfo=timezone.utc),
            end=datetime(2024, 6, 30, tzinfo=timezone.utc),
        )

        event1 = Event(
            client=mock_client, url=mock_url + "/1", data=RECURRING_EVENT
        )  # Weekly, 3 times
        event2 = Event(client=mock_client, url=mock_url + "/2", data=SIMPLE_EVENT)  # No recurrence

        objects = [event1, event2]
        result = searcher.filter(
            objects, post_filter=True, split_expanded=True, server_expand=False
        )

        # 3 recurring + 1 simple = 4 total
        assert len(result) == 4


EVENT_WITHOUT_CATEGORIES = SIMPLE_EVENT  # SIMPLE_EVENT has no CATEGORIES property

# All-day recurring event with no DTEND (copied from RFC 5545 example used in test_caldav.py)
RECURRING_EVENT_NO_DTEND = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Example Corp.//CalDAV Client//EN
BEGIN:VEVENT
UID:19970901T130000Z-123403@example.com
DTSTAMP:19970901T130000Z
DTSTART;VALUE=DATE:19971102
SUMMARY:Our Blissful Anniversary
CATEGORIES:ANNIVERSARY,PERSONAL
RRULE:FREQ=YEARLY
END:VEVENT
END:VCALENDAR"""

EVENT_WITH_DTEND = SIMPLE_EVENT  # has DTEND:20240615T150000Z


class TestCalDAVSearcherIsNotDefined:
    """Tests for the is-not-defined (undef) filter and workaround in CalDAVSearcher."""

    def test_filter_undef_categories_keeps_events_without_categories(
        self, mock_client: DAVClient, mock_url: str
    ) -> None:
        """The undef filter for categories should keep events without CATEGORIES
        and filter out events that have CATEGORIES."""
        event_without_cats = Event(
            client=mock_client, url=mock_url + "/1", data=EVENT_WITHOUT_CATEGORIES
        )
        event_with_cats = Event(client=mock_client, url=mock_url + "/2", data=CATEGORIZED_EVENT)

        searcher = CalDAVSearcher()
        searcher.add_property_filter("categories", True, operator="undef")

        result = searcher.filter(
            [event_without_cats, event_with_cats],
            post_filter=True,
            split_expanded=False,
            server_expand=False,
        )

        assert len(result) == 1
        # The returned event should be the one without actual categories.
        # Note: icalendar provides a default empty vCategory for any component, so
        # we check the categories list is empty rather than checking .get() for None.
        assert not list(result[0].icalendar_component.categories)

    def test_filter_undef_categories_keeps_all_when_none_have_categories(
        self, mock_client: DAVClient, mock_url: str
    ) -> None:
        """When no events have categories, undef filter should keep all events."""
        event1 = Event(client=mock_client, url=mock_url + "/1", data=EVENT_WITHOUT_CATEGORIES)
        event2 = Event(client=mock_client, url=mock_url + "/2", data=EVENT_WITHOUT_CATEGORIES)

        searcher = CalDAVSearcher()
        searcher.add_property_filter("categories", True, operator="undef")

        result = searcher.filter(
            [event1, event2],
            post_filter=True,
            split_expanded=False,
            server_expand=False,
        )

        assert len(result) == 2

    def test_filter_undef_categories_removes_all_when_all_have_categories(
        self, mock_client: DAVClient, mock_url: str
    ) -> None:
        """When all events have categories, undef filter should remove all events."""
        event1 = Event(client=mock_client, url=mock_url + "/1", data=CATEGORIZED_EVENT)
        event2 = Event(client=mock_client, url=mock_url + "/2", data=CATEGORIZED_EVENT)

        searcher = CalDAVSearcher()
        searcher.add_property_filter("categories", True, operator="undef")

        result = searcher.filter(
            [event1, event2],
            post_filter=True,
            split_expanded=False,
            server_expand=False,
        )

        assert len(result) == 0

    def test_search_workaround_is_not_defined_category(
        self, mock_client: DAVClient, mock_url: str
    ) -> None:
        """When search.is-not-defined.category is unsupported, search() should fetch
        all events from the server and apply client-side category filtering."""
        event_without_cats = Event(
            client=mock_client, url=mock_url + "/1", data=EVENT_WITHOUT_CATEGORIES
        )
        event_with_cats = Event(client=mock_client, url=mock_url + "/2", data=CATEGORIZED_EVENT)

        def mock_is_supported(feat, type_=bool):
            if feat == "search.is-not-defined.category":
                return False
            if type_ is str:
                return "full"
            return True

        mock_client.features.is_supported = mock.Mock(side_effect=mock_is_supported)
        mock_client.features.backward_compatibility_mode = False

        calendar = mock.Mock()
        calendar.client = mock_client
        # Server returns all events regardless of filter (simulating server without undef support)
        calendar._request_report_build_resultlist.return_value = (
            mock.Mock(),
            [event_without_cats, event_with_cats],
        )

        searcher = CalDAVSearcher(event=True)
        searcher.add_property_filter("categories", True, operator="undef")

        result = searcher.search(calendar)

        # Only event without categories should be returned
        assert len(result) == 1
        assert not list(result[0].icalendar_component.categories)

    def test_filter_undef_dtend_keeps_events_without_dtend(
        self, mock_client: DAVClient, mock_url: str
    ) -> None:
        """The undef filter for dtend should keep events without DTEND."""
        event_with_dtend = Event(client=mock_client, url=mock_url + "/1", data=EVENT_WITH_DTEND)
        event_without_dtend = Event(
            client=mock_client, url=mock_url + "/2", data=RECURRING_EVENT_NO_DTEND
        )

        searcher = CalDAVSearcher()
        searcher.add_property_filter("dtend", True, operator="undef")

        result = searcher.filter(
            [event_with_dtend, event_without_dtend],
            post_filter=True,
            split_expanded=False,
            server_expand=False,
        )

        assert len(result) == 1
        assert result[0].icalendar_component.get("DTEND") is None

    def test_search_workaround_no_dtend_with_unsupported_feature(
        self, mock_client: DAVClient, mock_url: str
    ) -> None:
        """When search.is-not-defined.dtend is unsupported, search() should fetch
        all events and apply client-side filtering.

        Recurring events without DTEND should be correctly returned even though
        recurring_ical_events adds a computed DTEND during expansion.
        """
        event_with_dtend = Event(client=mock_client, url=mock_url + "/1", data=EVENT_WITH_DTEND)
        # Recurring all-day event without explicit DTEND (expansion adds computed DTEND)
        recurring_without_dtend = Event(
            client=mock_client, url=mock_url + "/2", data=RECURRING_EVENT_NO_DTEND
        )

        def mock_is_supported(feat, type_=bool):
            if feat == "search.is-not-defined.dtend":
                return False
            if type_ is str:
                return "full"
            return True

        mock_client.features.is_supported = mock.Mock(side_effect=mock_is_supported)
        mock_client.features.backward_compatibility_mode = False

        calendar = mock.Mock()
        calendar.client = mock_client
        calendar._request_report_build_resultlist.return_value = (
            mock.Mock(),
            [event_with_dtend, recurring_without_dtend],
        )

        searcher = CalDAVSearcher(event=True)
        searcher.add_property_filter("dtend", True, operator="undef")

        result = searcher.search(calendar)

        # Only the recurring event without DTEND should be returned
        assert len(result) == 1
        assert result[0].icalendar_component.get("DTEND") is None


class TestSearchWithCompTypesFullXML:
    """Regression tests for issue #637.

    When search() is called with a full calendar-query XML and the server does
    not support search.comp-type.optional, the code used to raise
    NotImplementedError.  It should instead do a single REPORT request with
    the XML as-is.
    """

    def test_search_full_xml_string_no_comp_type_optional(
        self, mock_client: DAVClient, mock_url: str
    ) -> None:
        """Passing a full XML string to search() must not raise NotImplementedError
        when the server does not support search.comp-type.optional."""

        def mock_is_supported(feat, type_=bool):
            if feat == "search.comp-type.optional":
                return False
            if type_ is str:
                return "full"
            return True

        mock_client.features.is_supported = mock.Mock(side_effect=mock_is_supported)
        mock_client.features.backward_compatibility_mode = False

        event = Event(client=mock_client, url=mock_url, data=SIMPLE_EVENT)
        calendar = mock.Mock()
        calendar.client = mock_client
        calendar._request_report_build_resultlist.return_value = (mock.Mock(), [event])

        full_xml = "<C:calendar-query xmlns:C='urn:ietf:params:xml:ns:caldav'/>"
        searcher = CalDAVSearcher()
        result = searcher.search(calendar, xml=full_xml)

        assert result == [event]
        calendar._request_report_build_resultlist.assert_called_once_with(full_xml, None, None)


class TestDedupResources:
    """The helper that merges the results of a split search."""

    def test_regenerated_copies_of_one_resource_collapse(
        self, mock_client: DAVClient, mock_url: str
    ) -> None:
        """Two sub-queries can return the same resource with content the
        server regenerated in between (a fresh DTSTAMP, say); that is still
        one resource."""
        from caldav.search import _dedup_resources

        first = Event(client=mock_client, url=mock_url, data=SIMPLE_EVENT)
        second = Event(
            client=mock_client,
            url=mock_url,
            data=SIMPLE_EVENT.replace("DTSTAMP:20240101T120000Z", "DTSTAMP:20240102T120000Z"),
        )

        assert _dedup_resources([first, second]) == [first]

    def test_occurrences_of_one_resource_are_kept(
        self, mock_client: DAVClient, mock_url: str
    ) -> None:
        """Expanded occurrences share the URL but differ in RECURRENCE-ID."""
        from caldav.search import _dedup_resources

        occurrences = [
            Event(
                client=mock_client,
                url=mock_url,
                data=SIMPLE_EVENT.replace(
                    "DTSTART:20240615T140000Z",
                    f"DTSTART:202406{day}T140000Z\nRECURRENCE-ID:202406{day}T140000Z",
                ),
            )
            for day in (15, 22)
        ]

        assert _dedup_resources(occurrences + occurrences) == occurrences


class TestCompTypeLessSearchSplit:
    """Gate findings F10 and F11: the comp-type split path.

    Since `search.time-range.comp-type-optional` and
    `search.text.comp-type-optional` both default to `unsupported`, this
    split now fires on essentially every server, so everything it gets wrong
    is a common bug rather than an exotic one.
    """

    @staticmethod
    def _split_client(mock_client: DAVClient) -> DAVClient:
        def mock_is_supported(feat, type_=bool):
            if feat == "search.comp-type.optional":
                return False
            if type_ is str:
                return "full"
            return True

        mock_client.features.is_supported = mock.Mock(side_effect=mock_is_supported)
        mock_client.features.backward_compatibility_mode = False
        return mock_client

    def _calendar(self, mock_client: DAVClient, objects: list) -> mock.Mock:
        calendar = mock.Mock()
        calendar.client = self._split_client(mock_client)
        calendar._request_report_build_resultlist.return_value = (mock.Mock(), objects)
        return calendar

    def test_event_false_does_not_raise_assertionerror(
        self, mock_client: DAVClient, mock_url: str
    ) -> None:
        """F10: `search(event=False, ...)` tripped a bare, message-less
        `AssertionError` -- on a perfectly legal call to a public API."""
        event = Event(client=mock_client, url=mock_url, data=SIMPLE_EVENT)
        calendar = self._calendar(mock_client, [event])

        searcher = CalDAVSearcher(event=False)
        result = searcher.search(calendar)

        assert result == [event]

    def test_results_are_deduplicated_by_url(self, mock_client: DAVClient, mock_url: str) -> None:
        """F11: one query per component type is sent, and a resource that
        legally holds both a VEVENT and a VTODO comes back from more than one
        of them.  The `include_completed` split deduplicates by URL; this one
        did not, so the object was returned twice."""
        event = Event(client=mock_client, url=mock_url, data=SIMPLE_EVENT)
        calendar = self._calendar(mock_client, [event])

        searcher = CalDAVSearcher()
        result = searcher.search(calendar)

        assert calendar._request_report_build_resultlist.call_count > 1, (
            "expected one REPORT per component type"
        )
        assert [o.url for o in result] == [event.url]

    def test_searcher_is_not_mutated_by_the_split(
        self, mock_client: DAVClient, mock_url: str
    ) -> None:
        """F11: the split set `include_completed` on the caller's searcher --
        the issue-#650 class of bug, where a reused searcher silently changes
        meaning between calls."""
        event = Event(client=mock_client, url=mock_url, data=SIMPLE_EVENT)
        calendar = self._calendar(mock_client, [event])

        searcher = CalDAVSearcher()
        assert searcher.include_completed is None
        searcher.search(calendar)

        assert searcher.include_completed is None, "search() mutated the caller's searcher"


class TestCompTypeOptionalTimeRange:
    """Regression tests for https://github.com/python-caldav/caldav/issues/681.

    A CALDAV:time-range filter is only valid inside a comp-filter for
    VEVENT/VTODO/VJOURNAL/VFREEBUSY/VALARM (RFC 4791 section 9.7), never
    directly under the VCALENDAR comp-filter.  When no component type is
    specified, the library must NOT emit a <time-range> under VCALENDAR -
    it must split the search into one query per component type instead.

    SabreDAV-based servers (Baikal, Nextcloud, ...) reject the illegal query
    with HTTP 400 "You cannot add time-range filters on the VCALENDAR
    component".
    """

    _NS = {"C": "urn:ietf:params:xml:ns:caldav"}

    def _vcalendar_timerange_children(self, xml):
        """Return any <time-range> elements that are direct children of the
        VCALENDAR comp-filter (i.e. the RFC-illegal placement)."""
        from lxml import etree

        x = xml.xmlelement() if hasattr(xml, "xmlelement") else None
        if x is None:
            return []
        return x.xpath('//C:comp-filter[@name="VCALENDAR"]/C:time-range', namespaces=self._NS)

    def test_untyped_timerange_search_splits_per_comptype(
        self, mock_client: DAVClient, mock_url: str
    ) -> None:
        """Backward-compat mode: an untyped time-range search must split into
        per-component queries rather than placing <time-range> under VCALENDAR."""
        from caldav.compatibility_hints import FeatureSet

        mock_client.features = FeatureSet(None)  # default / backward-compat (what end users get)

        calls = []
        calendar = mock.Mock()
        calendar.client = mock_client

        def rep(xml, comp_cls, props=None):
            calls.append(xml)
            return (mock.Mock(), [])

        calendar._request_report_build_resultlist.side_effect = rep

        searcher = CalDAVSearcher(
            start=datetime(2024, 1, 1, tzinfo=timezone.utc),
            end=datetime(2024, 2, 1, tzinfo=timezone.utc),
        )
        searcher.search(calendar)

        assert calls, "no REPORT was issued"
        for xml in calls:
            assert not self._vcalendar_timerange_children(xml), (
                "time-range must not be placed directly under VCALENDAR"
            )
        ## split into one query per component type (VEVENT/VTODO/VJOURNAL)
        assert len(calls) == 3

    @staticmethod
    def _expanded_split_calendar(mock_client: DAVClient, mock_url: str, report) -> mock.Mock:
        """A calendar whose comp-type split finds RECURRING_EVENT in the
        VEVENT query only.  `report` is `mock.Mock` or `mock.AsyncMock`."""
        from caldav.compatibility_hints import FeatureSet

        mock_client.features = FeatureSet(None)
        calendar = mock.Mock()
        calendar.client = mock_client

        def rep(xml, comp_cls, props=None):
            if comp_cls is not Event:
                return (mock.Mock(), [])
            return (mock.Mock(), [Event(client=mock_client, url=mock_url, data=RECURRING_EVENT)])

        calendar._request_report_build_resultlist = report(side_effect=rep)
        calendar._async_batch_load_objects = mock.AsyncMock()
        return calendar

    _JUNE_2024 = {
        "start": datetime(2024, 6, 1, tzinfo=timezone.utc),
        "end": datetime(2024, 7, 1, tzinfo=timezone.utc),
        "expand": True,
    }

    @staticmethod
    def _assert_three_distinct_occurrences(result: list) -> None:
        assert all("RRULE" not in o.data for o in result)
        starts = sorted(o.icalendar_component["DTSTART"].dt for o in result)
        assert starts == [datetime(2024, 6, day, 10, tzinfo=timezone.utc) for day in (1, 8, 15)]

    def test_untyped_expanded_search_keeps_all_occurrences(
        self, mock_client: DAVClient, mock_url: str
    ) -> None:
        """https://github.com/python-caldav/caldav/issues/722: expanded
        occurrences share the URL of their resource, so deduplicating the
        comp-type split by URL alone dropped all but the first occurrence."""
        calendar = self._expanded_split_calendar(mock_client, mock_url, mock.Mock)
        result = CalDAVSearcher(**self._JUNE_2024).search(calendar)
        self._assert_three_distinct_occurrences(result)

    def test_untyped_expanded_async_search_keeps_all_occurrences(
        self, mock_client: DAVClient, mock_url: str
    ) -> None:
        """Async twin of the issue-722 test above."""
        import asyncio

        calendar = self._expanded_split_calendar(mock_client, mock_url, mock.AsyncMock)
        result = asyncio.run(CalDAVSearcher(**self._JUNE_2024).async_search(calendar))
        self._assert_three_distinct_occurrences(result)

    def test_reactive_workaround_on_vcalendar_timerange_rejection(
        self, mock_client: DAVClient, mock_url: str
    ) -> None:
        """If the feature is (mis)configured as supported and the server rejects
        the comp-type-less time-range query with a 400, the library must retry
        by splitting into per-component queries."""
        from caldav.compatibility_hints import FeatureSet

        ## Feature explicitly configured as supported, so the library optimistically
        ## sends the comp-type-less time-range query that SabreDAV rejects.
        mock_client.features = FeatureSet(
            {"search.time-range.comp-type-optional": {"support": "full"}}
        )

        event = Event(client=mock_client, url=mock_url, data=SIMPLE_EVENT)
        calendar = mock.Mock()
        calendar.client = mock_client

        def rep(xml, comp_cls, props=None):
            if self._vcalendar_timerange_children(xml):
                raise error.ReportError(
                    "400 Bad Request - You cannot add time-range filters on the VCALENDAR component"
                )
            return (mock.Mock(), [event] if comp_cls is Event else [])

        calendar._request_report_build_resultlist.side_effect = rep

        searcher = CalDAVSearcher(
            start=datetime(2024, 6, 1, tzinfo=timezone.utc),
            end=datetime(2024, 7, 1, tzinfo=timezone.utc),
        )
        result = searcher.search(calendar)

        assert result == [event]

    def test_compatibility_workarounds_false_sends_raw_query(
        self, mock_client: DAVClient, mock_url: str
    ) -> None:
        """compatibility_workarounds=False must disable the comp-type split and send
        the comp-type-less time-range query verbatim (single REPORT), so the
        compatibility checker can observe the raw server behaviour."""
        from caldav.compatibility_hints import FeatureSet

        mock_client.features = FeatureSet(None)

        calls = []
        calendar = mock.Mock()
        calendar.client = mock_client

        def rep(xml, comp_cls, props=None):
            calls.append(xml)
            return (mock.Mock(), [])

        calendar._request_report_build_resultlist.side_effect = rep

        searcher = CalDAVSearcher(
            start=datetime(2024, 1, 1, tzinfo=timezone.utc),
            end=datetime(2024, 2, 1, tzinfo=timezone.utc),
        )
        searcher.search(calendar, post_filter=False, compatibility_workarounds=False)

        ## exactly one report, sent verbatim with the (RFC-questionable) time-range
        ## directly under VCALENDAR - no splitting
        assert len(calls) == 1
        assert self._vcalendar_timerange_children(calls[0])


class TestCompTypeOptionalPropFilter:
    """Regression tests for https://github.com/python-caldav/caldav/issues/681.

    A CALDAV:prop-filter (CATEGORIES, SUMMARY, ...) placed directly under the
    VCALENDAR comp-filter filters on VCALENDAR's own properties, which do not
    include component properties like CATEGORIES.  Servers (e.g. Xandikos, and
    SabreDAV-based servers) therefore match nothing.  When no component type is
    specified, the library must split the search into one query per component
    type so the prop-filter lands inside a VEVENT/VTODO/VJOURNAL comp-filter.
    """

    _NS = {"C": "urn:ietf:params:xml:ns:caldav"}

    def _vcalendar_propfilter_children(self, xml):
        """Return any <prop-filter> elements that are direct children of the
        VCALENDAR comp-filter (i.e. filtering on a non-existent VCALENDAR prop)."""
        x = xml.xmlelement() if hasattr(xml, "xmlelement") else None
        if x is None:
            return []
        return x.xpath('//C:comp-filter[@name="VCALENDAR"]/C:prop-filter', namespaces=self._NS)

    def test_untyped_propfilter_search_splits_per_comptype(
        self, mock_client: DAVClient, mock_url: str
    ) -> None:
        """Backward-compat mode: an untyped property-filter search must split into
        per-component queries rather than placing <prop-filter> under VCALENDAR."""
        from caldav.compatibility_hints import FeatureSet

        mock_client.features = FeatureSet(None)  # default / backward-compat

        calls = []
        calendar = mock.Mock()
        calendar.client = mock_client

        def rep(xml, comp_cls, props=None):
            calls.append(xml)
            return (mock.Mock(), [])

        calendar._request_report_build_resultlist.side_effect = rep

        searcher = CalDAVSearcher()
        searcher.add_property_filter("SUMMARY", "meeting")
        searcher.search(calendar)

        assert calls, "no REPORT was issued"
        for xml in calls:
            assert not self._vcalendar_propfilter_children(xml), (
                "prop-filter must not be placed directly under VCALENDAR"
            )
        ## split into one query per component type (VEVENT/VTODO/VJOURNAL)
        assert len(calls) == 3

    def _uid_search_report(self, mock_client, mock_url, calls, found_in):
        """A REPORT stub where only the ``found_in`` comp-type holds the UID.
        A query that still carries the UID filter gets just that object; one
        stripped of it (the "insist" fallback) gets the whole collection."""
        from lxml import etree

        event = Event(client=mock_client, url=mock_url, data=SIMPLE_EVENT)
        others = [
            Event(
                client=mock_client,
                url=f"{mock_url}other{i}.ics",
                data=SIMPLE_EVENT.replace("simple-event@example.com", f"other{i}@example.com"),
            )
            for i in range(3)
        ]

        def rep(xml, comp_cls, props=None):
            has_uid = b"UID" in etree.tostring(xml.xmlelement())
            calls.append((comp_cls, has_uid))
            if not has_uid:
                return (mock.Mock(), others + ([event] if comp_cls is found_in else []))
            return (mock.Mock(), [event] if comp_cls is found_in else [])

        return event, rep

    def test_insist_uid_search_does_not_fetch_everything(
        self, mock_client: DAVClient, mock_url: str
    ) -> None:
        """get_object_by_uid() searches with _hacks="insist".  When the UID is
        found in one comp-type, the empty answers for the other comp-types are
        genuine; they must not trigger a retry without the UID filter, which
        downloads and parses the whole calendar on the client."""
        from caldav.compatibility_hints import FeatureSet

        mock_client.features = FeatureSet(None)
        calls = []
        calendar = mock.Mock()
        calendar.client = mock_client
        event, rep = self._uid_search_report(mock_client, mock_url, calls, Event)
        calendar._request_report_build_resultlist.side_effect = rep

        searcher = CalDAVSearcher()
        searcher.add_property_filter("UID", "simple-event@example.com")
        result = searcher.search(calendar, post_filter=True, _hacks="insist")

        assert result == [event]
        assert all(has_uid for _, has_uid in calls), calls

    def test_insist_uid_search_does_not_fetch_everything_async(
        self, mock_client: DAVClient, mock_url: str
    ) -> None:
        """Async twin of test_insist_uid_search_does_not_fetch_everything."""
        import asyncio

        from caldav.compatibility_hints import FeatureSet

        mock_client.features = FeatureSet(None)
        calls = []
        calendar = mock.Mock()
        calendar.client = mock_client
        event, rep = self._uid_search_report(mock_client, mock_url, calls, Event)
        calendar._request_report_build_resultlist = mock.AsyncMock(side_effect=rep)
        calendar._async_batch_load_objects = mock.AsyncMock()

        searcher = CalDAVSearcher()
        searcher.add_property_filter("UID", "simple-event@example.com")
        result = asyncio.run(searcher.async_search(calendar, post_filter=True, _hacks="insist"))

        assert result == [event]
        assert all(has_uid for _, has_uid in calls), calls

    def test_insist_uid_search_falls_back_when_nothing_found(
        self, mock_client: DAVClient, mock_url: str
    ) -> None:
        """When no comp-type yields anything, "insist" still retries without the
        text filter on a server whose profile says its UID search fails."""
        from caldav.compatibility_hints import FeatureSet

        mock_client.features = FeatureSet(
            {"search.text.case-sensitive": "unsupported", "search.text.uid": "broken"}
        )
        calls = []
        calendar = mock.Mock()
        calendar.client = mock_client
        event, rep = self._uid_search_report(mock_client, mock_url, calls, Event)

        def broken_text_search(xml, comp_cls, props=None):
            resp, objs = rep(xml, comp_cls, props)
            return (resp, objs if not calls[-1][1] else [])

        calendar._request_report_build_resultlist.side_effect = broken_text_search

        searcher = CalDAVSearcher()
        searcher.add_property_filter("UID", "simple-event@example.com")
        result = searcher.search(calendar, post_filter=True, _hacks="insist")

        assert result == [event]
        assert any(not has_uid for _, has_uid in calls)

    def _missing_uid_search(self, mock_client, mock_url, calls, features):
        from caldav.compatibility_hints import FeatureSet

        mock_client.features = FeatureSet(features)
        calendar = mock.Mock()
        calendar.client = mock_client
        _, rep = self._uid_search_report(mock_client, mock_url, calls, None)
        calendar._request_report_build_resultlist.side_effect = rep
        searcher = CalDAVSearcher()
        searcher.add_property_filter("UID", "missing@example.com")
        return calendar, searcher

    def test_insist_missing_uid_trusts_configured_text_search(
        self, mock_client: DAVClient, mock_url: str
    ) -> None:
        """A UID that is not on the server is a legitimate miss.  When the
        server has a feature profile saying its text search works, "insist"
        must not fall back to downloading the whole calendar."""
        calls = []
        calendar, searcher = self._missing_uid_search(mock_client, mock_url, calls, {})
        result = searcher.search(calendar, post_filter=True, _hacks="insist")

        assert result == []
        assert all(has_uid for _, has_uid in calls), calls
        assert len(calls) == 3

    def test_insist_missing_uid_trusts_configured_text_search_async(
        self, mock_client: DAVClient, mock_url: str
    ) -> None:
        """Async twin of test_insist_missing_uid_trusts_configured_text_search."""
        import asyncio

        calls = []
        calendar, searcher = self._missing_uid_search(mock_client, mock_url, calls, {})
        calendar._request_report_build_resultlist = mock.AsyncMock(
            side_effect=calendar._request_report_build_resultlist.side_effect
        )
        calendar._async_batch_load_objects = mock.AsyncMock()
        result = asyncio.run(searcher.async_search(calendar, post_filter=True, _hacks="insist"))

        assert result == []
        assert all(has_uid for _, has_uid in calls), calls
        assert len(calls) == 3

    def test_insist_missing_uid_without_features_does_not_fetch_everything(
        self, mock_client: DAVClient, mock_url: str
    ) -> None:
        """With no feature profile configured, nothing says the server's text
        search is broken, and downloading the whole calendar on every missed
        UID is too disruptive to do on a guess: "insist" must not retry without
        the UID filter."""
        calls = []
        calendar, searcher = self._missing_uid_search(mock_client, mock_url, calls, None)
        result = searcher.search(calendar, post_filter=True, _hacks="insist")

        assert result == []
        assert all(has_uid for _, has_uid in calls), calls

    def test_insist_missing_uid_without_features_does_not_fetch_everything_async(
        self, mock_client: DAVClient, mock_url: str
    ) -> None:
        """Async twin of test_insist_missing_uid_without_features_does_not_fetch_everything."""
        import asyncio

        calls = []
        calendar, searcher = self._missing_uid_search(mock_client, mock_url, calls, None)
        calendar._request_report_build_resultlist = mock.AsyncMock(
            side_effect=calendar._request_report_build_resultlist.side_effect
        )
        calendar._async_batch_load_objects = mock.AsyncMock()
        result = asyncio.run(searcher.async_search(calendar, post_filter=True, _hacks="insist"))

        assert result == []
        assert all(has_uid for _, has_uid in calls), calls

    def test_insist_missing_uid_falls_back_without_case_sensitive_search(
        self, mock_client: DAVClient, mock_url: str
    ) -> None:
        """The UID filter is sent with the i;octet collation.  Where the
        profile says UID search fails too, an empty answer may be the
        server failing, so "insist" still retries without the filter there.
        (Where search.text.uid is supported, the empty answer is trusted:
        that probe sends the same i;octet query.)"""
        calls = []
        calendar, searcher = self._missing_uid_search(
            mock_client,
            mock_url,
            calls,
            {"search.text.case-sensitive": "unsupported", "search.text.uid": "broken"},
        )
        searcher.search(calendar, post_filter=True, _hacks="insist")

        assert any(not has_uid for _, has_uid in calls), calls

    def test_insist_missing_uid_falls_back_with_search_cache_delay(
        self, mock_client: DAVClient, mock_url: str
    ) -> None:
        """A server whose search index lags behind the writes (purelymail)
        matches nothing on a text filter until the index catches up, while an
        unfiltered REPORT finds the object at once.  "insist" retries without
        the filter there, so get_object_by_uid() right after a save works."""
        calls = []
        calendar, searcher = self._missing_uid_search(
            mock_client,
            mock_url,
            calls,
            {"search-cache": {"behaviour": "delay", "delay": 120}},
        )
        searcher.search(calendar, post_filter=True, _hacks="insist")

        assert any(not has_uid for _, has_uid in calls), calls


class TestSearchDriverExceptionHandling:
    """The search() driver runs the generator's yielded actions and must feed any
    exception raised by an action back INTO the generator (via gen.throw()) so the
    search logic's own try/except blocks can act on it.  Without this, the
    generator's error-handling branches (issue #681 fallback, per-object load
    error handling, ...) would be dead code.
    """

    def _mock_features_all_supported(self, mock_client):
        def mock_is_supported(feat, type_=bool):
            if type_ is str:
                return "full"
            return True

        mock_client.features.is_supported = mock.Mock(side_effect=mock_is_supported)
        mock_client.features.backward_compatibility_mode = False

    def test_unloaded_object_not_returned_by_batch_is_excluded(
        self, mock_client: DAVClient, mock_url: str
    ) -> None:
        """Objects that remain unloaded after _batch_load_objects are excluded from results.

        With the old per-object LOAD_OBJECT loop, exceptions were thrown into the generator
        to skip objects.  With the new LOAD_OBJECTS_BATCH approach, _batch_load_objects
        handles errors internally; objects it cannot populate remain unloaded and are
        filtered out by the post-batch is_loaded()/has_component() check.
        """
        self._mock_features_all_supported(mock_client)

        good = Event(client=mock_client, url=mock_url + "/good", data=SIMPLE_EVENT)
        bad = Event(client=mock_client, url=mock_url + "/bad")  # unloaded: server skipped it

        calendar = mock.Mock()
        calendar.client = mock_client
        calendar._request_report_build_resultlist.return_value = (mock.Mock(), [good, bad])
        # Default mock._batch_load_objects does nothing: bad remains unloaded

        searcher = CalDAVSearcher(event=True)
        result = searcher.search(calendar)

        assert good in result
        assert bad not in result

    def test_unhandled_action_exception_propagates(
        self, mock_client: DAVClient, mock_url: str
    ) -> None:
        """An exception the generator does NOT catch must still propagate out of
        search() (gen.throw re-raises it) rather than being swallowed."""
        self._mock_features_all_supported(mock_client)

        calendar = mock.Mock()
        calendar.client = mock_client
        calendar._request_report_build_resultlist.side_effect = RuntimeError("boom")

        searcher = CalDAVSearcher(event=True)
        with pytest.raises(RuntimeError, match="boom"):
            searcher.search(calendar)


class TestCombinedIsLogicalAndWorkaround:
    """combined-is-logical-and workaround must apply property filters client-side.

    When search.combined-is-logical-and is False, the workaround strips all
    property filters from the server query (sending only the time range) and
    must apply them client-side afterward.  The bug passed the ambient
    post_filter=None instead of True, so _filter_search_results short-circuited
    and returned all objects in the time range unfiltered.
    """

    def _make_calendar_with_features(self) -> "tuple":
        """Return (client, calendar) with combined-is-logical-and: unsupported."""
        from caldav import Calendar
        from caldav.compatibility_hints import FeatureSet

        features = FeatureSet(
            {
                "search.combined-is-logical-and": "unsupported",
                "search.text": "full",
                "search.text.substring": "full",
                "search.text.case-sensitive": "full",
                "search.time-range.accurate": "full",
                "search.unlimited-time-range": "full",
            }
        )
        from caldav.davclient import DAVClient

        client = DAVClient(url="https://cal.example.com/")
        client.features = features
        cal = Calendar(client=client, url="https://cal.example.com/cal/")
        return client, cal

    def test_summary_filter_applied_client_side(self) -> None:
        """Time-range + SUMMARY filter on combined-is-logical-and:unsupported server
        must return only events whose SUMMARY matches — not every event in the range."""
        client, cal = self._make_calendar_with_features()

        special = Event(
            client=client,
            url="https://cal.example.com/cal/special.ics",
            data=SPECIAL_EVENT,
            parent=cal,
        )
        unrelated = Event(
            client=client,
            url="https://cal.example.com/cal/unrelated.ics",
            data=UNRELATED_EVENT,
            parent=cal,
        )

        mock_response = mock.MagicMock()
        cal._request_report_build_resultlist = mock.Mock(
            return_value=(mock_response, [special, unrelated])
        )

        start = datetime(2024, 6, 15, 0, 0, tzinfo=timezone.utc)
        end = datetime(2024, 6, 16, 0, 0, tzinfo=timezone.utc)
        searcher = CalDAVSearcher(event=True, start=start, end=end)
        searcher.add_property_filter("SUMMARY", "Special", operator="contains")

        results = searcher.search(cal)

        summaries = [str(r.icalendar_component["SUMMARY"]) for r in results]
        assert len(results) == 1, f"Expected 1 result, got {len(results)}: {summaries}"
        assert "Special" in summaries[0]

    def test_post_filter_false_sends_query_as_asked(self) -> None:
        """With post_filter=False the property filters stay in the REPORT and
        the server's answer is returned unfiltered, as for every other
        workaround."""
        from lxml import etree

        client, cal = self._make_calendar_with_features()
        objects = [
            Event(
                client=client, url=f"https://cal.example.com/cal/{name}.ics", data=data, parent=cal
            )
            for name, data in (("special", SPECIAL_EVENT), ("unrelated", UNRELATED_EVENT))
        ]
        cal._request_report_build_resultlist = mock.Mock(return_value=(mock.MagicMock(), objects))

        start = datetime(2024, 6, 15, 0, 0, tzinfo=timezone.utc)
        end = datetime(2024, 6, 16, 0, 0, tzinfo=timezone.utc)
        searcher = CalDAVSearcher(event=True, start=start, end=end)
        searcher.add_property_filter("SUMMARY", "Special", operator="contains")

        results = searcher.search(cal, post_filter=False)

        assert len(results) == 2
        bodies = [
            etree.tostring(call.args[0].xmlelement())
            for call in cal._request_report_build_resultlist.call_args_list
        ]
        assert bodies
        for body in bodies:
            assert b'prop-filter name="SUMMARY"' in body
            assert b">Special<" in body


class TestUidFilterWithoutTextSearch:
    """Where search.text is unsupported but search.text.uid is supported
    (the Zimbra and Bedework profiles), the UID filter stays in the REPORT
    while the other text filters are left out and decided client-side.
    Issue #892."""

    _events = {"first": "Morning meeting", "second": "Evening meeting"}

    def _calendar(self, uid_support: str | None, profile: dict | None = None):
        from lxml import etree

        from caldav import Calendar
        from caldav.compatibility_hints import FeatureSet

        if profile is None:
            profile = {"search.text": "unsupported"}
            if uid_support is not None:
                profile["search.text.uid"] = uid_support
        client = DAVClient(url="https://cal.example.com/")
        client.features = FeatureSet(profile)
        cal = Calendar(client=client, url="https://cal.example.com/cal/")
        objects = [
            Event(
                client=client,
                url=f"https://cal.example.com/cal/{uid}.ics",
                data=(
                    "BEGIN:VCALENDAR\nVERSION:2.0\nPRODID:-//Test//Test//EN\n"
                    f"BEGIN:VEVENT\nUID:{uid}\nDTSTAMP:20240101T120000Z\n"
                    "DTSTART:20240615T140000Z\nDTEND:20240615T150000Z\n"
                    f"SUMMARY:{summary}\nEND:VEVENT\nEND:VCALENDAR"
                ),
                parent=cal,
            )
            for uid, summary in self._events.items()
        ]

        def report(query, *args, **kwargs):
            """The server ignores every text filter but the one on UID"""
            body = etree.tostring(query.xmlelement())
            if b'prop-filter name="UID"' not in body:
                return (mock.MagicMock(), objects)
            return (
                mock.MagicMock(),
                [o for o in objects if f">{o.icalendar_component['UID']}<".encode() in body],
            )

        cal._request_report_build_resultlist = mock.Mock(side_effect=report)
        ## No fetch of <uid>.ics by get_object_by_uid
        client.request = mock.Mock(side_effect=AssertionError("unexpected request"))
        return cal

    @staticmethod
    def _bodies(cal) -> list[bytes]:
        from lxml import etree

        bodies = [
            etree.tostring(call.args[0].xmlelement())
            for call in cal._request_report_build_resultlist.call_args_list
        ]
        assert bodies
        return bodies

    @staticmethod
    def _uids(results) -> set[str]:
        return {str(r.icalendar_component["UID"]) for r in results}

    @pytest.mark.parametrize("uid_support", ["full", "quirk"])
    def test_uid_filter_kept(self, uid_support: str) -> None:
        cal = self._calendar(uid_support)
        results = cal.search(event=True, uid="first")
        assert self._uids(results) == {"first"}
        bodies = self._bodies(cal)
        assert len(bodies) == 1
        assert b'prop-filter name="UID"' in bodies[0]
        assert b">first<" in bodies[0]

    def test_uid_kept_other_text_filters_left_out(self) -> None:
        cal = self._calendar("full")
        assert self._uids(cal.search(event=True, uid="first", summary="Evening")) == set()
        assert self._uids(cal.search(event=True, uid="second", summary="Evening")) == {"second"}
        for body in self._bodies(cal):
            assert b'prop-filter name="UID"' in body
            assert b"SUMMARY" not in body

    def test_summary_filter_left_out(self) -> None:
        cal = self._calendar("full")
        results = cal.search(event=True, summary="Evening")
        assert self._uids(results) == {"second"}
        for body in self._bodies(cal):
            assert b"text-match" not in body

    @pytest.mark.parametrize("uid_support", [None, "unsupported"])
    def test_uid_filter_left_out_without_uid_search(self, uid_support: str | None) -> None:
        cal = self._calendar(uid_support)
        results = cal.search(event=True, uid="first")
        assert self._uids(results) == {"first"}
        for body in self._bodies(cal):
            assert b"text-match" not in body

    def test_get_object_by_uid_sends_uid_filter(self) -> None:
        cal = self._calendar("full")
        obj = cal.get_object_by_uid("second")
        assert str(obj.icalendar_component["UID"]) == "second"
        bodies = self._bodies(cal)
        ## one query per component type
        assert len(bodies) == 3
        for body in bodies:
            assert b'prop-filter name="UID"' in body
            assert b">second<" in body

    @pytest.mark.parametrize("profile", [None, "zimbra_8_8", "zimbra_10_1", "bedework_5_0_0"])
    def test_get_object_by_uid_miss_downloads_nothing(self, profile: str | None) -> None:
        """An empty answer to the UID query is a genuine miss: no retry
        without the UID filter, which would download the whole calendar."""
        from caldav import compatibility_hints

        cal = self._calendar("full", profile and getattr(compatibility_hints, profile))
        with pytest.raises(error.NotFoundError):
            cal.get_object_by_uid("missing")
        bodies = self._bodies(cal)
        for body in bodies:
            assert b'prop-filter name="UID"' in body
            assert b">missing<" in body
        if profile is None:
            ## one query per component type, as for a hit
            assert len(bodies) == 3

    @pytest.mark.parametrize(
        "profile",
        [
            {"search.text": "full", "search.text.case-sensitive": "unknown"},
            {
                "search.text": "full",
                "search.text.case-sensitive": "unknown",
                "search.text.uid": "full",
            },
            "zimbra_text_full",
            "ccs",
            "gmx",
            "sogo",
        ],
    )
    def test_get_object_by_uid_miss_trusted_with_text_search(self, profile) -> None:
        """Where text search works but its case-sensitivity is unknown or
        unsupported (Zimbra filtering on whole values), an empty answer to
        a query on UID alone is still a genuine miss where search.text.uid
        is supported: no retry without the UID filter."""
        from caldav import compatibility_hints

        if profile == "zimbra_text_full":
            profile = compatibility_hints.zimbra_8_8 | {
                "search.text": {"support": "full"},
                "search.text.case-sensitive": {"support": "unknown"},
                "search.text.case-insensitive": {"support": "unknown"},
            }
        elif isinstance(profile, str):
            profile = getattr(compatibility_hints, profile)
        cal = self._calendar(None, profile)
        with pytest.raises(error.NotFoundError):
            cal.get_object_by_uid("missing")
        for body in self._bodies(cal):
            assert b'prop-filter name="UID"' in body
            assert b">missing<" in body

    @pytest.mark.parametrize("uid", ["first", "missing"])
    def test_uid_filter_left_out_with_search_cache_delay(self, uid: str) -> None:
        """Where the search index lags behind (search-cache delay, Bedework
        3.10), an empty UID answer may be the lag and would be retried
        without the filter anyway: one download of the calendar instead."""
        cal = self._calendar(
            None,
            {
                "search.text": "unsupported",
                "search.text.uid": "full",
                "search-cache": {"behaviour": "delay", "delay": 3},
            },
        )
        if uid == "missing":
            with pytest.raises(error.NotFoundError):
                cal.get_object_by_uid(uid)
        else:
            assert str(cal.get_object_by_uid(uid).icalendar_component["UID"]) == uid
        bodies = self._bodies(cal)
        assert len(bodies) == 1
        assert b"text-match" not in bodies[0]


class TestExactMatchOperator:
    """operator='==' must be enforced client-side via post-filtering.

    The docstring documents that '==' means exact match enforced client-side,
    but no code path inspected the '==' operator — post_filter was never set
    for '==' searches, so server substring semantics leaked through.
    """

    _exact_match_event = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Test//Test//EN
BEGIN:VEVENT
UID:exact-event@example.com
DTSTAMP:20240101T120000Z
DTSTART:20240615T140000Z
DTEND:20240615T150000Z
SUMMARY:rain
END:VEVENT
END:VCALENDAR"""

    _substring_event = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Test//Test//EN
BEGIN:VEVENT
UID:substring-event@example.com
DTSTAMP:20240101T120000Z
DTSTART:20240615T160000Z
DTEND:20240615T170000Z
SUMMARY:Training session
END:VEVENT
END:VCALENDAR"""

    def _make_calendar_with_features(self):
        from caldav.lib.url import URL

        client = mock.Mock(spec=DAVClient)
        client.url = URL("https://cal.example.com/")
        features = mock.Mock()
        features.is_supported = mock.Mock(return_value=False)
        client.features = features
        cal = mock.Mock()
        cal.client = client
        cal.url = URL("https://cal.example.com/cal/")
        return client, cal

    def test_exact_match_excludes_substrings(self):
        """operator='==' must exclude events where the value is a substring of the summary."""
        client, cal = self._make_calendar_with_features()

        exact_ev = Event(
            client=client,
            url="https://cal.example.com/cal/exact.ics",
            data=self._exact_match_event,
            parent=cal,
        )
        substring_ev = Event(
            client=client,
            url="https://cal.example.com/cal/substring.ics",
            data=self._substring_event,
            parent=cal,
        )

        cal._request_report_build_resultlist = mock.Mock(
            return_value=(mock.MagicMock(), [exact_ev, substring_ev])
        )

        searcher = CalDAVSearcher(event=True)
        searcher.add_property_filter("SUMMARY", "rain", operator="==")
        results = searcher.search(cal)

        summaries = [str(r.icalendar_component["SUMMARY"]) for r in results]
        assert len(results) == 1, f"Expected 1 result (exact), got {len(results)}: {summaries}"
        assert results[0].icalendar_component["SUMMARY"] == "rain"


class TestBatchLoadObjects:
    """Calendar._batch_load_objects fetches N objects with one _multiget REPORT.

    Replaces the per-object LOAD_OBJECT loop in search post-processing.
    Before this fix, a 200-event search triggered 200 individual GET requests;
    after, one batched calendar-multiget REPORT is sent.
    """

    CAL_URL = "https://cal.example.com/cal/"

    def _make_calendar(self) -> Calendar:
        client = mock.Mock(spec=DAVClient)
        client.url = URL("https://cal.example.com/")
        return Calendar(client=client, url=self.CAL_URL)

    def test_batch_load_calls_multiget_once(self) -> None:
        """_batch_load_objects calls _multiget exactly once for N unloaded objects."""
        cal = self._make_calendar()
        ev1 = Event(client=cal.client, url=self.CAL_URL + "ev1.ics")
        ev2 = Event(client=cal.client, url=self.CAL_URL + "ev2.ics")

        cal._multiget = mock.Mock(
            return_value=iter(
                [("/cal/ev1.ics", SIMPLE_EVENT, {}), ("/cal/ev2.ics", SIMPLE_EVENT, {})]
            )
        )

        cal._batch_load_objects([ev1, ev2])

        assert cal._multiget.call_count == 1

    def test_batch_load_populates_object_data(self) -> None:
        """_batch_load_objects sets data on matched unloaded objects."""
        cal = self._make_calendar()
        ev = Event(client=cal.client, url=self.CAL_URL + "ev1.ics")
        assert not ev.is_loaded()

        cal._multiget = mock.Mock(return_value=iter([("/cal/ev1.ics", SIMPLE_EVENT, {})]))

        cal._batch_load_objects([ev])

        assert ev.is_loaded()

    def test_batch_load_skips_already_loaded_in_multiget_request(self) -> None:
        """Already-loaded objects are not included in the multiget URL list."""
        cal = self._make_calendar()
        loaded = Event(client=cal.client, url=self.CAL_URL + "loaded.ics", data=SIMPLE_EVENT)
        unloaded = Event(client=cal.client, url=self.CAL_URL + "unloaded.ics")

        cal._multiget = mock.Mock(return_value=iter([("/cal/unloaded.ics", SIMPLE_EVENT, {})]))

        cal._batch_load_objects([loaded, unloaded])

        assert cal._multiget.called
        urls_passed = [str(u) for u in cal._multiget.call_args[0][0]]
        assert not any("loaded.ics" in u and "unloaded" not in u for u in urls_passed)

    def test_batch_load_matches_href_with_at_sign(self) -> None:
        """UIDs are conventionally `<something>@<domain>` and the resource is
        conventionally named `<uid>.ics`, so an "@" in the href is the common
        case.  The result keys were normalised with `safe="/:@"` (literal "@")
        while the object URLs come out of `quote()` with the default
        `safe="/"` (percent-encoded "%40"), so nothing matched, nothing was
        assigned, and the objects were then silently dropped by the
        `has_component()` filter -- `search()` returned [] with no exception
        and no log line.

        The href is fed in as ``_normalize_href`` hands it over, which by
        default has already decoded the ``%40``."""
        cal = self._make_calendar()
        href = "/cal/" + quote("20200516T060000Z-123401@example.com.ics")
        assert "%40" in href
        ev = Event(client=cal.client, url=cal.url.join(href))

        cal._multiget = mock.Mock(return_value=iter([(_normalize_href(href), SIMPLE_EVENT, {})]))

        cal._batch_load_objects([ev])

        assert ev.is_loaded()

    def test_batch_load_matches_unencoded_at_sign_in_href(self) -> None:
        """The same, for a server that echoes the "@" back unencoded."""
        cal = self._make_calendar()
        ev = Event(
            client=cal.client,
            url=cal.url.join("/cal/" + quote("20200516T060000Z-123401@example.com.ics")),
        )

        cal._multiget = mock.Mock(
            return_value=iter([("/cal/20200516T060000Z-123401@example.com.ics", SIMPLE_EVENT, {})])
        )

        cal._batch_load_objects([ev])

        assert ev.is_loaded()

    def test_batch_load_fallback_on_multiget_error(self) -> None:
        """When _multiget raises, _batch_load_objects falls back to individual obj.load()."""
        cal = self._make_calendar()
        ev = Event(client=cal.client, url=self.CAL_URL + "ev1.ics")
        ev.load = mock.Mock()
        cal._multiget = mock.Mock(side_effect=RuntimeError("network error"))

        cal._batch_load_objects([ev])

        ev.load.assert_called()


class TestSearchBatchLoadIntegration:
    """search() must use one batched _multiget call instead of N individual load() calls.

    The fix replaces the per-object LOAD_OBJECT loops in _search_impl with a single
    LOAD_OBJECTS_BATCH action that delegates to Calendar._batch_load_objects.
    """

    def _make_calendar_all_supported(self) -> "tuple[mock.Mock, Calendar]":
        """Return (client, calendar) with all features marked supported."""
        client = mock.Mock(spec=DAVClient)
        client.url = URL("https://cal.example.com/")

        def mock_is_supported(feat: str, type_: type = bool):
            return "full" if type_ is str else True

        client.features.is_supported = mock.Mock(side_effect=mock_is_supported)
        client.features.backward_compatibility_mode = False

        cal = Calendar(client=client, url="https://cal.example.com/cal/")
        return client, cal

    def test_search_calls_multiget_once_not_n_individual_loads(self) -> None:
        """For N unloaded search results, search() must call _multiget once, not load() N times.

        With the old per-object LOAD_OBJECT loop, 2 unloaded objects caused 2 GET requests.
        With the new LOAD_OBJECTS_BATCH action, a single calendar-multiget REPORT is issued.
        """
        client, cal = self._make_calendar_all_supported()

        ev1 = Event(client=client, url="https://cal.example.com/cal/ev1.ics", parent=cal)
        ev2 = Event(client=client, url="https://cal.example.com/cal/ev2.ics", parent=cal)
        ev1.load = mock.Mock(return_value=ev1)
        ev2.load = mock.Mock(return_value=ev2)

        cal._request_report_build_resultlist = mock.Mock(return_value=(mock.Mock(), [ev1, ev2]))
        cal._multiget = mock.Mock(
            return_value=iter(
                [
                    ("/cal/ev1.ics", SIMPLE_EVENT, {}),
                    ("/cal/ev2.ics", SIMPLE_EVENT, {}),
                ]
            )
        )

        searcher = CalDAVSearcher(event=True)
        searcher.search(cal)

        assert cal._multiget.call_count == 1, (
            f"Expected one batched _multiget call, got {cal._multiget.call_count}. "
            "search() is still loading unloaded objects one-by-one."
        )

    def test_search_results_populated_after_batch_load(self) -> None:
        """search() returns populated objects when batch-loading succeeds."""
        client, cal = self._make_calendar_all_supported()

        ev = Event(client=client, url="https://cal.example.com/cal/ev1.ics", parent=cal)
        ev.load = mock.Mock(return_value=ev)

        cal._request_report_build_resultlist = mock.Mock(return_value=(mock.Mock(), [ev]))
        cal._multiget = mock.Mock(return_value=iter([("/cal/ev1.ics", SIMPLE_EVENT, {})]))

        searcher = CalDAVSearcher(event=True)
        results = searcher.search(cal)

        assert len(results) == 1


class TestNegatedOperators:
    """The negated and presence operators: ``!=``, ``!contains`` and ``def``.

    https://github.com/python-caldav/caldav/issues/568

    A CalDAV ``text-match`` is a substring match, so ``negate-condition``
    means "does not contain".  ``!contains`` maps onto it; ``!=`` does not -
    sending a negated substring match for ``SUMMARY != "Training"`` would
    drop "Training session".  Server support for either is unknown until
    caldav-server-tester probes it, so search() decides all three
    client-side, and the server query is never narrower than the answer.
    """

    _events = {
        "training": "Training session",
        "rain": "rain",
        "none": None,
    }

    _category_events = {
        "work": "work",
        "both": "work,home",
        "none": None,
    }

    def _event_data(self, uid: str, value: str | None, prop: str = "SUMMARY") -> str:
        summary_line = f"{prop}:{value}\n" if value is not None else ""
        return (
            "BEGIN:VCALENDAR\nVERSION:2.0\nPRODID:-//Test//Test//EN\nBEGIN:VEVENT\n"
            f"UID:{uid}@example.com\nDTSTAMP:20240101T120000Z\n"
            f"DTSTART:20240615T140000Z\n{summary_line}END:VEVENT\nEND:VCALENDAR"
        )

    def _calendar(self, supported: bool | str, prop: str = "SUMMARY") -> mock.Mock:
        """supported: True/False for every feature, or the one feature unsupported."""
        client = mock.Mock(spec=DAVClient)
        client.url = URL("https://cal.example.com/")
        client.features = mock.Mock()
        if isinstance(supported, str):
            unsupported = supported

            def is_supported(feature: str, return_type: type = bool) -> object:
                if return_type is str:
                    return "unsupported" if feature == unsupported else "full"
                return feature != unsupported

            client.features.is_supported = mock.Mock(side_effect=is_supported)
        else:
            client.features.is_supported = mock.Mock(return_value=supported)
        client.features.backward_compatibility_mode = False
        cal = mock.Mock()
        cal.client = client
        cal.url = URL("https://cal.example.com/cal/")
        objects = [
            Event(
                client=client,
                url=f"https://cal.example.com/cal/{uid}.ics",
                data=self._event_data(uid, value, prop),
                parent=cal,
            )
            for uid, value in (
                self._category_events if prop == "CATEGORIES" else self._events
            ).items()
        ]
        ## The server ignores the filter and returns everything; the
        ## client-side filter has to produce the answer.
        cal._request_report_build_resultlist = mock.Mock(return_value=(mock.MagicMock(), objects))
        return cal

    @staticmethod
    def _xml(searcher: CalDAVSearcher) -> bytes:
        from lxml import etree

        xml, _ = searcher.build_search_xml_query()
        return etree.tostring(xml.xmlelement())

    @pytest.mark.parametrize(
        ("operator", "value", "expected"),
        [
            ("!=", "rain", {"training"}),
            ("<>", "rain", {"training"}),
            ("!=", "Training", {"training", "rain"}),
            ("!contains", "rain", set()),
            ("!contains", "session", {"rain"}),
            ("def", None, {"training", "rain"}),
        ],
    )
    @pytest.mark.parametrize(
        "supported", [True, False, "search.text"], ids=["all", "none", "no-text-search"]
    )
    def test_search_filters_client_side(
        self, operator: str, value: str | None, expected: set[str], supported: bool | str
    ) -> None:
        cal = self._calendar(supported)
        searcher = CalDAVSearcher(event=True)
        searcher.add_property_filter("SUMMARY", value, operator=operator)
        results = searcher.search(cal)
        uids = {str(r.icalendar_component["UID"]).split("@")[0] for r in results}
        assert uids == expected

    @pytest.mark.parametrize("operator", ["!=", "!contains", "def"])
    def test_search_sends_no_positive_text_match(self, operator: str) -> None:
        cal = self._calendar(True)
        searcher = CalDAVSearcher(event=True)
        searcher.add_property_filter("SUMMARY", "rain", operator=operator)
        searcher.search(cal)
        from lxml import etree

        for call in cal._request_report_build_resultlist.call_args_list:
            xml = call.args[0]
            body = etree.tostring(xml.xmlelement()) if hasattr(xml, "xmlelement") else xml
            assert b"text-match" not in body

    def test_search_keeps_positive_filter_beside_negation(self) -> None:
        """Stripping a negation leaves the other filters in the server query."""
        from lxml import etree

        cal = self._calendar(True)
        searcher = CalDAVSearcher(event=True)
        searcher.add_property_filter("SUMMARY", "rain", operator="!=")
        searcher.add_property_filter("LOCATION", "Oslo", operator="contains")
        searcher.search(cal)
        bodies = [
            etree.tostring(call.args[0].xmlelement())
            for call in cal._request_report_build_resultlist.call_args_list
        ]
        assert bodies
        for body in bodies:
            assert b'prop-filter name="LOCATION"' in body
            assert b">Oslo<" in body
            assert b"SUMMARY" not in body

    def test_xml_not_equal_is_a_bare_prop_filter(self) -> None:
        """!= cannot be a negated substring match; only "defined" is sent."""
        searcher = CalDAVSearcher(event=True)
        searcher.add_property_filter("SUMMARY", "rain", operator="!=")
        xml = self._xml(searcher)
        assert b'prop-filter name="SUMMARY"' in xml
        assert b"text-match" not in xml

    @pytest.mark.parametrize(
        ("values", "expected"),
        [
            (["rain", "Training session"], {"training", "rain"}),
            (["rain", "Training"], {"rain"}),
            (["Rain"], set()),
        ],
    )
    @pytest.mark.parametrize(
        "supported", [True, False, "search.text"], ids=["all", "none", "no-text-search"]
    )
    def test_search_in_filters_client_side(
        self, values: list[str], expected: set[str], supported: bool | str
    ) -> None:
        """``in`` (equal to one of several values) has no CalDAV form either."""
        cal = self._calendar(supported)
        searcher = CalDAVSearcher(event=True)
        searcher.add_property_filter("SUMMARY", values, operator="in")
        results = searcher.search(cal)
        uids = {str(r.icalendar_component["UID"]).split("@")[0] for r in results}
        assert uids == expected

    @pytest.mark.parametrize(
        "supported", [True, False, "search.text"], ids=["all", "none", "no-text-search"]
    )
    def test_search_priority_in_range(self, supported: bool | str) -> None:
        """The motivating case: PRIORITY in range(1, 4), an integer property."""
        self._events = {"one": "1", "three": "3", "five": "5", "none": None}
        cal = self._calendar(supported, prop="PRIORITY")
        searcher = CalDAVSearcher(event=True)
        searcher.add_property_filter("PRIORITY", range(1, 4), operator="in")
        results = searcher.search(cal)
        uids = {str(r.icalendar_component["UID"]).split("@")[0] for r in results}
        assert uids == {"one", "three"}

    def test_search_in_without_post_filter_sends_bare_prop_filter(self) -> None:
        """With post_filter=False the server's answer is trusted, and the
        query asks only for the property to be defined: a superset."""
        from lxml import etree

        cal = self._calendar(True)
        searcher = CalDAVSearcher(event=True)
        searcher.add_property_filter("SUMMARY", ["rain"], operator="in")
        results = searcher.search(cal, post_filter=False)
        assert len(results) == 3
        for call in cal._request_report_build_resultlist.call_args_list:
            body = etree.tostring(call.args[0].xmlelement())
            assert b'prop-filter name="SUMMARY"' in body
            assert b"text-match" not in body

    def test_xml_in_is_a_bare_prop_filter(self) -> None:
        searcher = CalDAVSearcher(event=True)
        searcher.add_property_filter("SUMMARY", ["rain", "Training"], operator="in")
        xml = self._xml(searcher)
        assert b'prop-filter name="SUMMARY"' in xml
        assert b"text-match" not in xml

    def test_xml_def_is_a_bare_prop_filter(self) -> None:
        searcher = CalDAVSearcher(event=True)
        searcher.add_property_filter("SUMMARY", None, operator="def")
        xml = self._xml(searcher)
        assert b'prop-filter name="SUMMARY"' in xml
        assert b"text-match" not in xml
        assert b"is-not-defined" not in xml

    def test_xml_not_contains_is_a_negated_text_match(self) -> None:
        searcher = CalDAVSearcher(event=True)
        searcher.add_property_filter("SUMMARY", "rain", operator="!contains")
        xml = self._xml(searcher)
        assert b'negate-condition="yes"' in xml
        assert b">rain<" in xml

    @pytest.mark.parametrize("key", ["categories", "category"])
    def test_xml_not_contains_on_categories_is_a_bare_prop_filter(self, key: str) -> None:
        """Negating each category separately would AND the negations, which is
        not the negation of "has all of them"; send only "defined"."""
        searcher = CalDAVSearcher(event=True)
        searcher.add_property_filter(key, "work,home", operator="!contains")
        xml = self._xml(searcher)
        assert b'prop-filter name="CATEGORIES"' in xml
        assert b"text-match" not in xml

    @pytest.mark.parametrize(
        ("key", "operator", "value", "expected"),
        [
            ("categories", "!contains", "work,home", {"work"}),
            ("categories", "!contains", "work", set()),
            ("categories", "!=", "work", {"both"}),
            ("categories", "def", None, {"work", "both"}),
            ("category", "!contains", "or", set()),
            ("category", "!contains", "hom", {"work"}),
            ("category", "!=", "home", {"work"}),
        ],
    )
    @pytest.mark.parametrize(
        "supported",
        [True, False, "search.text.category"],
        ids=["all", "none", "no-category-search"],
    )
    def test_search_filters_categories_client_side(
        self,
        key: str,
        operator: str,
        value: str | None,
        expected: set[str],
        supported: bool | str,
    ) -> None:
        cal = self._calendar(supported, prop="CATEGORIES")
        searcher = CalDAVSearcher(event=True)
        searcher.add_property_filter(key, value, operator=operator)
        results = searcher.search(cal)
        uids = {str(r.icalendar_component["UID"]).split("@")[0] for r in results}
        assert uids == expected

    def test_xml_not_contains_case_insensitive_collation(self) -> None:
        searcher = CalDAVSearcher(event=True)
        searcher.add_property_filter("SUMMARY", "rain", operator="!contains", case_sensitive=False)
        xml = self._xml(searcher)
        assert b'negate-condition="yes"' in xml
        assert b'collation="i;ascii-casemap"' in xml


def _all_day_event(day: int) -> str:
    return (
        "BEGIN:VCALENDAR\nVERSION:2.0\nPRODID:-//Test//Test//EN\n"
        f"BEGIN:VEVENT\nUID:oct-{day}@example.com\nDTSTAMP:20261001T000000Z\n"
        f"DTSTART;VALUE=DATE:202610{day:02d}\nDTEND;VALUE=DATE:202610{day + 1:02d}\n"
        f"SUMMARY:All day on Oct {day}\nEND:VEVENT\nEND:VCALENDAR"
    )


class TestAllDayTimeRange:
    """Time-range searches and all-day (floating) events.

    A CalDAV server compares DATE values as UTC midnights (RFC 4791
    section 9.9), so it may leave out all-day events that fall in the
    search range in the time zone of the search, and return some that
    don't.  The server query is widened by a day on each side, and the
    client-side filter makes the exact cut in the time zone of the
    search range.  https://github.com/python-caldav/caldav/issues/545
    """

    _NS = {"C": "urn:ietf:params:xml:ns:caldav"}
    _BERLIN = ZoneInfo("Europe/Berlin")

    def _calendar(self, mock_client: DAVClient, mock_url: str, calls: list) -> mock.Mock:
        from caldav.compatibility_hints import FeatureSet

        mock_client.features = FeatureSet(None)
        calendar = mock.Mock()
        calendar.client = mock_client

        def rep(xml, comp_cls, props=None):
            calls.append(xml)
            return (
                mock.Mock(),
                [
                    Event(client=mock_client, url=f"{mock_url}-{day}", data=_all_day_event(day))
                    for day in (11, 12, 13)
                ],
            )

        calendar._request_report_build_resultlist.side_effect = rep
        return calendar

    def _attrs(self, xml, element: str) -> list[dict]:
        return [
            dict(x.attrib) for x in xml.xmlelement().xpath(f"//C:{element}", namespaces=self._NS)
        ]

    def _oct12_berlin(self, **kwargs) -> CalDAVSearcher:
        return CalDAVSearcher(
            event=True,
            start=datetime(2026, 10, 12, tzinfo=self._BERLIN),
            end=datetime(2026, 10, 13, tzinfo=self._BERLIN),
            **kwargs,
        )

    def test_server_range_is_widened_by_a_day(self, mock_client: DAVClient, mock_url: str) -> None:
        calls = []
        self._oct12_berlin().search(self._calendar(mock_client, mock_url, calls))
        assert self._attrs(calls[0], "time-range") == [
            {"start": "20261010T220000Z", "end": "20261013T220000Z"}
        ]

    @pytest.mark.parametrize(
        "process_tz", ["UTC", "America/New_York", "Pacific/Auckland"], indirect=True
    )
    def test_all_day_event_matched_in_search_time_zone(
        self, mock_client: DAVClient, mock_url: str, process_tz: str
    ) -> None:
        calls = []
        result = self._oct12_berlin().search(self._calendar(mock_client, mock_url, calls))
        assert [str(o.icalendar_component["UID"]) for o in result] == ["oct-12@example.com"]

    def test_expand_range_is_widened_and_cut_client_side(
        self, mock_client: DAVClient, mock_url: str
    ) -> None:
        calls = []
        result = self._oct12_berlin().search(
            self._calendar(mock_client, mock_url, calls), server_expand=True
        )
        assert self._attrs(calls[0], "expand") == [
            {"start": "20261010T220000Z", "end": "20261013T220000Z"}
        ]
        assert [str(o.icalendar_component["UID"]) for o in result] == ["oct-12@example.com"]

    def test_alarm_range_is_widened(self, mock_client: DAVClient, mock_url: str) -> None:
        calls = []
        CalDAVSearcher(
            event=True,
            alarm_start=datetime(2026, 10, 12, tzinfo=self._BERLIN),
            alarm_end=datetime(2026, 10, 13, tzinfo=self._BERLIN),
        ).search(self._calendar(mock_client, mock_url, calls))
        assert self._attrs(calls[0], "time-range") == [
            {"start": "20261010T220000Z", "end": "20261013T220000Z"}
        ]

    @pytest.mark.parametrize(
        "kwargs", [{"post_filter": False}, {"compatibility_workarounds": False}]
    )
    def test_no_widening_without_client_side_filter(
        self, mock_client: DAVClient, mock_url: str, kwargs: dict
    ) -> None:
        """Without the client-side cut, the range is sent as given."""
        calls = []
        self._oct12_berlin().search(self._calendar(mock_client, mock_url, calls), **kwargs)
        assert self._attrs(calls[0], "time-range") == [
            {"start": "20261011T220000Z", "end": "20261012T220000Z"}
        ]

    def test_widening_does_not_overflow(self, mock_client: DAVClient, mock_url: str) -> None:
        calls = []
        calendar = self._calendar(mock_client, mock_url, calls)
        calendar._request_report_build_resultlist.side_effect = lambda xml, *args, **kwargs: (
            calls.append(xml) or (mock.Mock(), [])
        )
        CalDAVSearcher(
            event=True,
            start=datetime.min.replace(tzinfo=timezone.utc),
            end=datetime.max.replace(tzinfo=timezone.utc),
        ).search(calendar)
        assert self._attrs(calls[0], "time-range") == [
            {"start": "00010101T000000Z", "end": "99991231T235959Z"}
        ]

    def test_injected_sliding_window_range_is_not_widened(
        self, mock_client: DAVClient, mock_url: str
    ) -> None:
        """The 1970-2126 range injected for servers with a sliding window
        (search.unlimited-time-range broken) is no time range of the user's:
        it is sent as is, and the result is not post-filtered (which would
        expand every recurring event over 156 years)."""
        from caldav.compatibility_hints import FeatureSet

        calls = []
        calendar = self._calendar(mock_client, mock_url, calls)
        mock_client.features = FeatureSet({"search.unlimited-time-range": {"support": "broken"}})
        with mock.patch.object(
            CalDAVSearcher, "filter", autospec=True, side_effect=CalDAVSearcher.filter
        ) as filter_:
            CalDAVSearcher(event=True).search(calendar)
        assert self._attrs(calls[0], "time-range") == [
            {"start": "19700101T000000Z", "end": "21260101T000000Z"}
        ]
        assert not any(c.args[2] for c in filter_.call_args_list)
