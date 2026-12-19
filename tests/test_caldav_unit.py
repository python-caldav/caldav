#!/usr/bin/env python
"""
Rule: None of the tests in this file should initiate any internet
communication, and there should be no dependencies on a working caldav
server for the tests in this file.  We use the Mock class when needed
to emulate server communication.
"""

import pickle
import struct
from datetime import date, datetime, timedelta, timezone, tzinfo
from typing import Any
from unittest import mock
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import icalendar
import lxml.etree
import pytest

from caldav import (
    Calendar,
    CalendarObjectResource,
    CalendarSet,
    Event,
    FreeBusy,
    Journal,
    Principal,
    Todo,
)
from caldav.collection import SynchronizableCalendarObjectCollection
from caldav.davclient import DAVClient, DAVResponse
from caldav.elements import cdav, dav
from caldav.lib import error
from caldav.lib.python_utilities import to_normal_str, to_wire
from caldav.lib.url import URL

from .multi_home_set_fixtures import MULTI_HOME_SHARED_HOME_FAILURES
from .public_share_fixtures import (
    GMX_LIKE_PRINCIPAL_DEPTH1_XML,
    PUBLIC_SHARE_PRINCIPAL_DEPTH1_XML,
    PUBLIC_SHARE_PRINCIPAL_URL,
    PUBLIC_SHARE_URL,
    public_share_propfind_xml,
)

## Note on the imports - those two lines are equivalent:
# from caldav.objects import foo
# from caldav import foo
## This is due to a line like this in __init__.py:
# from .objects import *
## Said line should be deprecated at some point

## Some example icalendar data partly copied from test_caldav.py
ev1 = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Example Corp.//CalDAV Client//EN
BEGIN:VEVENT
UID:20010712T182145Z-123401@example.com
DTSTAMP:20060712T182145Z
DTSTART:20060714T170000Z
DTEND:20060715T040000Z
SUMMARY:Bastille Day Party
END:VEVENT
END:VCALENDAR
"""

todo = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Example Corp.//CalDAV Client//EN
BEGIN:VTODO
UID:20070313T123432Z-456553@example.com
DTSTAMP:20070313T123432Z
DUE;VALUE=DATE:20070501
SUMMARY:Submit Quebec Income Tax Return for 2006
CLASS:CONFIDENTIAL
CATEGORIES:FAMILY,FINANCE
STATUS:NEEDS-ACTION
END:VTODO
END:VCALENDAR"""

todo_implicit_duration = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Example Corp.//CalDAV Client//EN
BEGIN:VTODO
UID:20070313T123432Z-456553@example.com
DTSTAMP:20070313T123432Z
DTSTART;VALUE=DATE:20070425
DUE;VALUE=DATE:20070501
SUMMARY:Submit Quebec Income Tax Return for 2006
CLASS:CONFIDENTIAL
CATEGORIES:FAMILY,FINANCE
STATUS:NEEDS-ACTION
END:VTODO
END:VCALENDAR"""

todo_explicit_duration = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Example Corp.//CalDAV Client//EN
BEGIN:VTODO
UID:20070313T123432Z-456553@example.com
DTSTAMP:20070313T123432Z
DTSTART:20070425T160000Z
DURATION:P5D
SUMMARY:Submit Quebec Income Tax Return for 2006
CLASS:CONFIDENTIAL
CATEGORIES:FAMILY,FINANCE
STATUS:NEEDS-ACTION
END:VTODO
END:VCALENDAR"""

todo_only_duration = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Example Corp.//CalDAV Client//EN
BEGIN:VTODO
UID:20070313T123432Z-456553@example.com
DTSTAMP:20070313T123432Z
DURATION:P5D
SUMMARY:Submit Quebec Income Tax Return for 2006
CLASS:CONFIDENTIAL
CATEGORIES:FAMILY,FINANCE
STATUS:NEEDS-ACTION
END:VTODO
END:VCALENDAR"""

journal = """
BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Example Corp.//CalDAV Client//EN
BEGIN:VJOURNAL
UID:19970901T130000Z-123405@example.com
DTSTAMP:19970901T130000Z
DTSTART;VALUE=DATE:19970317
SUMMARY:Staff meeting minutes
DESCRIPTION:1. Staff meeting: Participants include Joe\\, Lisa
  and Bob. Aurora project plans were reviewed. There is currently
  no budget reserves for this project. Lisa will escalate to
  management. Next meeting on Tuesday.\n
END:VJOURNAL
END:VCALENDAR
"""

# example from https://datatracker.ietf.org/doc/html/rfc5545
evr = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Example Corp.//CalDAV Client//EN
BEGIN:VEVENT
UID:19970901T130000Z-123403@example.com
DTSTAMP:19970901T130000Z
DTSTART;VALUE=DATE:19971102
SUMMARY:Our Blissful Anniversary
TRANSP:TRANSPARENT
CLASS:CONFIDENTIAL
CATEGORIES:ANNIVERSARY,PERSONAL,SPECIAL OCCASION
RRULE:FREQ=YEARLY
END:VEVENT
END:VCALENDAR"""

todo6 = """
BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Example Corp.//CalDAV Client//EN
BEGIN:VTODO
UID:19920901T130000Z-123408@host.com
DTSTAMP:19920901T130000Z
DTSTART:19920415T133000Z
DUE:19920516T045959Z
SUMMARY:Yearly Income Tax Preparation
RRULE:FREQ=YEARLY
CLASS:CONFIDENTIAL
CATEGORIES:FAMILY,FINANCE
PRIORITY:1
END:VTODO
END:VCALENDAR"""

## Mock response with 2 pending and 2 completed todos, for testing include_completed behavior
## https://github.com/python-caldav/caldav/issues/650
mixed_todos_response = """<d:multistatus xmlns:d="DAV:" xmlns:cal="urn:ietf:params:xml:ns:caldav">
  <d:response>
    <d:href>/calendar/pending1.ics</d:href>
    <d:propstat>
      <d:prop>
        <cal:calendar-data>BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VTODO\r\nUID:pending1\r\nSUMMARY:Pending 1\r\nSTATUS:NEEDS-ACTION\r\nDTSTAMP:20250101T000000Z\r\nEND:VTODO\r\nEND:VCALENDAR\r\n</cal:calendar-data>
      </d:prop>
      <d:status>HTTP/1.1 200 OK</d:status>
    </d:propstat>
  </d:response>
  <d:response>
    <d:href>/calendar/pending2.ics</d:href>
    <d:propstat>
      <d:prop>
        <cal:calendar-data>BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VTODO\r\nUID:pending2\r\nSUMMARY:Pending 2\r\nDTSTAMP:20250101T000000Z\r\nEND:VTODO\r\nEND:VCALENDAR\r\n</cal:calendar-data>
      </d:prop>
      <d:status>HTTP/1.1 200 OK</d:status>
    </d:propstat>
  </d:response>
  <d:response>
    <d:href>/calendar/completed1.ics</d:href>
    <d:propstat>
      <d:prop>
        <cal:calendar-data>BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VTODO\r\nUID:completed1\r\nSUMMARY:Completed 1\r\nSTATUS:COMPLETED\r\nDTSTAMP:20250101T000000Z\r\nCOMPLETED:20250101T120000Z\r\nEND:VTODO\r\nEND:VCALENDAR\r\n</cal:calendar-data>
      </d:prop>
      <d:status>HTTP/1.1 200 OK</d:status>
    </d:propstat>
  </d:response>
  <d:response>
    <d:href>/calendar/completed2.ics</d:href>
    <d:propstat>
      <d:prop>
        <cal:calendar-data>BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VTODO\r\nUID:completed2\r\nSUMMARY:Completed 2\r\nSTATUS:COMPLETED\r\nDTSTAMP:20250101T000000Z\r\nCOMPLETED:20250101T120000Z\r\nEND:VTODO\r\nEND:VCALENDAR\r\n</cal:calendar-data>
      </d:prop>
      <d:status>HTTP/1.1 200 OK</d:status>
    </d:propstat>
  </d:response>
</d:multistatus>"""

## from https://github.com/python-caldav/caldav/issues/495
recurring_task_response = """<d:multistatus xmlns:d="DAV:" xmlns:s="http://sabredav.org/ns" xmlns:cal="urn:ietf:params:xml:ns:caldav" xmlns:cs="http://calendarserver.org/ns/" xmlns:oc="http://owncloud.org/ns" xmlns:nc="http://nextcloud.org/ns">
  <d:response>
    <d:href>/remote.php/dav/calendars/oxi/personal/A9FFE819-5DDB-4947-A09C-308EEE5DA1F9.ics</d:href>
    <d:propstat>
      <d:prop>
        <cal:calendar-data>BEGIN:VCALENDAR
VERSION:2.0
PRODID:+//IDN bitfire.at//ical4android (at.techbee.jtx)
BEGIN:VTODO
DTSTAMP:20250522T075151Z
UID:8a8736b4-bc35-4085-a98b-89c2f52a5c51
SEQUENCE:23
CREATED:20250411T233004Z
LAST-MODIFIED:20250522T075137Z
SUMMARY:Clean Rosie filter
DTSTART;VALUE=DATE:20250415
RRULE:FREQ=WEEKLY;BYDAY=TU,FR
PRIORITY:0
END:VTODO
BEGIN:VTODO
DTSTAMP:20250522T075151Z
UID:8a8736b4-bc35-4085-a98b-89c2f52a5c51
SEQUENCE:1
CREATED:20250411T234336Z
LAST-MODIFIED:20250414T082134Z
SUMMARY:Clean Rosie filter
STATUS:COMPLETED
DTSTART;VALUE=DATE:20250415
RECURRENCE-ID;VALUE=DATE:20250415
COMPLETED:20250414T082134Z
PERCENT-COMPLETE:100
PRIORITY:0
END:VTODO
BEGIN:VTODO
DTSTAMP:20250522T075151Z
UID:8a8736b4-bc35-4085-a98b-89c2f52a5c51
SEQUENCE:1
CREATED:20250411T234336Z
LAST-MODIFIED:20250414T082134Z
SUMMARY:Clean Rosie filter
STATUS:CANCELLED
DTSTART;VALUE=DATE:20250418
RECURRENCE-ID;VALUE=DATE:20250418
PRIORITY:0
END:VTODO
BEGIN:VTODO
DTSTAMP:20250522T075151Z
UID:8a8736b4-bc35-4085-a98b-89c2f52a5c51
SEQUENCE:1
CREATED:20250411T234336Z
LAST-MODIFIED:20250414T082134Z
SUMMARY:Clean Rosie filter
STATUS:CANCELLED
DTSTART;VALUE=DATE:20250422
RECURRENCE-ID;VALUE=DATE:20250422
PRIORITY:0
END:VTODO
BEGIN:VTODO
DTSTAMP:20250522T075151Z
UID:8a8736b4-bc35-4085-a98b-89c2f52a5c51
SEQUENCE:1
CREATED:20250411T234336Z
LAST-MODIFIED:20250425T124511Z
SUMMARY:Clean Rosie filter
STATUS:COMPLETED
DTSTART;VALUE=DATE:20250425
RECURRENCE-ID;VALUE=DATE:20250425
COMPLETED:20250425T124511Z
PERCENT-COMPLETE:100
PRIORITY:0
END:VTODO
BEGIN:VTODO
DTSTAMP:20250522T075151Z
UID:8a8736b4-bc35-4085-a98b-89c2f52a5c51
SEQUENCE:1
CREATED:20250411T234336Z
LAST-MODIFIED:20250425T124511Z
SUMMARY:Clean Rosie filter
STATUS:CANCELLED
DTSTART;VALUE=DATE:20250429
RECURRENCE-ID;VALUE=DATE:20250429
COMPLETED:20250425T124511Z
PERCENT-COMPLETE:100
PRIORITY:0
END:VTODO
BEGIN:VTODO
DTSTAMP:20250522T075151Z
UID:8a8736b4-bc35-4085-a98b-89c2f52a5c51
SEQUENCE:1
CREATED:20250411T234336Z
LAST-MODIFIED:20250502T113705Z
SUMMARY:Clean Rosie filter
STATUS:COMPLETED
DTSTART;VALUE=DATE:20250502
RECURRENCE-ID;VALUE=DATE:20250502
COMPLETED:20250502T113705Z
PERCENT-COMPLETE:100
PRIORITY:0
END:VTODO
END:VCALENDAR
</cal:calendar-data>
      </d:prop>
      <d:status>HTTP/1.1 200 OK</d:status>
    </d:propstat>
  </d:response>
</d:multistatus>
"""


def MockedDAVResponse(text, davclient=None):
    """
    For unit testing - a mocked DAVResponse with some specific content
    """
    resp = mock.MagicMock()
    resp.status_code = 207
    resp.reason = "multistatus"
    resp.headers = {}
    resp.content = text
    return DAVResponse(resp, davclient)


class MockedDAVClient(DAVClient):
    """
    For unit testing - a mocked DAVClient returning some specific content every time
    a request is performed
    """

    def __init__(self, xml_returned):
        self.xml_returned = xml_returned
        DAVClient.__init__(self, url="https://somwhere.in.the.universe.example/some/caldav/root")

    def request(self, *largs, **kwargs):
        return MockedDAVResponse(self.xml_returned)


class GetRefusedDAVClient(DAVClient):
    """
    For unit testing - a mocked DAVClient that refuses a plain GET with 403
    and answers a REPORT with some specific content.  This is the Robur
    shape: the server answers 403 rather than 404 for anything that does
    not exist, but a calendar-multiget REPORT against the existing parent
    collection still reports the missing href.
    """

    def __init__(self, report_xml):
        self.report_xml = report_xml
        DAVClient.__init__(self, url="https://somwhere.in.the.universe.example/some/caldav/root")

    def request(self, *largs, **kwargs):
        raise error.AuthorizationError(url=largs[0] if largs else None, reason="Forbidden")

    def report(self, *largs, **kwargs):
        return MockedDAVResponse(self.report_xml)


class PublicShareDAVClient(DAVClient):
    """
    For unit testing - a mocked DAVClient pointed at a public calendar share,
    recording the PROPFIND requests it receives.
    """

    def __init__(self, principal_depth1_xml=PUBLIC_SHARE_PRINCIPAL_DEPTH1_XML):
        self.principal_depth1_xml = principal_depth1_xml
        self.requests = []
        DAVClient.__init__(self, url=PUBLIC_SHARE_URL)

    def request(self, url, method="GET", body="", headers=None):
        depth = headers["Depth"]
        self.requests.append((str(url), depth))
        return MockedDAVResponse(public_share_propfind_xml(url, depth, self.principal_depth1_xml))


class TestCalDAV:
    """
    Test class for "pure" unit tests (small internal tests, testing that
    a small unit of code works as expected, without any third party
    dependencies, without accessing any caldav server)
    """

    @mock.patch("caldav.davclient.requests.Session.request")
    def testRequestNonAscii(self, mocked):
        """
        ref https://github.com/python-caldav/caldav/issues/83
        """
        mocked().status_code = 200
        mocked().headers = {}
        cal_url = "http://me:hunter2@calendar.møøh.example:80/"
        client = DAVClient(url=cal_url)
        response = client.put("/foo/møøh/bar", "bringebærsyltetøy 北京 пиво", {})
        assert response.status == 200
        assert response.tree is None

        response = client.put(
            "/foo/møøh/bar".encode(),
            "bringebærsyltetøy 北京 пиво".encode(),
            {},
        )
        assert response.status == 200
        assert response.tree is None

    def test_todos_sorts_valid_tasks_before_unparseable_task(self):
        responses = []
        for name, due in [("late", "20070503"), ("bad", "2007-05-02"), ("early", "20070501")]:
            data = todo.replace("20070313T123432Z-456553@example.com", name).replace(
                "20070501", due
            )
            responses.append(f"""<d:response>
  <d:href>/calendar/{name}.ics</d:href>
  <d:propstat><d:prop><cal:calendar-data>{data}</cal:calendar-data></d:prop>
  <d:status>HTTP/1.1 200 OK</d:status></d:propstat>
</d:response>""")
        xml = (
            '<d:multistatus xmlns:d="DAV:" xmlns:cal="urn:ietf:params:xml:ns:caldav">'
            + "".join(responses)
            + "</d:multistatus>"
        )
        calendar = Calendar(MockedDAVClient(xml), url="/calendar/")

        tasks = calendar.todos()

        assert [task.url.path for task in tasks] == [
            "/calendar/early.ics",
            "/calendar/late.ics",
            "/calendar/bad.ics",
        ]

    def testSearchForRecurringTask(self):
        client = MockedDAVClient(recurring_task_response)
        calendar = Calendar(client, url="/calendar/issue491/")
        mytasks = calendar.search(todo=True, expand=False, post_filter=True)
        assert len(mytasks) == 1
        mytasks = calendar.search(
            todo=True,
            expand=True,
            start=datetime(2025, 5, 5),
            end=datetime(2025, 6, 5),
        )
        assert len(mytasks) == 9

        ## It should not include the COMPLETED recurrences
        mytasks = calendar.search(
            todo=True,
            expand=True,
            start=datetime(2025, 1, 1),
            end=datetime(2025, 6, 5),
        )
        assert len(mytasks) == 9

    def testSearchUnrequestedEtag(self):
        """GMX includes getetag in a REPORT reply that asked only for
        calendar-data; it must be cached as text, not as an XML element"""
        xml = """<D:multistatus xmlns:D="DAV:"><D:response>
<D:href>/calendar/test1.ics</D:href><D:propstat><D:prop>
<D:getetag>"z+n+T2Fun"</D:getetag>
<C:calendar-data xmlns:C="urn:ietf:params:xml:ns:caldav">BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//python-caldav//caldav//en_DK
BEGIN:VEVENT
SUMMARY:daily test
DTSTART:20261013T060706Z
DTEND:20261013T070706Z
DTSTAMP:20261011T154549Z
UID:test1
END:VEVENT
END:VCALENDAR
</C:calendar-data></D:prop><D:status>HTTP/1.1 200 OK</D:status>
</D:propstat></D:response></D:multistatus>"""
        client = MockedDAVClient(xml)
        calendar = Calendar(client, url="/calendar/")
        (event,) = calendar.search(event=True)
        assert event.etag == '"z+n+T2Fun"'
        assert event._precondition_headers() == {"if-match": '"z+n+T2Fun"'}

        client = MockedDAVClient(
            xml.replace(
                "<D:prop>",
                '<D:prop><C:schedule-tag xmlns:C="urn:ietf:params:xml:ns:caldav">"s1"</C:schedule-tag>',
            )
        )
        (event,) = Calendar(client, url="/calendar/").search(event=True)
        assert event.schedule_tag == '"s1"'
        assert event._precondition_headers() == {"if-schedule-tag-match": '"s1"'}

    def testSearcherReuseConsistency_Issue650(self):
        """
        Regression test for https://github.com/python-caldav/caldav/issues/650

        A CalDAVSearcher with todo=True and default include_completed (None) should
        return consistent results across multiple search() calls.  Previously, the
        icalendar_searcher library would mutate include_completed from None to False
        during the first search(), changing which code path subsequent calls took.
        """
        client = MockedDAVClient(mixed_todos_response)
        calendar = Calendar(client, url="/calendar/issue650/")

        ## Test 1: searcher with include_completed=None (default) should give consistent results
        searcher = calendar.searcher(todo=True)
        assert searcher.include_completed is None, "include_completed should start as None"

        first_result = searcher.search()
        assert len(first_result) == 2, f"Expected 2 pending todos, got {len(first_result)}"

        ## After calling search(), include_completed must not have been mutated
        assert searcher.include_completed is None, (
            "include_completed was mutated from None during search() - "
            "this breaks reuse of the searcher object (issue #650)"
        )

        second_result = searcher.search()
        assert len(second_result) == 2, (
            f"Second search() call returned {len(second_result)} results, "
            f"expected 2 - inconsistent behavior after searcher reuse (issue #650)"
        )

        ## Test 2: explicit include_completed=False should also give correct results
        searcher_false = calendar.searcher(todo=True, include_completed=False)
        result_false = searcher_false.search()
        assert len(result_false) == 2, (
            f"include_completed=False returned {len(result_false)} results, expected 2"
        )

        ## Test 3: include_completed=True should return all todos
        searcher_true = calendar.searcher(todo=True, include_completed=True)
        result_true = searcher_true.search()
        assert len(result_true) == 4, (
            f"include_completed=True returned {len(result_true)} results, expected 4"
        )

    def testLoadByMultiGet404(self):
        xml = """
<D:multistatus xmlns:D="DAV:">
  <D:response>
    <D:href>/calendars/pythoncaldav-test/20010712T182145Z-123401%40example.com.ics</D:href>
    <D:status>HTTP/1.1 404 Not Found</D:status>
  </D:response>
</D:multistatus>"""
        client = MockedDAVClient(xml)
        calendar = Calendar(client, url="/calendar/issue491/")
        object = Event(url="/calendar/issue491/notfound.ics", parent=calendar)
        with pytest.raises(error.NotFoundError):
            object.load_by_multiget()

    MULTIGET_FOUND = """
<D:multistatus xmlns:D="DAV:" xmlns:C="urn:ietf:params:xml:ns:caldav">
  <D:response>
    <D:href>/calendar/robur/found.ics</D:href>
    <D:propstat>
      <D:prop>
        <C:calendar-data>BEGIN:VCALENDAR
VERSION:2.0
BEGIN:VEVENT
UID:found@example.com
DTSTAMP:20260826T120000Z
DTSTART:20260827T120000Z
SUMMARY:found through multiget
END:VEVENT
END:VCALENDAR
</C:calendar-data>
      </D:prop>
      <D:status>HTTP/1.1 200 OK</D:status>
    </D:propstat>
  </D:response>
</D:multistatus>"""

    MULTIGET_NOT_FOUND = """
<D:multistatus xmlns:D="DAV:">
  <D:response>
    <D:href>/calendar/robur/gone.ics</D:href>
    <D:status>HTTP/1.1 404 Not Found</D:status>
  </D:response>
</D:multistatus>"""

    MULTIGET_FORBIDDEN = """
<D:multistatus xmlns:D="DAV:">
  <D:response>
    <D:href>/calendar/robur/secret.ics</D:href>
    <D:status>HTTP/1.1 403 Forbidden</D:status>
  </D:response>
</D:multistatus>"""

    MULTIGET_ETAG = MULTIGET_FOUND.replace("<D:prop>", '<D:prop><D:getetag>"tag-1"</D:getetag>')

    def testMultigetRequestsEtag(self):
        """The calendar-multiget asks for getetag, so save() after a batch load can send If-Match."""
        root = Calendar(MockedDAVClient(""), url="/calendar/robur/")._build_multiget_root(
            [URL("/calendar/robur/found.ics")]
        )
        assert "getetag" in str(root)
        assert "schedule-tag" in str(root)

    def testMultigetCachesEtag(self):
        calendar = Calendar(MockedDAVClient(self.MULTIGET_ETAG), url="/calendar/robur/")
        (event,) = calendar.multiget([URL("/calendar/robur/found.ics")])
        assert event.etag == '"tag-1"'

        event = Event(url="/calendar/robur/found.ics", parent=calendar)
        event.load_by_multiget()
        assert event.etag == '"tag-1"'

        event = Event(client=calendar.client, url=calendar.url.join("found.ics"), parent=calendar)
        calendar._batch_load_objects([event])
        assert event.etag == '"tag-1"'

    def testMultigetCachesScheduleTag(self):
        """With a Schedule-Tag at hand, save() sends If-Schedule-Tag-Match
        (RFC 6638 section 3.2), so an attendee reply that only changed the
        ETag does not make the update fail."""
        xml = self.MULTIGET_ETAG.replace(
            "<D:prop>", '<D:prop><C:schedule-tag>"stag-1"</C:schedule-tag>'
        )
        calendar = Calendar(MockedDAVClient(xml), url="/calendar/robur/")
        (event,) = calendar.multiget([URL("/calendar/robur/found.ics")])
        assert event.schedule_tag == '"stag-1"'
        assert event._precondition_headers() == {"if-schedule-tag-match": '"stag-1"'}

        event = Event(client=calendar.client, url=calendar.url.join("found.ics"), parent=calendar)
        calendar._batch_load_objects([event])
        assert event.schedule_tag == '"stag-1"'

    def _robur_object(self, report_xml, path):
        client = GetRefusedDAVClient(report_xml)
        calendar = Calendar(client, url="/calendar/robur/")
        return Event(url=path, parent=calendar)

    def testLoadFallsBackToMultigetByDefault(self):
        """A GET refused with 403 is retried as a calendar-multiget REPORT.

        This is what makes Robur look like a well-behaved server from the
        outside: the object is loaded even though the GET was refused.
        """
        object = self._robur_object(self.MULTIGET_FOUND, "/calendar/robur/found.ics")
        object.load()
        assert "found through multiget" in object.data

    def testLoadWithoutMultigetFallbackRaisesTheServersOwnError(self):
        """load(multiget_fallback=False) surfaces what the server actually said.

        Without this, no caller can tell a server that answers 404 from one
        that answers 403 and is rescued by the REPORT - which is precisely
        what "non-existing-raises-not-found" is supposed to describe.
        """
        object = self._robur_object(self.MULTIGET_FOUND, "/calendar/robur/found.ics")
        with pytest.raises(error.AuthorizationError):
            object.load(multiget_fallback=False)

    def testLoadWithoutFallbacksRaisesA404ForAnObjectWithAUid(self):
        """load(fallbacks=False) is the GET and nothing else.

        A 404 for an object that has a UID is otherwise retried as a multiget
        and then as a search by UID - the latter whatever multiget_fallback
        says.  A compatibility checker comparing what a GET returns with what
        a search returns must not get a search for its GET.
        """
        client = DAVClient(url="http://cal.example.com/")
        client.request = mock.Mock(side_effect=error.NotFoundError("404 Not Found"))
        calendar = Calendar(client, url="/calendar/")
        event = Event(client=client, url="/calendar/x.ics", parent=calendar, data=ev1)
        with (
            mock.patch.object(Calendar, "get_object_by_uid") as by_uid,
            mock.patch.object(Event, "load_by_multiget") as multiget,
        ):
            with pytest.raises(error.NotFoundError):
                event.load(fallbacks=False)
        by_uid.assert_not_called()
        multiget.assert_not_called()

    def testLoadWithoutFallbacksRaisesAForbidden(self):
        """fallbacks=False also leaves a refused GET unrescued."""
        object = self._robur_object(self.MULTIGET_FOUND, "/calendar/robur/found.ics")
        with pytest.raises(error.AuthorizationError):
            object.load(fallbacks=False)

    def testTheMultigetFallbackDoesNotLaunderARealForbidden(self):
        """A genuine 403 does not come out of the multiget fallback as a 404.

        The fallback only turns a refused GET into NotFoundError when the
        REPORT itself reports the href as missing: _extract_multiget_results
        raises NotFoundError on an inner 404, and _post_load_by_multiget
        raises it on an empty result set.  An inner 403 hits neither -
        validate_status rejects it, and the caller gets a ResponseError.  So
        "it is forbidden" and "it is not there" stay distinguishable, which
        is why non-existing-raises-not-found can be observed at all.
        """
        object = self._robur_object(self.MULTIGET_FORBIDDEN, "/calendar/robur/secret.ics")
        with pytest.raises(error.ResponseError):
            object.load()

    def testLoadFallsBackToNotFoundWhenTheReportSaysSo(self):
        """A refused GET plus a REPORT reporting an inner 404 gives NotFoundError."""
        object = self._robur_object(self.MULTIGET_NOT_FOUND, "/calendar/robur/gone.ics")
        with pytest.raises(error.NotFoundError):
            object.load()

    def testPropfindResponseLevelNotFound(self):
        """A PROPFIND answered with a response-level 404 must raise NotFoundError.

        RFC 4918 section 14.24 lets a <response> carry either propstat
        elements or a bare <status>, so a server may report "this resource
        does not exist" inside a 207 Multi-Status rather than as a transport
        level 404.  Xandikos does exactly that for PROPFIND on a missing
        collection (while answering REPORT on the very same URL with a plain
        404).  We used to look only at the propstats, find none, and hand the
        caller a None value for every requested property.
        """
        xml = """
<D:multistatus xmlns:D="DAV:">
  <D:response>
    <D:href>/calendars/shouldnotexist/</D:href>
    <D:status>HTTP/1.1 404 Not Found</D:status>
  </D:response>
</D:multistatus>"""
        client = MockedDAVClient(xml)
        calendar = Calendar(client, url="/calendars/shouldnotexist/")
        with pytest.raises(error.NotFoundError):
            calendar.get_display_name()
        with pytest.raises(error.NotFoundError):
            calendar.get_properties([dav.DisplayName()])

    def testPropfindResponseLevelNotFoundOnlyWhenAllAreMissing(self):
        """A 404 for one href among several must NOT raise.

        On a Depth: 1 PROPFIND a single missing child is a normal, expected
        part of the reply - only a reply where nothing at all was found means
        the requested resource is gone.
        """
        xml = """
<D:multistatus xmlns:D="DAV:">
  <D:response>
    <D:href>/calendars/</D:href>
    <D:propstat>
      <D:prop><D:displayname>calendars</D:displayname></D:prop>
      <D:status>HTTP/1.1 200 OK</D:status>
    </D:propstat>
  </D:response>
  <D:response>
    <D:href>/calendars/vanished/</D:href>
    <D:status>HTTP/1.1 404 Not Found</D:status>
  </D:response>
</D:multistatus>"""
        client = MockedDAVClient(xml)
        calendar = Calendar(client, url="/calendars/")
        props = calendar.get_properties([dav.DisplayName()], depth=1)
        assert props[dav.DisplayName.tag] == "calendars"

    @mock.patch("caldav.davclient.requests.Session.request")
    def testRequestCustomHeaders(self, mocked):
        """
        ref https://github.com/python-caldav/caldav/issues/285
        also ref https://github.com/python-caldav/caldav/issues/385
        """
        mocked().status_code = 200
        mocked().headers = {}
        cal_url = "http://me:hunter2@calendar.møøh.example:80/"
        client = DAVClient(
            url=cal_url,
            headers={"X-NC-CalDAV-Webcal-Caching": "On", "User-Agent": "MyCaldavApp"},
        )
        assert client.headers["Content-Type"] == "text/xml"
        assert client.headers["X-NC-CalDAV-Webcal-Caching"] == "On"
        ## User-Agent would be overwritten by some boring default in earlier versions
        assert client.headers["User-Agent"] == "MyCaldavApp"

    @mock.patch("caldav.davclient.requests.Session.request")
    def testRequestUserAgent(self, mocked):
        """
        ref https://github.com/python-caldav/caldav/issues/391
        """
        mocked().status_code = 200
        mocked().headers = {}
        cal_url = "http://me:hunter2@calendar.møøh.example:80/"
        client = DAVClient(
            url=cal_url,
        )
        assert client.headers["Content-Type"] == "text/xml"
        assert client.headers["User-Agent"].startswith("python-caldav/")

    @mock.patch("caldav.davclient.requests.Session.request")
    def testEmptyXMLNoContentLength(self, mocked):
        """
        ref https://github.com/python-caldav/caldav/issues/213
        """
        mocked().status_code = 200
        mocked().headers = {"Content-Type": "text/xml"}
        mocked().content = ""
        response = DAVClient(url="AsdfasDF").request("/")
        assert response.status == 200

    @mock.patch("caldav.davclient.requests.Session.request")
    def testNonValidXMLNoContentLength(self, mocked):
        """
        If XML is expected but nonvalid XML is given, an error should be raised
        """
        mocked().status_code = 200
        mocked().headers = {"Content-Type": "text/xml"}
        mocked().content = "this is not XML"
        client = DAVClient(url="AsdfasDF")
        with pytest.raises(lxml.etree.XMLSyntaxError):
            client.request("/")

    @mock.patch("caldav.davclient.requests.Session.request")
    def testCommunicationDump(self, mocked):
        """
        ref https://github.com/python-caldav/caldav/issues/638
        When PYTHON_CALDAV_COMMDUMP (or debug_dump_communication) is set,
        request/response data should be written to a temp file.
        """
        import glob
        import os
        import tempfile

        mocked().status_code = 200
        mocked().headers = {"Content-Type": "text/plain"}
        mocked().content = b""
        mocked().reason = "OK"
        mocked().reason_phrase = None

        from caldav.lib import error as caldav_error

        old_value = caldav_error.debug_dump_communication
        caldav_error.debug_dump_communication = True
        try:
            client = DAVClient(url="http://test.example.com/")
            before = set(glob.glob(os.path.join(tempfile.gettempdir(), "caldavcomm*")))
            client.request("/")
            after = set(glob.glob(os.path.join(tempfile.gettempdir(), "caldavcomm*")))
            new_files = after - before
            assert len(new_files) == 1
            content = open(list(new_files)[0], "rb").read()
            assert b"GET /" in content
            assert b"200 OK" in content
        finally:
            caldav_error.debug_dump_communication = old_value

    def testPathWithEscapedCharacters(self):
        xml = b"""<D:multistatus xmlns:D="DAV:" xmlns:caldav="urn:ietf:params:xml:ns:caldav" xmlns:cs="http://calendarserver.org/ns/" xmlns:ical="http://apple.com/ns/ical/">
  <D:response xmlns:carddav="urn:ietf:params:xml:ns:carddav" xmlns:cm="http://cal.me.com/_namespace/" xmlns:md="urn:mobileme:davservices">
    <D:href>/some/caldav/root/133bahgr6ohlo9ungq0it45vf8%40group.calendar.google.com/events/</D:href>
    <D:propstat>
      <D:status>HTTP/1.1 200 OK</D:status>
      <D:prop>
        <caldav:supported-calendar-component-set>
          <caldav:comp name="VEVENT"/>
        </caldav:supported-calendar-component-set>
      </D:prop>
    </D:propstat>
  </D:response>
</D:multistatus>"""
        client = MockedDAVClient(xml)
        assert client.calendar(
            url="https://somwhere.in.the.universe.example/some/caldav/root/133bahgr6ohlo9ungq0it45vf8%40group.calendar.google.com/events/"
        ).get_supported_components() == ["VEVENT"]

    def test_get_supported_components_present(self):
        """Test get_supported_components when the property is present in the server response."""
        xml = b"""<multistatus xmlns="DAV:">
  <response xmlns="DAV:">
    <href>/some/caldav/root/testcal/</href>
    <propstat>
      <prop>
        <supported-calendar-component-set xmlns="urn:ietf:params:xml:ns:caldav">
          <comp xmlns="urn:ietf:params:xml:ns:caldav" name="VEVENT"/>
        </supported-calendar-component-set>
      </prop>
      <status>HTTP/1.1 200 OK</status>
    </propstat>
  </response>
</multistatus>"""
        client = MockedDAVClient(xml)
        assert client.calendar(
            url="https://somwhere.in.the.universe.example/some/caldav/root/testcal/"
        ).get_supported_components() == ["VEVENT"]

    def test_get_supported_components_absent(self):
        """RFC 4791 says supported-calendar-component-set is optional.
        When absent, the server MUST accept all component types, and the
        client MUST assume that all component types are accepted.
        Regression for https://github.com/python-caldav/caldav/issues/653"""
        xml = b"""<D:multistatus xmlns:D="DAV:">
  <D:response>
    <D:href>/some/caldav/root/testcal/</D:href>
    <D:propstat>
      <D:status>HTTP/1.1 200 OK</D:status>
      <D:prop/>
    </D:propstat>
  </D:response>
</D:multistatus>"""
        client = MockedDAVClient(xml)
        components = client.calendar(
            url="https://somwhere.in.the.universe.example/some/caldav/root/testcal/"
        ).get_supported_components()
        assert "VEVENT" in components
        assert "VTODO" in components
        assert "VJOURNAL" in components

    def test_get_supported_components_absent_hints(self):
        """When supported-calendar-component-set is absent, the RFC default is filtered
        by compatibility hints: if the server is known not to support VTODO or VJOURNAL,
        those should be excluded from the returned list.
        See https://github.com/python-caldav/caldav/issues/653"""
        from caldav.compatibility_hints import FeatureSet

        xml = b"""<D:multistatus xmlns:D="DAV:">
  <D:response>
    <D:href>/some/caldav/root/testcal/</D:href>
    <D:propstat>
      <D:status>HTTP/1.1 200 OK</D:status>
      <D:prop/>
    </D:propstat>
  </D:response>
</D:multistatus>"""
        client = MockedDAVClient(xml)
        client.features = FeatureSet(
            {
                "save-load.todo": {"support": "unsupported"},
                "save-load.journal": {"support": "unsupported"},
            }
        )
        components = client.calendar(
            url="https://somwhere.in.the.universe.example/some/caldav/root/testcal/"
        ).get_supported_components()
        assert components == ["VEVENT"]

    def testAbsoluteURL(self):
        """Version 0.7.0 does not handle responses with absolute URLs very well, ref https://github.com/python-caldav/caldav/pull/103"""
        ## none of this should initiate any communication
        client = DAVClient(url="http://cal.example.com/")
        principal = Principal(client=client, url="http://cal.example.com/home/bernard/")
        ## now, ask for the calendar_home_set, but first we need to mock up client.propfind
        mocked_response = mock.MagicMock()
        mocked_response.status_code = 207
        mocked_response.reason = "multistatus"
        mocked_response.headers = {}
        mocked_response.content = """
<xml>
<d:multistatus xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">
    <d:response>
        <d:href>http://cal.example.com/home/bernard/</d:href>
        <d:propstat>
            <d:prop>
                <c:calendar-home-set>
                    <d:href>http://cal.example.com/home/bernard/calendars/</d:href>
                </c:calendar-home-set>
            </d:prop>
            <d:status>HTTP/1.1 200 OK</d:status>
        </d:propstat>
    </d:response>
</d:multistatus>
</xml>"""
        mocked_davresponse = DAVResponse(mocked_response)
        client.propfind = mock.MagicMock(return_value=mocked_davresponse)
        bernards_calendars = principal.calendar_home_set
        assert bernards_calendars.url == URL("http://cal.example.com/home/bernard/calendars/")

    def _load(self, only_if_unloaded=True):
        self.data = todo6

    def _batch_load(self, objects):
        ## Search results are batch-loaded via a single calendar-multiget REPORT
        ## (Calendar._batch_load_objects); the mocked server returns no
        ## calendar-data, so inject todo6 here the same way _load does per object.
        for obj in objects:
            obj.data = todo6

    @mock.patch("caldav.collection.Calendar._batch_load_objects", new=_batch_load)
    @mock.patch("caldav.calendarobjectresource.CalendarObjectResource.load", new=_load)
    def testDateSearch(self):
        """
        ## ref https://github.com/python-caldav/caldav/issues/133
        """
        xml = """<xml><multistatus xmlns="DAV:">
<response>
    <href>/principals/calendar/home@petroski.example.com/963/43B060B3-A023-48ED-B9E7-6FFD38D5073E.ics</href>
    <propstat>
      <prop/>
      <status>HTTP/1.1 200 OK</status>
    </propstat>
    <propstat>
      <prop>
        <calendar-data xmlns="urn:ietf:params:xml:ns:caldav"/>
        <expand xmlns="urn:ietf:params:xml:ns:caldav"/>
      </prop>
      <status>HTTP/1.1 404 Not Found</status>
    </propstat>
  </response>
  <response>
    <href>/principals/calendar/home@petroski.example.com/963/114A4E50-8835-42E1-8185-8A97567B5C1A.ics</href>
    <propstat>
      <prop/>
      <status>HTTP/1.1 200 OK</status>
    </propstat>
    <propstat>
      <prop>
        <calendar-data xmlns="urn:ietf:params:xml:ns:caldav"/>
        <expand xmlns="urn:ietf:params:xml:ns:caldav"/>
      </prop>
      <status>HTTP/1.1 404 Not Found</status>
    </propstat>
  </response>
  <response>
    <href>/principals/calendar/home@petroski.example.com/963/C20A8820-7156-4DD2-AD1D-17105D923145.ics</href>
    <propstat>
      <prop/>
      <status>HTTP/1.1 200 OK</status>
    </propstat>
    <propstat>
      <prop>
        <calendar-data xmlns="urn:ietf:params:xml:ns:caldav"/>
        <expand xmlns="urn:ietf:params:xml:ns:caldav"/>
      </prop>
      <status>HTTP/1.1 404 Not Found</status>
    </propstat>
  </response>
</multistatus></xml>
"""
        client = MockedDAVClient(xml)
        calendar = Calendar(client, url="/principals/calendar/home@petroski.example.com/963/")
        ## The results are filtered client-side, so search for tasks (the data
        ## is todo6) in a window covering an occurrence of the yearly todo6.
        with pytest.deprecated_call():
            results = calendar.date_search(
                datetime(2021, 5, 1), datetime(2021, 5, 7), compfilter="VTODO", expand=False
            )
            assert len(results) == 3

    def testCalendar(self):
        """
        Principal.calendar() and CalendarSet.calendar() should create
        Calendar objects without initiating any communication with the
        server.  Calendar.event() should create Event object without
        initiating any communication with the server.
        DAVClient.__init__ also doesn't do any communication
        Principal.__init__ as well, if the principal_url is given
        Principal.calendar_home_set needs to be set or the server will be queried
        """
        cal_url = "http://me:hunter2@calendar.example:80/"
        client = DAVClient(url=cal_url)

        principal = Principal(client, cal_url + "me/")
        principal.calendar_home_set = cal_url + "me/calendars/"
        # calendar_home_set is actually a CalendarSet object
        assert isinstance(principal.calendar_home_set, CalendarSet)
        calendar1 = principal.calendar(name="foo", cal_id="bar")
        calendar2 = principal.calendar_home_set.calendar(name="foo", cal_id="bar")
        calendar3 = principal.calendar(cal_id="bar")
        assert calendar1.url == calendar2.url
        assert calendar1.url == calendar3.url
        assert calendar1.url == "http://calendar.example:80/me/calendars/bar/"

        # principal.calendar_home_set can also be set to an object
        # This should be noop
        principal.calendar_home_set = principal.calendar_home_set
        calendar1 = principal.calendar(name="foo", cal_id="bar")
        assert calendar1.url == calendar2.url

        # When building a calendar from a relative URL and a client,
        # the relative URL should be appended to the base URL in the client
        calendar1 = Calendar(client, "someoneelse/calendars/main_calendar")
        calendar2 = Calendar(
            client,
            "http://me:hunter2@calendar.example:80/someoneelse/calendars/main_calendar",
        )
        assert calendar1.url == calendar2.url

    def test_get_events_icloud(self):
        """
        tests that some XML observed from the icloud returns 0 events found.
        """
        xml = """
<multistatus xmlns="DAV:">
  <response>
    <href>/17149682/calendars/testcalendar-485d002e-31b9-4147-a334-1d71503a4e2c/</href>
    <propstat>
      <prop>    </prop>
      <status>HTTP/1.1 200 OK</status>
    </propstat>
    <propstat>
      <prop>
        <calendar-data xmlns="urn:ietf:params:xml:ns:caldav"/>
      </prop>
      <status>HTTP/1.1 404 Not Found</status>
    </propstat>
  </response>
</multistatus>
        """
        client = MockedDAVClient(xml)
        calendar = Calendar(
            client,
            url="/17149682/calendars/testcalendar-485d002e-31b9-4147-a334-1d71503a4e2c/",
        )
        assert len(calendar.get_events()) == 0

    def test_get_calendars(self):
        xml = """
<D:multistatus xmlns:D="DAV:">
  <D:response>
    <D:href>/dav/testuser%40example.com/</D:href>
    <D:propstat>
      <D:status>HTTP/1.1 200 OK</D:status>
      <D:prop>
        <D:resourcetype>
          <D:collection/>
        </D:resourcetype>
        <D:displayname>USER_ROOT</D:displayname>
      </D:prop>
    </D:propstat>
  </D:response>
  <D:response>
    <D:href>/dav/testuser%40example.com/Inbox/</D:href>
    <D:propstat>
      <D:status>HTTP/1.1 200 OK</D:status>
      <D:prop>
        <D:resourcetype>
          <D:collection/>
          <C:schedule-inbox xmlns:C="urn:ietf:params:xml:ns:caldav"/>
        </D:resourcetype>
        <D:displayname>Inbox</D:displayname>
      </D:prop>
    </D:propstat>
  </D:response>
  <D:response>
    <D:href>/dav/testuser%40example.com/Emailed%20Contacts/</D:href>
    <D:propstat>
      <D:status>HTTP/1.1 200 OK</D:status>
      <D:prop>
        <D:resourcetype>
          <D:collection/>
          <C:addressbook xmlns:C="urn:ietf:params:xml:ns:carddav"/>
        </D:resourcetype>
        <D:displayname>Emailed Contacts</D:displayname>
      </D:prop>
    </D:propstat>
  </D:response>
  <D:response>
    <D:href>/dav/testuser%40example.com/Calendarc5f1a47c-2d92-11e3-b654-0016eab36bf4.ics</D:href>
    <D:propstat>
      <D:status>HTTP/1.1 200 OK</D:status>
      <D:prop>
        <D:resourcetype/>
        <D:displayname>Calendarc5f1a47c-2d92-11e3-b654-0016eab36bf4.ics</D:displayname>
      </D:prop>
    </D:propstat>
  </D:response>
  <D:response>
    <D:href>/dav/testuser%40example.com/Yep/</D:href>
    <D:propstat>
      <D:status>HTTP/1.1 200 OK</D:status>
      <D:prop>
        <D:resourcetype>
          <D:collection/>
          <C:calendar xmlns:C="urn:ietf:params:xml:ns:caldav"/>
        </D:resourcetype>
        <D:displayname>Yep</D:displayname>
      </D:prop>
    </D:propstat>
  </D:response>
</D:multistatus>
"""
        client = MockedDAVClient(xml)
        calendar_home_set = CalendarSet(client, url="/dav/testuser%40example.com/")
        assert len(calendar_home_set.get_calendars()) == 1

    def test_get_calendars_keeps_the_listed_properties(self):
        """
        The calendar-list PROPFIND asks for the component set and the ctag
        too; each Calendar keeps what was answered in its props, so a client
        needs no second PROPFIND per calendar.  A property answered 404 is
        left out, so it is still fetched when asked for.
        """
        xml = """
<D:multistatus xmlns:D="DAV:" xmlns:C="urn:ietf:params:xml:ns:caldav"
               xmlns:CS="http://calendarserver.org/ns/">
  <D:response>
    <D:href>/dav/user/tasks/</D:href>
    <D:propstat>
      <D:status>HTTP/1.1 200 OK</D:status>
      <D:prop>
        <D:resourcetype><D:collection/><C:calendar/></D:resourcetype>
        <D:displayname>Tasks</D:displayname>
        <C:supported-calendar-component-set><C:comp name="VTODO"/></C:supported-calendar-component-set>
        <CS:getctag>ctag-1</CS:getctag>
      </D:prop>
    </D:propstat>
  </D:response>
  <D:response>
    <D:href>/dav/user/plain/</D:href>
    <D:propstat>
      <D:status>HTTP/1.1 200 OK</D:status>
      <D:prop>
        <D:resourcetype><D:collection/><C:calendar/></D:resourcetype>
      </D:prop>
    </D:propstat>
    <D:propstat>
      <D:status>HTTP/1.1 404 Not Found</D:status>
      <D:prop>
        <D:displayname/>
        <C:supported-calendar-component-set/>
      </D:prop>
    </D:propstat>
  </D:response>
</D:multistatus>
"""
        sccs = cdav.SupportedCalendarComponentSet.tag
        client = MockedDAVClient(xml)
        from_set = CalendarSet(client, url="/dav/user/").get_calendars()
        listing = client.propfind("/dav/user/", props=client.CALENDAR_LIST_PROPS, depth=1)
        from_client = client._build_calendars_from_propfind(listing)
        for tasks, plain in (from_set, from_client):
            assert tasks.props[sccs] == ["VTODO"]
            assert tasks.props["{http://calendarserver.org/ns/}getctag"] == "ctag-1"
            assert tasks.props[dav.DisplayName.tag] == "Tasks"
            assert sccs not in plain.props
            assert dav.DisplayName.tag not in plain.props

        ## use_cached answers from the listing; without it, or with nothing
        ## listed, the server is asked as before
        tasks, plain = from_set
        with mock.patch.object(client, "request", side_effect=AssertionError("asked")):
            assert tasks.get_supported_components(use_cached=True) == ["VTODO"]
        with mock.patch.object(client, "request", wraps=client.request) as request:
            tasks.get_supported_components()
            plain.get_supported_components(use_cached=True)
        assert request.call_count == 2

    def test_get_calendars_client_url_is_calendar_without_home_set(self):
        """
        No calendar-home-set and no calendars below the principal: the
        calendar at the client URL is returned (Nextcloud public share).
        """
        client = PublicShareDAVClient()
        principal = Principal(client=client, url=PUBLIC_SHARE_PRINCIPAL_URL)
        calendars = client.get_calendars(principal)
        assert [str(c.url) for c in calendars] == [PUBLIC_SHARE_URL + "/"]

    def test_get_calendars_without_home_set_prefers_principal(self):
        """
        A synthetic no-home response has calendars below the principal: those
        are returned and the client URL is not queried.
        """
        client = PublicShareDAVClient(principal_depth1_xml=GMX_LIKE_PRINCIPAL_DEPTH1_XML)
        principal = Principal(client=client, url=PUBLIC_SHARE_PRINCIPAL_URL)
        calendars = client.get_calendars(principal)
        assert [str(c.url) for c in calendars] == [PUBLIC_SHARE_PRINCIPAL_URL + "work/"]
        assert all(PUBLIC_SHARE_URL not in url for url, _ in client.requests)

    def test_missing_home_set_uses_principal_without_discovery_for_lookup_and_creation(self):
        """A missing home is the principal itself when discovery cannot use depth 1."""
        client = DAVClient(url="https://cal.example.com/dav/")
        principal = Principal(client=client, url="https://cal.example.com/dav/principals/user/")
        original_client_url = str(client.url)

        with (
            mock.patch.object(principal, "get_property", return_value=None) as get_property,
            mock.patch.object(
                principal,
                "get_calendars",
                side_effect=AssertionError("missing-home access must not discover calendars"),
            ) as get_calendars,
            mock.patch.object(Calendar, "_create", autospec=True),
        ):
            looked_up = principal.calendar(cal_id="work")
            created = principal.make_calendar(cal_id="new")

        assert str(looked_up.url) == str(principal.url) + "work/"
        assert str(created.parent.url) == str(principal.url)
        assert principal._calendar_home_set is not None
        get_property.assert_called_once()
        get_calendars.assert_not_called()
        assert str(client.url) == original_client_url

    def test_xml_parsing(self):
        """
        DAVResponse has quite some code to parse the XML received from the
        server.  This test contains real XML received from various
        caldav servers, and the expected result from the parse
        methods.
        """
        xml = """
<multistatus xmlns="DAV:">
  <response xmlns="DAV:">
    <href>/</href>
    <propstat>
      <prop>
        <current-user-principal xmlns="DAV:">
          <href xmlns="DAV:">/17149682/principal/</href>
        </current-user-principal>
      </prop>
      <status>HTTP/1.1 200 OK</status>
    </propstat>
  </response>
</multistatus>
"""
        expected_result = {"/": {"{DAV:}current-user-principal": "/17149682/principal/"}}

        assert (
            MockedDAVResponse(xml).expand_simple_props(props=[dav.CurrentUserPrincipal()])
            == expected_result
        )

        ## This duplicated response is observed in the real world -
        ## see https://github.com/python-caldav/caldav/issues/136
        ## (though I suppose there was an email address instead of
        ## simply "frank", the XML I got was obfuscated)
        xml = """<multistatus xmlns="DAV:">
  <response>
    <href>/principals/users/frank/</href>
    <propstat>
      <prop>
        <current-user-principal>
          <href>/principals/users/frank/</href>
        </current-user-principal>
      </prop>
      <status>HTTP/1.1 200 OK</status>
    </propstat>
  </response>
  <response>
    <href>/principals/users/frank/</href>
    <propstat>
      <prop>
        <current-user-principal>
          <href>/principals/users/frank/</href>
        </current-user-principal>
      </prop>
      <status>HTTP/1.1 200 OK</status>
    </propstat>
  </response>
</multistatus>
"""
        expected_result = {
            "/principals/users/frank/": {"{DAV:}current-user-principal": "/principals/users/frank/"}
        }
        assert (
            MockedDAVResponse(xml).expand_simple_props(props=[dav.CurrentUserPrincipal()])
            == expected_result
        )

        xml = """
<multistatus xmlns="DAV:">
  <response xmlns="DAV:">
    <href>/17149682/principal/</href>
    <propstat>
      <prop>
        <calendar-home-set xmlns="urn:ietf:params:xml:ns:caldav">
          <href xmlns="DAV:">https://p62-caldav.icloud.com:443/17149682/calendars/</href>
        </calendar-home-set>
      </prop>
      <status>HTTP/1.1 200 OK</status>
    </propstat>
  </response>
</multistatus>"""
        expected_result = {
            "/17149682/principal/": {
                "{urn:ietf:params:xml:ns:caldav}calendar-home-set": "https://p62-caldav.icloud.com:443/17149682/calendars/"
            }
        }
        assert (
            MockedDAVResponse(xml).expand_simple_props(props=[cdav.CalendarHomeSet()])
            == expected_result
        )

        xml = """
<multistatus xmlns="DAV:">
  <response xmlns="DAV:">
    <href>/</href>
    <propstat>
      <prop>
        <current-user-principal xmlns="DAV:">
          <href xmlns="DAV:">/17149682/principal/</href>
        </current-user-principal>
      </prop>
      <status>HTTP/1.1 200 OK</status>
    </propstat>
  </response>
</multistatus>"""
        expected_result = {"/": {"{DAV:}current-user-principal": "/17149682/principal/"}}
        assert (
            MockedDAVResponse(xml).expand_simple_props(props=[dav.CurrentUserPrincipal()])
            == expected_result
        )

        xml = """
<multistatus xmlns="DAV:">
  <response>
    <href>/17149682/calendars/testcalendar-84439d0b-ce46-4416-b978-7b4009122c64/</href>
    <propstat>
      <prop>
                </prop>
      <status>HTTP/1.1 200 OK</status>
    </propstat>
    <propstat>
      <prop>
        <calendar-data xmlns="urn:ietf:params:xml:ns:caldav"/>
      </prop>
      <status>HTTP/1.1 404 Not Found</status>
    </propstat>
  </response>
  <response>
    <href>/17149682/calendars/testcalendar-84439d0b-ce46-4416-b978-7b4009122c64/20010712T182145Z-123401%40example.com.ics</href>
    <propstat>
      <prop>
        <calendar-data xmlns="urn:ietf:params:xml:ns:caldav">BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Example Corp.//CalDAV Client//EN
BEGIN:VEVENT
UID:20010712T182145Z-123401@example.com
DTSTAMP:20060712T182145Z
DTSTART:20060714T170000Z
DTEND:20060715T040000Z
SUMMARY:Bastille Day Party
END:VEVENT
END:VCALENDAR
</calendar-data>
      </prop>
      <status>HTTP/1.1 200 OK</status>
    </propstat>
  </response>
</multistatus>
"""
        expected_result = {
            "/17149682/calendars/testcalendar-84439d0b-ce46-4416-b978-7b4009122c64/": {
                "{urn:ietf:params:xml:ns:caldav}calendar-data": None
            },
            "/17149682/calendars/testcalendar-84439d0b-ce46-4416-b978-7b4009122c64/20010712T182145Z-123401@example.com.ics": {
                "{urn:ietf:params:xml:ns:caldav}calendar-data": "BEGIN:VCALENDAR\nVERSION:2.0\nPRODID:-//Example Corp.//CalDAV Client//EN\nBEGIN:VEVENT\nUID:20010712T182145Z-123401@example.com\nDTSTAMP:20060712T182145Z\nDTSTART:20060714T170000Z\nDTEND:20060715T040000Z\nSUMMARY:Bastille Day Party\nEND:VEVENT\nEND:VCALENDAR\n"
            },
        }
        assert (
            MockedDAVResponse(xml).expand_simple_props(props=[cdav.CalendarData()])
            == expected_result
        )

        xml = """
<multistatus xmlns="DAV:">
  <response xmlns="DAV:">
    <href>/17149682/calendars/</href>
    <propstat>
      <prop>
        <resourcetype xmlns="DAV:">
          <collection/>
        </resourcetype>
        <displayname xmlns="DAV:">Ny Test</displayname>
      </prop>
      <status>HTTP/1.1 200 OK</status>
    </propstat>
  </response>
  <response xmlns="DAV:">
    <href>/17149682/calendars/06888b87-397f-11eb-943b-3af9d3928d42/</href>
    <propstat>
      <prop>
        <resourcetype xmlns="DAV:">
          <collection/>
          <calendar xmlns="urn:ietf:params:xml:ns:caldav"/>
        </resourcetype>
        <displayname xmlns="DAV:">calfoo3</displayname>
      </prop>
      <status>HTTP/1.1 200 OK</status>
    </propstat>
  </response>
  <response xmlns="DAV:">
    <href>/17149682/calendars/inbox/</href>
    <propstat>
      <prop>
        <resourcetype xmlns="DAV:">
          <collection/>
          <schedule-inbox xmlns="urn:ietf:params:xml:ns:caldav"/>
        </resourcetype>
      </prop>
      <status>HTTP/1.1 200 OK</status>
    </propstat>
    <propstat>
      <prop>
        <displayname xmlns="DAV:"/>
      </prop>
      <status>HTTP/1.1 404 Not Found</status>
    </propstat>
  </response>
  <response xmlns="DAV:">
    <href>/17149682/calendars/testcalendar-e2910e0a-feab-4b51-b3a8-55828acaa912/</href>
    <propstat>
      <prop>
        <resourcetype xmlns="DAV:">
          <collection/>
          <calendar xmlns="urn:ietf:params:xml:ns:caldav"/>
        </resourcetype>
        <displayname xmlns="DAV:">Yep</displayname>
      </prop>
      <status>HTTP/1.1 200 OK</status>
    </propstat>
  </response>
</multistatus>
"""
        expected_result = {
            "/17149682/calendars/": {
                "{DAV:}resourcetype": ["{DAV:}collection"],
                "{DAV:}displayname": "Ny Test",
            },
            "/17149682/calendars/06888b87-397f-11eb-943b-3af9d3928d42/": {
                "{DAV:}resourcetype": [
                    "{DAV:}collection",
                    "{urn:ietf:params:xml:ns:caldav}calendar",
                ],
                "{DAV:}displayname": "calfoo3",
            },
            "/17149682/calendars/inbox/": {
                "{DAV:}resourcetype": [
                    "{DAV:}collection",
                    "{urn:ietf:params:xml:ns:caldav}schedule-inbox",
                ],
                "{DAV:}displayname": None,
            },
            "/17149682/calendars/testcalendar-e2910e0a-feab-4b51-b3a8-55828acaa912/": {
                "{DAV:}resourcetype": [
                    "{DAV:}collection",
                    "{urn:ietf:params:xml:ns:caldav}calendar",
                ],
                "{DAV:}displayname": "Yep",
            },
        }
        assert (
            MockedDAVResponse(xml).expand_simple_props(
                props=[dav.DisplayName()], multi_value_props=[dav.ResourceType()]
            )
            == expected_result
        )

        xml = """
<multistatus xmlns="DAV:">
  <response xmlns="DAV:">
    <href>/17149682/calendars/testcalendar-f96b3bf0-09e1-4f3d-b891-3a25c99a2894/</href>
    <propstat>
      <prop>
        <getetag xmlns="DAV:">"kkkgopik"</getetag>
      </prop>
      <status>HTTP/1.1 200 OK</status>
    </propstat>
  </response>
  <response xmlns="DAV:">
    <href>/17149682/calendars/testcalendar-f96b3bf0-09e1-4f3d-b891-3a25c99a2894/1761bf8c-6363-11eb-8fe4-74e5f9bfd8c1.ics</href>
    <propstat>
      <prop>
        <getetag xmlns="DAV:">"kkkgorwx"</getetag>
      </prop>
      <status>HTTP/1.1 200 OK</status>
    </propstat>
  </response>
  <response xmlns="DAV:">
    <href>/17149682/calendars/testcalendar-f96b3bf0-09e1-4f3d-b891-3a25c99a2894/20010712T182145Z-123401%40example.com.ics</href>
    <propstat>
      <prop>
        <getetag xmlns="DAV:">"kkkgoqqu"</getetag>
      </prop>
      <status>HTTP/1.1 200 OK</status>
    </propstat>
  </response>
  <sync-token>HwoQEgwAAAh4yw8ntwAAAAAYAhgAIhUIopml463FieB4EKq9+NSn04DrkQEoAA==</sync-token>
</multistatus>
"""
        expected_results = {
            "/17149682/calendars/testcalendar-f96b3bf0-09e1-4f3d-b891-3a25c99a2894/": {
                "{DAV:}getetag": '"kkkgopik"',
                "{urn:ietf:params:xml:ns:caldav}calendar-data": None,
            },
            "/17149682/calendars/testcalendar-f96b3bf0-09e1-4f3d-b891-3a25c99a2894/1761bf8c-6363-11eb-8fe4-74e5f9bfd8c1.ics": {
                "{DAV:}getetag": '"kkkgorwx"',
                "{urn:ietf:params:xml:ns:caldav}calendar-data": None,
            },
            "/17149682/calendars/testcalendar-f96b3bf0-09e1-4f3d-b891-3a25c99a2894/20010712T182145Z-123401@example.com.ics": {
                "{DAV:}getetag": '"kkkgoqqu"',
                "{urn:ietf:params:xml:ns:caldav}calendar-data": None,
            },
        }
        ## This assert was missing: the XML and the expected dict above were
        ## built and then never compared.  Note the third href is
        ## percent-encoded in the XML and plain in the expected keys, so this
        ## also covers the unquoting.
        assert (
            MockedDAVResponse(xml).expand_simple_props(props=[dav.GetEtag(), cdav.CalendarData()])
            == expected_results
        )

    def testHugeTreeParam(self):
        """
        With dealing with a huge XML response, such as event containing attachments, XMLParser will throw an exception
        huge_tree parameters allows to handle this kind of events.
        """

        xml = """
<multistatus xmlns="DAV:">
  <response>
    <href>/17149682/calendars/testcalendar-84439d0b-ce46-4416-b978-7b4009122c64/</href>
    <propstat>
      <prop>
                </prop>
      <status>HTTP/1.1 200 OK</status>
    </propstat>
    <propstat>
      <prop>
        <calendar-data xmlns="urn:ietf:params:xml:ns:caldav"/>
      </prop>
      <status>HTTP/1.1 404 Not Found</status>
    </propstat>
  </response>
  <response>
    <href>/17149682/calendars/testcalendar-84439d0b-ce46-4416-b978-7b4009122c64/20010712T182145Z-123401%40example.com.ics</href>
    <propstat>
      <prop>
        <calendar-data xmlns="urn:ietf:params:xml:ns:caldav">

BEGIN:VCALENDAR
PRODID:-//MDaemon Technologies Ltd//MDaemon 21.5.2
VERSION:2.0
METHOD:PUBLISH
BEGIN:VEVENT
UID:
 040000008200E0007000B7101A82E0080000000050BF99B19D31
SEQUENCE:0
DTSTAMP:20230213T142930Z
SUMMARY:This a summary of a very bug event
DESCRIPTION:Description of this very big event
LOCATION:Somewhere
ORGANIZER:MAILTO:noreply@test.com
PRIORITY:5
ATTACH;VALUE=BINARY;ENCODING=BASE64;FMTTYPE=image/jpeg;
 X-FILENAME=image001.jpg;X-ORACLE-FILENAME=image001.jpg:
"""
        xml += (
            "gIyIoLTkwKCo2KyIjM4444449QEBAJjBGS0U+Sjk/QD3/2wBDAQsLCw8NDx0QEB09KSMpPT09\n" * 153490
        )
        xml += """
 /Z
DTSTART;TZID="Europe/Paris":20230310T140000
DTEND;TZID="Europe/Paris":20230310T150000
END:VEVENT
END:VCALENDAR
</calendar-data>
      </prop>
      <status>HTTP/1.1 200 OK</status>
    </propstat>
  </response>
</multistatus>
"""
        davclient = MockedDAVClient(xml)
        resp = mock.MagicMock()
        resp.headers = {"Content-Type": "text/xml"}
        resp.content = xml

        ## It seems like the huge_tree flag is not necessary in all
        ## environments as of 2023-07.  Perhaps versioning issues with
        ## the lxml library.
        # davclient.huge_tree = False
        # try:
        #    import pdb; pdb.set_trace()
        #    DAVResponse(resp, davclient=davclient)
        #    assert False
        # except Exception as e:
        #    assert type(e) == lxml.etree.XMLSyntaxError

        davclient.huge_tree = True
        try:
            DAVResponse(resp, davclient=davclient)
            assert True
        except:
            assert False

    def testFailedQuery(self):
        """
        ref https://github.com/python-caldav/caldav/issues/54
        """
        cal_url = "http://me:hunter2@calendar.example:80/"
        client = DAVClient(url=cal_url)
        calhome = CalendarSet(client, cal_url + "me/")

        ## syntesize a failed response
        class FailedResp:
            pass

        failedresp = FailedResp()
        failedresp.status = 400
        failedresp.reason = "you are wrong"
        failedresp.raw = "your request does not adhere to standards"

        ## synthesize a new http method
        calhome.client.unknown_method = lambda url, body, depth: failedresp

        ## call it.
        with pytest.raises(error.DAVError):
            calhome._query(query_method="unknown_method")

    def testDefaultClient(self):
        """When no client is given to a DAVObject, but the parent is given,
        parent.client will be used"""
        cal_url = "http://me:hunter2@calendar.example:80/"
        client = DAVClient(url=cal_url)
        calhome = CalendarSet(client, cal_url + "me/")
        calendar = Calendar(parent=calhome)
        assert calendar.client == calhome.client

    def testData(self):
        """
        Event.data should always return a unicode string, without \r
        Event.wire_data should always return a byte string, with \r\n
        """
        cal_url = "http://me:hunter2@calendar.example:80/"
        client = DAVClient(url=cal_url)
        my_event = Event(client, data=ev1)
        ## bytes on py3, normal string on py2 (but nobody uses python2, I hope?)
        bytestr = b"".__class__
        assert isinstance(my_event.data, str)
        assert isinstance(my_event.wire_data, bytestr)
        ## this may have side effects, as it converts the internal storage
        my_event.get_icalendar_instance()
        assert isinstance(my_event.data, str)
        assert isinstance(my_event.wire_data, bytestr)
        ## this may have side effects, as it converts the internal storage
        my_event.get_vobject_instance()
        assert isinstance(my_event.data, str)
        assert isinstance(my_event.wire_data, bytestr)
        my_event.wire_data = to_wire(ev1)
        assert isinstance(my_event.data, str)
        assert isinstance(my_event.wire_data, bytestr)
        my_event.data = to_normal_str(ev1)
        assert isinstance(my_event.data, str)
        assert isinstance(my_event.wire_data, bytestr)

    def testInstance(self):
        cal_url = "http://me:hunter2@calendar.example:80/"
        client = DAVClient(url=cal_url)
        my_event = Event(client, data=ev1)
        my_event.vobject_instance.vevent.summary.value = "new summary"
        assert "new summary" in my_event.data
        icalobj = my_event.icalendar_instance
        icalobj.subcomponents[0]["SUMMARY"] = "yet another summary"
        assert my_event.vobject_instance.vevent.summary.value == "yet another summary"
        ## Now the data has been converted from string to vobject to string to icalendar to string to vobject and ... will the string still match the original?
        lines_now = my_event.data.strip().split("\n")
        lines_orig = ev1.replace("Bastille Day Party", "yet another summary").strip().split("\n")
        lines_now.sort()
        lines_orig.sort()
        assert lines_now == lines_orig

    def testComponent(self):
        cal_url = "http://me:hunter2@calendar.example:80/"
        client = DAVClient(url=cal_url)
        my_event = Event(client, data=ev1)
        icalcomp = my_event.icalendar_component
        icalcomp["SUMMARY"] = "yet another summary"
        assert my_event.vobject_instance.vevent.summary.value == "yet another summary"
        ## will the string still match the original?
        lines_now = my_event.data.strip().split("\n")
        lines_orig = ev1.replace("Bastille Day Party", "yet another summary").strip().split("\n")
        lines_now.sort()
        lines_orig.sort()
        assert lines_now == lines_orig
        ## Can we replace the component?  (One shouldn't do things like this in normal circumstances though ... both because the uid changes and because the component type changes - we're putting a vtodo into an Event class ...)
        icalendar_component = icalendar.Todo.from_ical(todo).subcomponents[0]
        my_event.icalendar_component = icalendar_component
        assert (
            my_event.vobject_instance.vtodo.summary.value
            == "Submit Quebec Income Tax Return for 2006"
        )

    def testComponentSet(self):
        cal_url = "http://me:hunter2@calendar.example:80/"
        client = DAVClient(url=cal_url)
        target = Event(client, data=evr)

        ## Creating some dummy data such that the target has more than one subcomponent
        with pytest.deprecated_call():
            target.expand_rrule(start=datetime(1996, 10, 10), end=datetime(1999, 12, 12))
            assert len(target.icalendar_instance.subcomponents) == 3

        ## The following should not fail within _set_icalendar_component
        target.icalendar_component = icalendar.Todo.from_ical(todo).subcomponents[0]
        assert len(target.icalendar_instance.subcomponents) == 1

    def testNewDataAPI(self):
        """Test the new safe data access API (issue #613).

        The new API provides:
        - get_data() / get_icalendar_instance() / get_vobject_instance() for read-only access
        - edit_icalendar_instance() / edit_vobject_instance() context managers for editing
        """
        cal_url = "http://me:hunter2@calendar.example:80/"
        client = DAVClient(url=cal_url)
        event = Event(client, data=ev1)

        # Test get_data() returns string
        data = event.get_data()
        assert isinstance(data, str)
        assert "Bastille Day Party" in data

        # Test get_icalendar_instance() returns a COPY
        ical1 = event.get_icalendar_instance()
        ical2 = event.get_icalendar_instance()
        assert ical1 is not ical2  # Different objects (copies)

        # Modifying the copy should NOT affect the original
        for comp in ical1.subcomponents:
            if comp.name == "VEVENT":
                comp["SUMMARY"] = "Modified in copy"
        assert "Modified in copy" not in event.get_data()

        # Test get_vobject_instance() returns a COPY
        vobj1 = event.get_vobject_instance()
        vobj2 = event.get_vobject_instance()
        assert vobj1 is not vobj2  # Different objects (copies)

        # Test edit_icalendar_instance() context manager
        with event.edit_icalendar_instance() as cal:
            for comp in cal.subcomponents:
                if comp.name == "VEVENT":
                    comp["SUMMARY"] = "Edited Summary"

        # Changes should be reflected
        assert "Edited Summary" in event.get_data()

        # Test edit_vobject_instance() context manager
        with event.edit_vobject_instance() as vobj:
            vobj.vevent.summary.value = "Vobject Edit"

        assert "Vobject Edit" in event.get_data()

        # Test that nested borrowing of different types raises error
        with event.edit_icalendar_instance() as cal:
            with pytest.raises(RuntimeError):
                with event.edit_vobject_instance() as vobj:
                    pass

    def testDataAPICheapAccessors(self):
        """Test the cheap internal accessors for issue #613.

        These accessors avoid unnecessary format conversions when we just
        need to peek at basic properties like UID or component type.
        """
        cal_url = "http://me:hunter2@calendar.example:80/"
        client = DAVClient(url=cal_url)

        # Test with event
        event = Event(client, data=ev1)
        assert event._get_uid_cheap() == "20010712T182145Z-123401@example.com"
        assert event._get_component_type_cheap() == "VEVENT"
        assert event._has_data() is True

        # Test with todo
        my_todo = Todo(client, data=todo)
        assert my_todo._get_uid_cheap() == "20070313T123432Z-456553@example.com"
        assert my_todo._get_component_type_cheap() == "VTODO"
        assert my_todo._has_data() is True

        # Test with journal
        my_journal = CalendarObjectResource(client, data=journal)
        assert my_journal._get_uid_cheap() == "19970901T130000Z-123405@example.com"
        assert my_journal._get_component_type_cheap() == "VJOURNAL"
        assert my_journal._has_data() is True

        # Test with no data
        empty_event = Event(client)
        assert empty_event._get_uid_cheap() is None
        assert empty_event._get_component_type_cheap() is None
        assert empty_event._has_data() is False

    def testDataAPIStateTransitions(self):
        """Test state transitions in the data API (issue #613).

        Verify that the internal state correctly transitions between
        RawDataState, IcalendarState, and VobjectState.
        """
        from caldav.datastate import (
            IcalendarState,
            RawDataState,
            VobjectState,
        )

        cal_url = "http://me:hunter2@calendar.example:80/"
        client = DAVClient(url=cal_url)
        event = Event(client, data=ev1)

        # Initial state should be RawDataState (or lazy init)
        event._ensure_state()
        assert isinstance(event._state, RawDataState)

        # get_data() should NOT change state
        _ = event.get_data()
        assert isinstance(event._state, RawDataState)

        # get_icalendar_instance() should NOT change state (returns copy)
        _ = event.get_icalendar_instance()
        assert isinstance(event._state, RawDataState)

        # edit_icalendar_instance() SHOULD change state to IcalendarState
        with event.edit_icalendar_instance():
            pass
        assert isinstance(event._state, IcalendarState)

        # edit_vobject_instance() SHOULD change state to VobjectState
        with event.edit_vobject_instance():
            pass
        assert isinstance(event._state, VobjectState)

        # get_data() should still work from VobjectState
        data = event.get_data()
        assert "Bastille Day Party" in data

    def testDataAPINoDataState(self):
        """Test NoDataState behavior (issue #613).

        When an object has no data, the NoDataState should provide
        sensible defaults without raising errors.
        """
        from caldav.datastate import NoDataState

        cal_url = "http://me:hunter2@calendar.example:80/"
        client = DAVClient(url=cal_url)
        event = Event(client)  # No data

        # Ensure state is NoDataState
        event._ensure_state()
        assert isinstance(event._state, NoDataState)

        # get_data() should return empty string
        assert event.get_data() == ""

        # get_icalendar_instance() should return empty Calendar
        ical = event.get_icalendar_instance()
        assert ical is not None
        assert len(list(ical.subcomponents)) == 0

        # Cheap accessors should return None
        assert event._get_uid_cheap() is None
        assert event._get_component_type_cheap() is None
        assert event._has_data() is False

    def test_set_data_updates_state_cache(self) -> None:
        """_set_data (raw string branch) must reset _state so that
        get_data()/get_icalendar_instance()/id return the new content.

        Bug: _set_data cleared _data/_vobject_instance/_icalendar_instance
        but never updated self._state.  Once _state was cached by an earlier
        call to _ensure_state() (e.g. via event.id or is_loaded()), all
        subsequent reads through the new API served stale content.
        """
        from caldav.datastate import RawDataState

        client = DAVClient(url="http://cal.example.com/")
        ev2 = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Example Corp.//CalDAV Client//EN
BEGIN:VEVENT
UID:updated-uid@example.com
DTSTAMP:20260101T000000Z
DTSTART:20260601T100000Z
DTEND:20260601T110000Z
SUMMARY:Updated Event
END:VEVENT
END:VCALENDAR
"""
        event = Event(client, data=ev1)

        # Prime the state cache — simulates the common scenario where the
        # object is accessed before a reload (e.g. event.id or is_loaded())
        assert event.id == "20010712T182145Z-123401@example.com"
        assert isinstance(event._state, RawDataState)

        # Simulate what load() does: assign new raw data
        event.data = ev2

        # _state must now reflect the new data
        assert isinstance(event._state, RawDataState)
        assert event.get_data() == ev2, "get_data() returned stale pre-reload content"
        assert event.id == "updated-uid@example.com", "id returned stale UID after reload"
        assert "Updated Event" in event.get_data()

    def test_vfreebusy_component_type_detection(self) -> None:
        """RawDataState.get_component_type() tested for 'BEGIN:FREEBUSY'
        but real iCalendar data uses 'BEGIN:VFREEBUSY', so FreeBusy objects
        got component_type=None → is_loaded()/has_component() False → save()
        silent no-op and load(only_if_unloaded=True) spuriously reloads.
        Also fixes get_uid()/get_component_type() in DataState base class
        which listed 'FREEBUSY' instead of 'VFREEBUSY' as comp.name.
        """
        from caldav.datastate import RawDataState

        freebusy_data = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Test//Test//EN
BEGIN:VFREEBUSY
UID:freebusy@example.com
DTSTAMP:20240101T120000Z
DTSTART:20240601T090000Z
DTEND:20240601T110000Z
FREEBUSY:20240601T090000Z/20240601T100000Z
END:VFREEBUSY
END:VCALENDAR
"""
        state = RawDataState(freebusy_data)
        assert state.get_component_type() == "VFREEBUSY", (
            "RawDataState.get_component_type() returned None for VFREEBUSY data "
            "(was checking for 'BEGIN:FREEBUSY' instead of 'BEGIN:VFREEBUSY')"
        )
        assert state.get_uid() == "freebusy@example.com"

        # Also verify via the base class parsers (IcalendarState path)
        import icalendar

        from caldav.datastate import IcalendarState

        ical = icalendar.Calendar.from_ical(freebusy_data)
        istate = IcalendarState(ical)
        assert istate.get_component_type() == "VFREEBUSY"
        assert istate.get_uid() == "freebusy@example.com"

    def testDataAPIEdgeCases(self):
        """Test edge cases in the data API (issue #613)."""
        cal_url = "http://me:hunter2@calendar.example:80/"
        client = DAVClient(url=cal_url)

        # Test with folded UID line (UID split across lines)
        folded_uid_data = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Test//Test//EN
BEGIN:VEVENT
UID:this-is-a-very-long-uid-that-might-be-folded-across-multiple-lines-in-r
 eal-world-icalendar-files@example.com
DTSTAMP:20060712T182145Z
DTSTART:20060714T170000Z
SUMMARY:Folded UID Test
END:VEVENT
END:VCALENDAR
"""
        event = Event(client, data=folded_uid_data)
        assert event._get_uid_cheap() == (
            "this-is-a-very-long-uid-that-might-be-folded-across-multiple-lines-in-r"
            "eal-world-icalendar-files@example.com"
        )

        # Test that nested borrowing (even same type) raises error
        # This prevents confusing ownership semantics
        event2 = Event(client, data=ev1)
        with event2.edit_icalendar_instance():
            with pytest.raises(RuntimeError):
                with event2.edit_icalendar_instance():
                    pass

        # Test sequential edits work fine
        event3 = Event(client, data=ev1)
        with event3.edit_icalendar_instance() as cal:
            for comp in cal.subcomponents:
                if comp.name == "VEVENT":
                    comp["SUMMARY"] = "First Edit"
        assert "First Edit" in event3.get_data()

        # Second edit after first is complete
        with event3.edit_icalendar_instance() as cal:
            for comp in cal.subcomponents:
                if comp.name == "VEVENT":
                    comp["SUMMARY"] = "Second Edit"
        assert "Second Edit" in event3.get_data()

    def testTodoDuration(self):
        cal_url = "http://me:hunter2@calendar.example:80/"
        client = DAVClient(url=cal_url)
        my_todo1 = Todo(client, data=todo)
        my_todo2 = Todo(client, data=todo_implicit_duration)
        my_todo3 = Todo(client, data=todo_explicit_duration)
        my_todo4 = Todo(client, data=todo_only_duration)
        orig_start = date(2007, 5, 1)
        ## TODO: Check the RFC.  For events a whole-day event without duration/dtend defaults to lasting for one day.  Probably the same with tasks?
        assert my_todo1.get_duration() == timedelta(0)
        assert my_todo1.get_due() == orig_start
        assert my_todo2.get_duration() == timedelta(days=6)
        assert my_todo2.get_due() == orig_start
        assert my_todo3.get_duration() == timedelta(days=5)
        ## This used to read `foo6 = ...strftime("%s") == "1177945200"`: an
        ## assertion assigned to a variable and never checked.  It could not have
        ## been asserted as written either - "%s" is a glibc extension that
        ## ignores tzinfo, so the comparison only holds in the author's own
        ## timezone (1177945200 is 2007-04-30T16:00+02:00; in UTC the same
        ## datetime gives 1177948800).  Asserted on the value instead.
        assert my_todo3.get_due() == datetime(2007, 4, 30, 16, 0, tzinfo=timezone.utc)
        some_date = date(2011, 1, 1)

        my_todo1.set_due(some_date)
        assert my_todo1.get_due() == some_date

        ## set_due has "only" one if, so two code paths, one where dtstart is actually moved and one where it isn't
        my_todo2.set_due(some_date, move_dtstart=True)
        assert my_todo2.icalendar_instance.subcomponents[0]["DTSTART"].dt == some_date - timedelta(
            days=6
        )

        ## set_duration at the other hand has 5 code paths ...
        ## 1) DTSTART set, DTSTART as the movable component
        my_todo1.set_duration(timedelta(1))
        assert my_todo1.get_due() == some_date
        assert my_todo1.icalendar_instance.subcomponents[0]["DTSTART"].dt == some_date - timedelta(
            1
        )

        ## 2) DUE and DTSTART set, DUE as the movable component
        my_todo1.set_duration(timedelta(2), movable_attr="DUE")
        assert my_todo1.get_due() == some_date + timedelta(days=1)
        assert my_todo1.icalendar_instance.subcomponents[0]["DTSTART"].dt == some_date - timedelta(
            1
        )

        ## 3) DUE set, DTSTART not set
        dtstart = my_todo1.icalendar_instance.subcomponents[0].pop("DTSTART").dt
        my_todo1.set_duration(timedelta(2))
        assert my_todo1.icalendar_instance.subcomponents[0]["DTSTART"].dt == dtstart

        ## 4) DTSTART set, DUE not set
        my_todo1.icalendar_instance.subcomponents[0].pop("DUE")
        my_todo1.set_duration(timedelta(1))
        assert my_todo1.get_due() == some_date

        ## 5) Neither DUE nor DTSTART set
        my_todo1.icalendar_instance.subcomponents[0].pop("DUE")
        my_todo1.icalendar_instance.subcomponents[0].pop("DTSTART")
        my_todo1.set_duration(timedelta(days=3))
        assert my_todo1.get_duration() == timedelta(days=3)

        ## 6) DUE and DTSTART set, DTSTART as the movable component (default)
        my_todo2 = Todo(client, data=todo_implicit_duration)
        orig_end = my_todo2.component.end
        my_todo2.set_duration(timedelta(2))
        assert my_todo2.component.start == orig_start - timedelta(2)
        assert my_todo2.component.end == orig_end

        ## 7) DURATION set, but neither DTSTART nor DTEND
        assert "DTSTART" not in my_todo4.component
        assert "DUE" not in my_todo4.component
        assert my_todo4.component["duration"].dt == timedelta(5)
        my_todo4.set_duration(timedelta(2))
        assert "DTSTART" not in my_todo4.component
        assert "DUE" not in my_todo4.component
        assert my_todo4.component["duration"].dt == timedelta(2)

    def testTodoDurationTimedDtstart(self):
        """_get_duration must return timedelta(0) for a VTODO with a timed DTSTART
        and no DUE/DURATION — not timedelta(days=1).

        isinstance(i["DTSTART"], datetime) tested the vDDDTypes wrapper (always False),
        so the date-vs-datetime branch always took the 'is a date' path, returning 1 day.
        Fix: test isinstance(i["DTSTART"].dt, datetime) instead.
        """
        cal_url = "http://me:hunter2@calendar.example:80/"
        client = DAVClient(url=cal_url)
        todo_timed_dtstart = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Test//EN
BEGIN:VTODO
UID:timed-dtstart@example.com
DTSTAMP:20240101T000000Z
DTSTART:20240601T100000Z
SUMMARY:Todo with timed DTSTART only
END:VTODO
END:VCALENDAR"""
        todo_item = Todo(client, data=todo_timed_dtstart)
        assert todo_item.get_duration() == timedelta(0), (
            f"Expected timedelta(0) for timed DTSTART with no DUE, got {todo_item.get_duration()}"
        )

    def testURL(self):
        """Exercising the URL class"""
        long_url = "http://foo:bar@www.example.com:8080/caldav.php/?foo=bar"

        # 1) URL.objectify should return a valid URL object almost no matter
        # what's thrown in
        url0 = URL.objectify(None)
        url0b = URL.objectify("")
        url1 = URL.objectify(long_url)
        url2 = URL.objectify(url1)
        url3 = URL.objectify("/bar")
        url4 = URL.objectify(urlparse(str(url1)))
        url5 = URL.objectify(urlparse("/bar"))

        # 2) __eq__ works well
        assert url1 == url2
        assert url1 == url4
        assert url3 == url5

        # 3) str will always return the URL
        assert str(url1) == long_url
        assert str(url3) == "/bar"
        assert str(url4) == long_url
        assert str(url5) == "/bar"

        ## 3b) repr should also be exercised.  Returns URL(/bar) now.
        assert "/bar" in repr(url5)
        assert "URL" in repr(url5)
        assert len(repr(url5)) < 12

        # 4) join method
        url6 = url1.join(url2)
        url7 = url1.join(url3)
        url8 = url1.join(url4)
        url9 = url1.join(url5)
        urlA = url1.join("someuser/calendar")
        urlB = url5.join(url1)
        assert url6 == url1
        assert url7 == "http://foo:bar@www.example.com:8080/bar"
        assert url8 == url1
        assert url9 == url7
        assert urlA == "http://foo:bar@www.example.com:8080/caldav.php/someuser/calendar"
        assert urlB == url1
        with pytest.raises(ValueError):
            url1.join("http://www.google.com")

        # 4b) join method, with URL as input parameter
        url6 = url1.join(URL.objectify(url2))
        url7 = url1.join(URL.objectify(url3))
        url8 = url1.join(URL.objectify(url4))
        url9 = url1.join(URL.objectify(url5))
        urlA = url1.join(URL.objectify("someuser/calendar"))
        urlB = url5.join(URL.objectify(url1))
        url6b = url6.join(url0)
        url6c = url6.join(url0b)
        url6d = url6.join(None)
        for url6alt in (url6b, url6c, url6d):
            assert url6 == url6alt
        assert url6 == url1
        assert url7 == "http://foo:bar@www.example.com:8080/bar"
        assert url8 == url1
        assert url9 == url7
        assert urlA == "http://foo:bar@www.example.com:8080/caldav.php/someuser/calendar"
        assert urlB == url1
        with pytest.raises(ValueError):
            url1.join("http://www.google.com")

        # 5) all urlparse methods will work.  always.
        assert url1.scheme == "http"
        assert url2.path == "/caldav.php/"
        assert url7.username == "foo"
        assert url5.path == "/bar"
        urlC = URL.objectify("https://www.example.com:443/foo")
        assert urlC.port == 443

        # 6) is_auth returns True if the URL contains a username.
        assert not urlC.is_auth()
        assert url7.is_auth()

        # 7) unauth() strips username/password
        assert url7.unauth() == "http://www.example.com:8080/bar"

        # 8) strip_trailing_slash
        assert URL("http://www.example.com:8080/bar/").strip_trailing_slash() == URL(
            "http://www.example.com:8080/bar"
        )
        assert (
            URL("http://www.example.com:8080/bar/").strip_trailing_slash()
            == URL("http://www.example.com:8080/bar").strip_trailing_slash()
        )

        # 9) canonical
        assert (
            URL("https://www.example.com:443/b%61r/").canonical()
            == URL("//www.example.com/bar/").canonical()
        )

        # 9b) canonical() must strip credentials
        cred_url = URL("https://user:pass@example.com/cal/")
        canon = cred_url.canonical()
        assert "user" not in str(canon), "canonical() leaked username"
        assert "pass" not in str(canon), "canonical() leaked password"

        # 9c) canonical() must not mutate self:
        #     a URL with no auth — unauth() returns self, canonical() must
        #     still return a fresh object and leave self unchanged.
        plain_url = URL("http://example.com/cal/path/")
        before = str(plain_url)
        _ = plain_url.canonical()
        assert str(plain_url) == before, "canonical() mutated self"

        # 9d) __eq__ calls canonical() — must not mutate self
        #     A literal '+' in the path would become '%2B' after quote(unquote()),
        #     silently changing what resource subsequent requests target.
        plus_url = URL("http://example.com/cal/foo+bar/")
        before_plus = str(plus_url)
        _ = plus_url == URL("http://example.com/cal/foo+bar/")
        assert str(plus_url) == before_plus, "__eq__ mutated URL containing '+'"

        # 10) pickle
        assert pickle.loads(pickle.dumps(url1)) == url1

    def testURLJoinHostAlias(self):
        """An href on an aliased host is joined by path onto self's host,
        ref https://github.com/python-caldav/caldav/issues/730"""
        base = URL("https://p49-caldav.example.com:443/123/calendars/").with_host_alias(
            "caldav.example.com"
        )
        joined = base.join("https://caldav.example.com/123/calendars/cal/event.ics")
        assert str(joined) == "https://p49-caldav.example.com:443/123/calendars/cal/event.ics"
        ## The alias travels with every URL derived from the base
        cal = base.join("cal/")
        assert cal.join("https://caldav.example.com/123/calendars/cal/x.ics") == URL(
            "https://p49-caldav.example.com:443/123/calendars/cal/x.ics"
        )
        assert pickle.loads(pickle.dumps(cal)).host_aliases == cal.host_aliases
        ## Any other host, or a scheme change, still refuses to join
        with pytest.raises(ValueError):
            base.join("https://evil.example.org/123/calendars/cal/event.ics")
        with pytest.raises(ValueError):
            base.join("http://caldav.example.com/123/calendars/cal/event.ics")
        ## Without the alias, nothing changes
        with pytest.raises(ValueError):
            URL("https://p49-caldav.example.com/").join("https://caldav.example.com/x.ics")
        ## Moving back to the original host must not make it an alias of
        ## itself - that would bypass the port check
        back = base.relocate("https://caldav.example.com:443/123/calendars/")
        assert back.host_aliases == {"p49-caldav.example.com"}
        with pytest.raises(ValueError):
            back.join("https://caldav.example.com:8443/123/calendars/x.ics")
        ## A URL pickled before host_aliases existed still works
        old = URL("https://caldav.example.com/123/")
        del old.__dict__["host_aliases"]
        old = pickle.loads(pickle.dumps(old))
        assert str(old.join("cal/")) == "https://caldav.example.com/123/cal/"

    def testCalendarHomeSetOnOtherHost(self):
        """iCloud puts calendar-home-set on a partition host, but may still
        return hrefs on the host the client was configured with, ref
        https://github.com/python-caldav/caldav/issues/730"""
        client = DAVClient(url="https://caldav.example.com/")
        client.url = client.url.with_alias_at(False)
        principal = Principal(client=client, url="https://caldav.example.com/123/principal/")
        ## A calendar built before the root moved, as client.get_calendars()
        ## did - responses carry paths only, so it lands on the generic host
        early_calendar = Calendar(client, url="/123/calendars/cal/")
        principal.calendar_home_set = "https://p49-caldav.example.com:443/123/calendars/"
        assert client.url.hostname == "p49-caldav.example.com"
        ## The rewritten root keeps the client's settings
        assert client.url.alias_at is False
        event = Event(client, url="https://caldav.example.com/123/calendars/cal/event.ics")
        assert str(event.url) == "https://p49-caldav.example.com:443/123/calendars/cal/event.ics"
        calendar = Calendar(client, url="https://caldav.example.com/123/calendars/cal/")
        assert calendar.url.hostname == "p49-caldav.example.com"

        ## The traceback in issue 730: a search on the early calendar.  The
        ## hrefs are reduced to paths when parsed, and joined onto the
        ## calendar URL - which is on the generic host.
        client.request = lambda *a, **kw: MockedDAVResponse(
            """<multistatus xmlns="DAV:">
  <response>
    <href>https://caldav.example.com/123/calendars/cal/event.ics</href>
    <propstat>
      <prop><calendar-data xmlns="urn:ietf:params:xml:ns:caldav">%s</calendar-data></prop>
      <status>HTTP/1.1 200 OK</status>
    </propstat>
  </response>
</multistatus>"""
            % ev1
        )
        _, objects = early_calendar._request_report_build_resultlist("<report/>")
        assert [str(o.url) for o in objects] == [
            "https://p49-caldav.example.com:443/123/calendars/cal/event.ics"
        ]

    def testGetCalendarsMultipleHomeSets(self):
        """RFC 4791 section 6.2.1 allows several hrefs in calendar-home-set;
        get_calendars() lists the calendars under each of them,
        ref https://github.com/python-caldav/caldav/issues/888"""
        from .multi_home_set_fixtures import (
            MULTI_HOME_EXPECTED_CALENDARS,
            MULTI_HOME_EXPECTED_REQUESTS,
            MULTI_HOME_PRINCIPAL_URL,
            MULTI_HOME_ROOT,
            canonical,
            multi_home_propfind_xml,
        )

        client = DAVClient(url=MULTI_HOME_ROOT)
        requested = []

        def fake_request(url, *largs, **kwargs):
            requested.append(str(url))
            return MockedDAVResponse(multi_home_propfind_xml(url))

        client.request = fake_request
        principal = Principal(client=client, url=MULTI_HOME_PRINCIPAL_URL)
        calendars = client.get_calendars(principal)
        assert canonical(c.url for c in calendars) == canonical(MULTI_HOME_EXPECTED_CALENDARS)
        assert canonical(requested) == canonical(MULTI_HOME_EXPECTED_REQUESTS)

    def _multi_home_client(self, **answer_options):
        from .multi_home_set_fixtures import MULTI_HOME_ROOT, multi_home_answer

        client = DAVClient(url=MULTI_HOME_ROOT)
        client.requests = []

        def fake_request(url, *largs, **kwargs):
            client.requests.append(str(url))
            status, body = multi_home_answer(url, **answer_options)
            resp = mock.MagicMock()
            resp.status_code = status
            resp.reason = "multistatus" if status == 207 else "failed"
            resp.headers = {}
            resp.content = body
            return DAVResponse(resp, client)

        client.request = fake_request
        return client

    @pytest.mark.parametrize("shared_status", MULTI_HOME_SHARED_HOME_FAILURES)
    def testGetCalendarsSkipsFailingSharedHome(self, shared_status):
        """A listed home that is refused or gone does not cost the user
        their own calendars, ref https://github.com/python-caldav/caldav/issues/888"""
        from .multi_home_set_fixtures import (
            MULTI_HOME_EXPECTED_CALENDARS,
            MULTI_HOME_EXPECTED_REQUESTS,
            MULTI_HOME_PRINCIPAL_URL,
            canonical,
        )

        client = self._multi_home_client(shared_status=shared_status)
        auth = (client.auth, client.auth_type)
        calendars = client.get_calendars(Principal(client=client, url=MULTI_HOME_PRINCIPAL_URL))
        assert canonical(c.url for c in calendars) == canonical(MULTI_HOME_EXPECTED_CALENDARS[:1])
        assert canonical(client.requests) == canonical(MULTI_HOME_EXPECTED_REQUESTS)
        assert (client.auth, client.auth_type) == auth

    def testGetCalendarsDuplicateHome(self):
        """A home listed twice is queried once"""
        from .multi_home_set_fixtures import (
            MULTI_HOME_EXPECTED_CALENDARS,
            MULTI_HOME_EXPECTED_REQUESTS,
            MULTI_HOME_PRINCIPAL_URL,
            canonical,
        )

        client = self._multi_home_client(duplicate_home=True)
        calendars = client.get_calendars(Principal(client=client, url=MULTI_HOME_PRINCIPAL_URL))
        assert canonical(c.url for c in calendars) == canonical(MULTI_HOME_EXPECTED_CALENDARS)
        assert canonical(client.requests) == canonical(MULTI_HOME_EXPECTED_REQUESTS)

    def testCalendarHomeSetMultipleHrefs(self):
        """Principal.calendar_home_set is the user's own home - the first
        href - when the server lists several, ref
        https://github.com/python-caldav/caldav/issues/888"""
        from .multi_home_set_fixtures import (
            MULTI_HOME_OWN_HOME_URL,
            MULTI_HOME_PRINCIPAL_URL,
            MULTI_HOME_ROOT,
            canonical,
            multi_home_propfind_xml,
        )

        client = DAVClient(url=MULTI_HOME_ROOT)
        client.request = lambda url, *a, **kw: MockedDAVResponse(multi_home_propfind_xml(url))
        principal = Principal(client=client, url=MULTI_HOME_PRINCIPAL_URL)
        assert canonical([principal.calendar_home_set.url]) == canonical([MULTI_HOME_OWN_HOME_URL])

    def testGetCalendarsOnOtherHost(self):
        """client.get_calendars() takes the calendar-home-set without the
        Principal setter, and must relocate the client root the same way,
        ref https://github.com/python-caldav/caldav/issues/730"""
        home_set = """<multistatus xmlns="DAV:" xmlns:C="urn:ietf:params:xml:ns:caldav">
  <response>
    <href>/123/principal/</href>
    <propstat>
      <prop><C:calendar-home-set><href>https://p49-caldav.example.com:443/123/calendars/</href></C:calendar-home-set></prop>
      <status>HTTP/1.1 200 OK</status>
    </propstat>
  </response>
</multistatus>"""
        calendar_list = """<multistatus xmlns="DAV:" xmlns:C="urn:ietf:params:xml:ns:caldav">
  <response>
    <href>https://p49-caldav.example.com:443/123/calendars/cal/</href>
    <propstat>
      <prop><resourcetype><collection/><C:calendar/></resourcetype><displayname>cal</displayname></prop>
      <status>HTTP/1.1 200 OK</status>
    </propstat>
  </response>
</multistatus>"""
        client = DAVClient(url="https://caldav.example.com/")
        responses = iter([home_set, calendar_list])
        client.request = lambda *a, **kw: MockedDAVResponse(next(responses))
        principal = Principal(client=client, url="https://caldav.example.com/123/principal/")
        calendars = client.get_calendars(principal)
        assert [str(c.url) for c in calendars] == [
            "https://p49-caldav.example.com:443/123/calendars/cal/"
        ]
        assert client.url.hostname == "p49-caldav.example.com"
        assert client.url.host_aliases == {"caldav.example.com"}

    def testFilters(self):
        filter = cdav.Filter().append(
            cdav.CompFilter("VCALENDAR").append(
                cdav.CompFilter("VEVENT").append(
                    cdav.PropFilter("UID").append([cdav.TextMatch("pouet", negate=True)])
                )
            )
        )
        filter_xml = str(filter)
        assert 'name="VCALENDAR"' in filter_xml
        assert 'name="VEVENT"' in filter_xml
        assert 'name="UID"' in filter_xml
        assert "pouet" in filter_xml

        crash = cdav.CompFilter()
        value = None
        try:
            value = str(crash)
        except:
            pass
        if value is not None:
            raise Exception("This should have crashed")

    def test_calendar_comp_class_by_data(self):
        calendar = Calendar()
        for ical, class_ in (
            (ev1, Event),
            (todo, Todo),
            (journal, Journal),
            (None, CalendarObjectResource),
            ("random rantings", CalendarObjectResource),
        ):  ## TODO: freebusy, time zone
            assert calendar._calendar_comp_class_by_data(ical) == class_
            if ical != "random rantings" and ical:
                assert (
                    calendar._calendar_comp_class_by_data(icalendar.Calendar.from_ical(ical))
                    == class_
                )

    def testContextManager(self):
        """
        ref https://github.com/python-caldav/caldav/pull/175
        """
        cal_url = "http://me:hunter2@calendar.example:80/"
        with DAVClient(url=cal_url) as client_ctx_mgr:
            assert isinstance(client_ctx_mgr, DAVClient)

    def testAutoUrlEcloudWithEmailUsername(self) -> None:
        """
        Test that auto-connect URL construction works correctly for ecloud
        when username is an email address and no URL is provided.

        Bug: When username is "tobixen@e.email" and no URL is provided,
        the auto-connect logic should use the domain from the ecloud hints
        (ecloud.global) rather than treating the username as a URL.

        Expected URL: https://ecloud.global/remote.php/dav

        The bug occurs when RFC6764 discovery is enabled (default behavior):
        1. Line 133-135 sets url = username for discovery
        2. RFC6764 discovery fails for the invalid email-as-domain
        3. Fallback logic (line 166-167) doesn't replace url with domain from hints
           because url is no longer empty
        4. Result: https://tobixen@e.email/remote.php/dav (wrong!)
           Should be: https://ecloud.global/remote.php/dav
        """
        from caldav.compatibility_hints import ecloud
        from caldav.davclient import _auto_url

        # Test with email username and no URL - should use ecloud domain from hints
        # RFC6764 is enabled by default, which triggers the bug
        url, discovered_username = _auto_url(
            url=None,
            username="tobixen@e.email",
            features=ecloud,
            enable_rfc6764=True,  # Default behavior - this triggers the bug
        )

        assert url == "https://ecloud.global/remote.php/dav", (
            f"Expected 'https://ecloud.global/remote.php/dav', got '{url}'"
        )
        assert discovered_username is None

    def testSearcherMethod(self):
        """Test that calendar.searcher() returns a properly configured CalDAVSearcher.

        This tests issue #590 - the new API for creating search objects.
        """
        from caldav.search import CalDAVSearcher

        client = MockedDAVClient(recurring_task_response)
        calendar = Calendar(client, url="/calendar/issue491/")

        # Test basic searcher creation
        searcher = calendar.searcher(event=True)
        assert isinstance(searcher, CalDAVSearcher)
        assert searcher._calendar is calendar
        assert searcher.event is True

        # Test with multiple parameters
        searcher = calendar.searcher(
            todo=True,
            start=datetime(2025, 1, 1),
            end=datetime(2025, 12, 31),
            expand=True,
        )
        assert searcher.todo is True
        assert searcher.start == datetime(2025, 1, 1)
        assert searcher.end == datetime(2025, 12, 31)
        assert searcher.expand is True

        # Test with sort keys
        searcher = calendar.searcher(sort_keys=["due", "priority"], sort_reverse=True)
        assert len(searcher._sort_keys) == 2

        # Test with property filters
        searcher = calendar.searcher(summary="meeting", location="office")
        assert "summary" in searcher._property_filters
        assert "location" in searcher._property_filters

        # Test with no_* filters (undef operator goes to _property_operator, not _property_filters)
        searcher = calendar.searcher(no_summary=True)
        assert searcher._property_operator.get("summary") == "undef"

        # Test that search() works without calendar argument
        # Note: post_filter is a parameter to search(), not the searcher
        mytasks = calendar.searcher(todo=True, expand=False).search(post_filter=True)
        assert len(mytasks) == 1

    def testSearcherWithoutCalendar(self):
        """Test that CalDAVSearcher.search() raises ValueError without calendar."""
        from caldav.search import CalDAVSearcher

        searcher = CalDAVSearcher(event=True)
        with pytest.raises(ValueError, match="No calendar provided"):
            searcher.search()

    def testGetObjectByUidUsesSelfSearch(self):
        """
        get_object_by_uid() must call self.search() (Calendar.search) rather than
        constructing a CalDAVSearcher directly.  This ensures that any
        monkey-patching of Calendar.search - such as the search-cache delay for
        servers with lazy search indexes (purelymail) - is also applied when
        looking up objects by UID.

        See also testObjectByUID in the integration tests for the exact-match
        guarantee.
        """
        uid = "20010712T182145Z-123401@example.com"
        # Build a minimal multistatus response containing ev1
        xml_response = f"""<d:multistatus xmlns:d="DAV:" xmlns:cal="urn:ietf:params:xml:ns:caldav">
  <d:response>
    <d:href>/calendar/ev1.ics</d:href>
    <d:propstat>
      <d:prop>
        <cal:calendar-data>{ev1}</cal:calendar-data>
      </d:prop>
      <d:status>HTTP/1.1 200 OK</d:status>
    </d:propstat>
  </d:response>
</d:multistatus>"""
        client = MockedDAVClient(xml_response)
        calendar = Calendar(client, url="/calendar/")

        # Patch Calendar.search to track calls, while still delegating to
        # the original implementation.
        search_calls = []
        original_search = Calendar.search

        def tracking_search(self_, *args, **kwargs):
            search_calls.append((args, kwargs))
            return original_search(self_, *args, **kwargs)

        Calendar.search = tracking_search
        try:
            result = calendar.get_object_by_uid(uid, comp_class=Event)
            assert result.id == uid
            assert search_calls, "Calendar.search was not called by get_object_by_uid"
        finally:
            Calendar.search = original_search

    def testGetObjectByUidExactMatch(self):
        """
        get_object_by_uid() must return only an object with the exact requested UID,
        even if the server (doing a substring search) returns objects with UIDs
        that merely contain the requested UID as a substring.
        """
        uid_exact = "20010712T182145Z-123401@example.com"
        uid_superstring = "20010712T182145Z-123401@example.com-extra"
        ev_superstring = f"""BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Example Corp.//CalDAV Client//EN
BEGIN:VEVENT
UID:{uid_superstring}
DTSTAMP:20060712T182145Z
DTSTART:20060714T170000Z
DTEND:20060715T040000Z
SUMMARY:Bastille Day Party extra
END:VEVENT
END:VCALENDAR
"""
        # Server returns both the exact-match event AND a superstring-UID event
        # (simulating a server that does substring matching)
        xml_response = f"""<d:multistatus xmlns:d="DAV:" xmlns:cal="urn:ietf:params:xml:ns:caldav">
  <d:response>
    <d:href>/calendar/ev1.ics</d:href>
    <d:propstat>
      <d:prop>
        <cal:calendar-data>{ev1}</cal:calendar-data>
      </d:prop>
      <d:status>HTTP/1.1 200 OK</d:status>
    </d:propstat>
  </d:response>
  <d:response>
    <d:href>/calendar/ev_superstring.ics</d:href>
    <d:propstat>
      <d:prop>
        <cal:calendar-data>{ev_superstring}</cal:calendar-data>
      </d:prop>
      <d:status>HTTP/1.1 200 OK</d:status>
    </d:propstat>
  </d:response>
</d:multistatus>"""
        client = MockedDAVClient(xml_response)
        calendar = Calendar(client, url="/calendar/")

        # Only the exact-UID match should be returned
        result = calendar.get_object_by_uid(uid_exact)
        assert result.id == uid_exact

        # Searching for a UID that exists only as a substring of another should fail
        with pytest.raises(error.NotFoundError):
            calendar.get_object_by_uid("20010712T182145Z-123401@example.com-nope")

    def test_get_object_by_uid_returns_unparseable_todo(self):
        data = todo.replace("DUE;VALUE=DATE:20070501", "DUE:2007-05-01")
        calendar = Calendar(MockedDAVClient(_multistatus(data)), url="/dav/user/mycal/")

        task = calendar.get_object_by_uid("20070313T123432Z-456553@example.com")

        assert task.url.path == "/dav/user/mycal/daily.ics"
        assert "DUE:2007-05-01" in task.data


class TestAsyncGetObjectByUid:
    """Tests for async support in get_object_by_uid and friends (issue #642)."""

    def _make_multistatus(self, ical_data, href="/calendar/ev1.ics"):
        return f"""<d:multistatus xmlns:d="DAV:" xmlns:cal="urn:ietf:params:xml:ns:caldav">
  <d:response>
    <d:href>{href}</d:href>
    <d:propstat>
      <d:prop>
        <cal:calendar-data>{ical_data}</cal:calendar-data>
      </d:prop>
      <d:status>HTTP/1.1 200 OK</d:status>
    </d:propstat>
  </d:response>
</d:multistatus>"""

    def test_get_object_by_uid_returns_coroutine_for_async_client(self):
        """get_object_by_uid() must return a coroutine (not a result) when the
        client is an AsyncDAVClient, so that the caller can await it."""
        import asyncio

        from caldav.async_davclient import AsyncDAVClient

        xml_response = self._make_multistatus(ev1)
        client = MockedDAVClient(xml_response)
        client.__class__ = type("MockedAsyncDAVClient", (MockedDAVClient, AsyncDAVClient), {})
        calendar = Calendar(client, url="/calendar/")
        assert calendar.is_async_client
        uid = "20010712T182145Z-123401@example.com"
        result = calendar.get_object_by_uid(uid)
        # Must be a coroutine, not an Event/CalendarObjectResource
        assert asyncio.iscoroutine(result), (
            f"expected coroutine from async client, got {type(result)}"
        )
        result.close()  # clean up to avoid ResourceWarning

    def test_get_object_by_uid_async_returns_correct_object(self):
        """Awaiting the coroutine from get_object_by_uid() returns the right object."""
        import asyncio

        from caldav.async_davclient import AsyncDAVClient

        client = MockedDAVClient("")
        client.__class__ = type("MockedAsyncDAVClient", (MockedDAVClient, AsyncDAVClient), {})
        calendar = Calendar(client, url="/calendar/")
        uid = "20010712T182145Z-123401@example.com"

        # Build a real Event object that the mocked search will return
        fake_event = Event(client=client, url="/calendar/ev1.ics", data=ev1, parent=calendar)

        # Mock calendar.search as an async function returning our fake event
        async def fake_search(**kwargs):
            return [fake_event]

        calendar.search = fake_search

        obj = asyncio.run(calendar.get_object_by_uid(uid))
        assert obj.id == uid


class TestOrphanedRecurrenceSave:
    """Unit tests for save() behavior with orphaned recurrences (RECURRENCE-ID without master).

    Regression tests for commit 7269f179 (graceful adding of orphaned recurrences).
    """

    _orphan_ical = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Example//EN
BEGIN:VEVENT
UID:orphan-test-uid@example.com
DTSTAMP:20200101T000000Z
DTSTART:20200115T100000Z
DTEND:20200115T110000Z
RECURRENCE-ID:20200115T100000Z
SUMMARY:Orphaned recurrence (no master)
END:VEVENT
END:VCALENDAR"""

    def _make_orphan_event(self):
        """Return (event, mock_calendar) with RECURRENCE-ID set and master not found."""
        client = MockedDAVClient("")
        mock_calendar = mock.MagicMock()
        mock_calendar.is_async_client = False
        mock_calendar.url = URL("https://example.com/calendar/")
        mock_calendar.get_event_by_uid.side_effect = error.NotFoundError("master not found")
        event = Event(
            client=client,
            url="/calendar/orphan.ics",
            data=self._orphan_ical,
            parent=mock_calendar,
        )
        return event, mock_calendar

    def test_save_default_raises_when_master_missing(self):
        """save() with the default only_this_recurrence=True raises NotFoundError when master absent."""
        event, _ = self._make_orphan_event()
        with pytest.raises(error.NotFoundError):
            event.save()

    def test_save_none_falls_through_to_put_when_master_missing(self):
        """save(only_this_recurrence=None) calls _create() rather than raising when master absent."""
        event, _ = self._make_orphan_event()
        created = []
        event._create = lambda id=None, path=None, precondition="auto", wildcard=None: (
            created.append(True)
        )
        event.save(only_this_recurrence=None)
        assert created, "_create() must be called (PUT as-is) when master not found"

    def test_save_false_bypasses_master_lookup(self):
        """save(only_this_recurrence=False) skips the master lookup entirely and PUTs directly."""
        event, mock_calendar = self._make_orphan_event()
        created = []
        event._create = lambda id=None, path=None, precondition="auto", wildcard=None: (
            created.append(True)
        )
        event.save(only_this_recurrence=False)
        mock_calendar.get_event_by_uid.assert_not_called()
        assert created, "_create() must be called when only_this_recurrence=False"

    def test_add_object_orphan_does_not_raise_notfound(self):
        """Calendar.add_object() passes only_this_recurrence=None, so orphaned recurrences succeed."""
        client = MockedDAVClient("")
        calendar = Calendar(client, url="/calendar/")
        calendar.get_event_by_uid = mock.MagicMock(side_effect=error.NotFoundError("no master"))

        created = []
        original_create = CalendarObjectResource._create
        CalendarObjectResource._create = (
            lambda self_, id=None, path=None, precondition="auto", wildcard=None: created.append(
                True
            )
        )
        try:
            calendar.add_object(Event, self._orphan_ical)
        finally:
            CalendarObjectResource._create = original_create

        assert created, (
            "add_object() with orphaned recurrence must PUT without raising NotFoundError"
        )

    def test_save_orphan_found_by_uid_does_not_recurse(self):
        """The UID lookup for the master may return the orphan itself.  The
        merged result must be PUT once, not treated as a recurrence again
        (that recursed until RecursionError)."""
        event, mock_calendar = self._make_orphan_event()
        mock_calendar.get_event_by_uid.side_effect = None
        mock_calendar.get_event_by_uid.side_effect = lambda uid: Event(
            client=event.client,
            url="/calendar/orphan.ics",
            data=self._orphan_ical,
            parent=mock_calendar,
        )
        created = []
        with mock.patch.object(
            CalendarObjectResource,
            "_create",
            lambda self_, id=None, path=None, precondition="auto", wildcard=None: created.append(
                self_
            ),
        ):
            event.save()
        assert len(created) == 1
        assert mock_calendar.get_event_by_uid.call_count == 1

    def test_save_orphan_found_by_uid_does_not_recurse_async(self):
        """Async twin of test_save_orphan_found_by_uid_does_not_recurse."""
        import asyncio

        from caldav.async_davclient import AsyncDAVClient

        client = MockedDAVClient("")
        client.__class__ = type("MockedAsyncDAVClient", (MockedDAVClient, AsyncDAVClient), {})
        calendar = Calendar(client, url="/calendar/")
        lookups = []

        async def get_event_by_uid(uid):
            lookups.append(uid)
            return Event(
                client=client, url="/calendar/orphan.ics", data=self._orphan_ical, parent=calendar
            )

        calendar.get_event_by_uid = get_event_by_uid
        event = Event(
            client=client, url="/calendar/orphan.ics", data=self._orphan_ical, parent=calendar
        )
        created = []

        async def fake_create(
            self_,
            id=None,
            path=None,
            precondition="auto",
            wildcard=None,
        ):
            created.append(self_)

        with mock.patch.object(CalendarObjectResource, "_create", fake_create):
            asyncio.run(event.save())
        assert len(created) == 1
        assert len(lookups) == 1


class TestAsyncCalendarObjectResource:
    """Tests that CalendarObjectResource methods return coroutines (not None) for async clients.

    These guard against the pattern where a sync method calls self.save() or
    self.parent.some_method() without awaiting, silently discarding the coroutine.
    """

    completed_todo = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Example Corp.//CalDAV Client//EN
BEGIN:VTODO
UID:20070313T123432Z-456553@example.com
DTSTAMP:20070313T123432Z
DUE;VALUE=DATE:20070501
SUMMARY:Submit Quebec Income Tax Return for 2006
STATUS:COMPLETED
COMPLETED:20070501T000000Z
END:VTODO
END:VCALENDAR"""

    todo_with_relation = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Example Corp.//CalDAV Client//EN
BEGIN:VTODO
UID:20070313T123432Z-456553@example.com
DTSTAMP:20070313T123432Z
DUE;VALUE=DATE:20070501
SUMMARY:Submit Quebec Income Tax Return for 2006
RELATED-TO;RELTYPE=PARENT:parent-uid-001
STATUS:NEEDS-ACTION
END:VTODO
END:VCALENDAR"""

    def _make_async_client_and_calendar(self):
        from caldav.async_davclient import AsyncDAVClient

        client = MockedDAVClient("")
        client.__class__ = type("MockedAsyncDAVClient", (MockedDAVClient, AsyncDAVClient), {})
        calendar = Calendar(client, url="/calendar/")
        return client, calendar

    def test_uncomplete_returns_coroutine_for_async_client(self):
        """uncomplete() must return a coroutine for async clients, not silently discard save()."""
        import asyncio

        client, calendar = self._make_async_client_and_calendar()
        todo = Todo(
            client=client,
            url="/calendar/todo1.ics",
            data=self.completed_todo,
            parent=calendar,
        )
        result = todo.uncomplete()
        assert asyncio.iscoroutine(result), (
            f"expected coroutine from uncomplete(), got {type(result)}"
        )
        result.close()

    def test_uncomplete_async_saves_and_clears_status(self):
        """Awaiting uncomplete() must actually save the object and clear STATUS/COMPLETED."""
        import asyncio

        client, calendar = self._make_async_client_and_calendar()
        todo = Todo(
            client=client,
            url="/calendar/todo1.ics",
            data=self.completed_todo,
            parent=calendar,
        )

        saved = False

        async def fake_async_put(*args, **kwargs):
            nonlocal saved
            saved = True

        todo._async_send_put = fake_async_put
        asyncio.run(todo.uncomplete())

        assert saved, "uncomplete() did not PUT for async client"
        assert todo.icalendar_component.get("STATUS") == "NEEDS-ACTION"
        assert "COMPLETED" not in todo.icalendar_component

    def test_get_relatives_returns_coroutine_for_async_client(self):
        """get_relatives(fetch_objects=True) must return a coroutine for async clients."""
        import asyncio

        client, calendar = self._make_async_client_and_calendar()
        todo = Todo(
            client=client,
            url="/calendar/todo1.ics",
            data=self.todo_with_relation,
            parent=calendar,
        )
        result = todo.get_relatives()
        assert asyncio.iscoroutine(result), (
            f"expected coroutine from get_relatives(), got {type(result)}"
        )
        result.close()

    def test_get_relatives_async_returns_objects(self):
        """Awaiting get_relatives() must return fetched objects, not coroutines."""
        import asyncio

        client, calendar = self._make_async_client_and_calendar()
        todo = Todo(
            client=client,
            url="/calendar/todo1.ics",
            data=self.todo_with_relation,
            parent=calendar,
        )

        parent_todo = Todo(client=client, url="/calendar/parent.ics", data=ev1, parent=calendar)

        async def fake_get_object_by_uid(uid):
            return parent_todo

        calendar.get_object_by_uid = fake_get_object_by_uid

        result = asyncio.run(todo.get_relatives())
        assert "PARENT" in result
        parent_set = result["PARENT"]
        assert len(parent_set) == 1
        obj = next(iter(parent_set))
        assert obj is parent_todo, f"expected the parent todo object, got {obj!r}"

    def test_set_relation_returns_coroutine_for_async_client(self):
        """set_relation() must return a coroutine for async clients, not silently drop save()."""
        import asyncio

        client, calendar = self._make_async_client_and_calendar()
        todo = Todo(
            client=client,
            url="/calendar/todo1.ics",
            data=self.completed_todo,
            parent=calendar,
        )
        other_todo = Todo(
            client=client,
            url="/calendar/todo2.ics",
            data=self.completed_todo,
            parent=calendar,
        )
        # Patch id so set_relation can extract a UID without a full ical parse
        other_todo._id = "some-other-uid"

        result = todo.set_relation(other_todo, reltype="PARENT", set_reverse=False)
        assert asyncio.iscoroutine(result), (
            f"expected coroutine from set_relation(), got {type(result)}"
        )
        result.close()

    def test_accept_invite_returns_coroutine_for_async_client(self):
        """accept_invite() must return a coroutine for async clients."""
        import asyncio

        client, calendar = self._make_async_client_and_calendar()
        event = Event(client=client, url="/calendar/ev1.ics", data=ev1, parent=calendar)
        result = event.accept_invite()
        assert asyncio.iscoroutine(result), (
            f"expected coroutine from accept_invite(), got {type(result)}"
        )
        result.close()

    def test_add_organizer_explicit_arg_is_sync_safe_for_async_client(self):
        """add_organizer(explicit_arg) is pure in-memory: no network call, no await needed.
        It must work correctly even when the client is an async client."""
        from icalendar import vCalAddress

        client, calendar = self._make_async_client_and_calendar()
        event = Event(client=client, url="/calendar/ev1.ics", data=ev1, parent=calendar)
        event.add_organizer("organizer@example.com")
        organizer = event.icalendar_component.get("organizer")
        assert "organizer@example.com" in str(organizer)

    def test_add_organizer_no_arg_returns_coroutine_for_async_client(self):
        """add_organizer() without args must return a coroutine for async clients.

        Bug: today the code calls self.client.principal().get_vcal_address() without
        checking is_async_client first.  On an AsyncDAVClient, principal() is a
        coroutine function, so principal() returns a coroutine object.  Calling
        .get_vcal_address() on that coroutine raises AttributeError instead of
        returning a usable coroutine to the caller.
        """
        import asyncio

        from icalendar import vCalAddress

        client, calendar = self._make_async_client_and_calendar()
        event = Event(client=client, url="/calendar/ev1.ics", data=ev1, parent=calendar)

        async def async_principal():
            p = mock.MagicMock()
            p.get_vcal_address = mock.AsyncMock(return_value=vCalAddress("mailto:me@example.com"))
            return p

        client.principal = async_principal

        result = event.add_organizer()
        assert asyncio.iscoroutine(result), (
            f"expected a coroutine from add_organizer() on async client, got {type(result)}"
        )
        result.close()

    def test_add_organizer_no_arg_async_awaited_sets_organizer(self):
        """Awaiting add_organizer() without args on async client must set ORGANIZER correctly."""
        import asyncio

        from icalendar import vCalAddress

        client, calendar = self._make_async_client_and_calendar()
        event = Event(client=client, url="/calendar/ev1.ics", data=ev1, parent=calendar)

        async def async_principal():
            p = mock.MagicMock()
            p.get_vcal_address = mock.AsyncMock(return_value=vCalAddress("mailto:me@example.com"))
            return p

        client.principal = async_principal

        asyncio.run(event.add_organizer())
        organizer = event.icalendar_component.get("organizer")
        assert str(organizer) == "mailto:me@example.com"

    def test_save_with_invites_returns_coroutine_for_async_client(self):
        """save_with_invites() must return a coroutine for async clients (not silently drop save/organizer)."""
        import asyncio

        from icalendar import vCalAddress

        client, calendar = self._make_async_client_and_calendar()

        async def async_principal():
            p = mock.MagicMock()
            p.get_vcal_address = mock.AsyncMock(return_value=vCalAddress("mailto:me@example.com"))
            return p

        client.principal = async_principal

        result = calendar.save_with_invites(ev1, [])
        assert asyncio.iscoroutine(result), (
            f"expected coroutine from save_with_invites() on async client, got {type(result)}"
        )
        result.close()

    def test_save_with_invites_async_awaited_sets_organizer_and_saves(self):
        """Awaiting save_with_invites() on async client must set ORGANIZER and call put."""
        import asyncio

        from icalendar import vCalAddress

        client, calendar = self._make_async_client_and_calendar()

        async def async_principal():
            p = mock.MagicMock()
            p.get_vcal_address = mock.AsyncMock(return_value=vCalAddress("mailto:me@example.com"))
            return p

        client.principal = async_principal
        saved = False

        async def fake_async_put(*args, **kwargs):
            nonlocal saved
            saved = True
            r = mock.MagicMock()
            r.status = 201
            r.headers = []
            return r

        client.put = fake_async_put

        obj = asyncio.run(calendar.save_with_invites(ev1, []))
        assert saved, "save_with_invites() did not call put for async client"
        org = obj.icalendar_component.get("organizer")
        assert org is not None, "ORGANIZER must be set after awaiting save_with_invites()"
        assert "me@example.com" in str(org)

    def test_principal_freebusy_request_returns_coroutine_for_async_client(self):
        """Principal.freebusy_request() must return a coroutine for async clients."""
        import asyncio
        from datetime import datetime

        client, calendar = self._make_async_client_and_calendar()
        principal = Principal(client=client, url="/principals/me/")

        result = principal.freebusy_request(
            datetime(2024, 1, 1, 10, 0, 0),
            datetime(2024, 1, 1, 12, 0, 0),
            [],
        )
        assert asyncio.iscoroutine(result), (
            f"expected coroutine from Principal.freebusy_request() on async client, got {type(result)}"
        )
        result.close()


class TestCompleteRruleMode:
    """complete(handle_rrule=True) accepts both spellings of the
    thisandfuture rrule_mode, for sync and async clients alike.
    https://github.com/python-caldav/caldav/issues/735"""

    recurring_todo = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Example Corp.//CalDAV Client//EN
BEGIN:VTODO
UID:rrule-mode-test@example.com
DTSTAMP:20260101T000000Z
DTSTART:20260101T090000Z
DUE:20260101T100000Z
RRULE:FREQ=WEEKLY;COUNT=5
SUMMARY:Weekly chore
STATUS:NEEDS-ACTION
END:VTODO
END:VCALENDAR"""

    def _todo(self, client):
        return Todo(
            client=client,
            url="/calendar/todo1.ics",
            data=self.recurring_todo,
            parent=Calendar(client, url="/calendar/"),
        )

    def _assert_thisandfuture(self, todo):
        ranges = [
            c["RECURRENCE-ID"].params.get("RANGE")
            for c in todo.icalendar_instance.walk("VTODO")
            if "RECURRENCE-ID" in c
        ]
        assert "THISANDFUTURE" in ranges

    @pytest.mark.parametrize("mode", ["this_and_future", "thisandfuture"])
    def test_thisandfuture_sync(self, mode):
        todo = self._todo(MockedDAVClient(""))
        saves = []
        todo.save = lambda **kwargs: saves.append(kwargs)
        todo.complete(handle_rrule=True, rrule_mode=mode)
        assert saves == [{"increase_seqno": False}]
        self._assert_thisandfuture(todo)

    @pytest.mark.parametrize("mode", ["this_and_future", "thisandfuture"])
    def test_thisandfuture_async(self, mode):
        import asyncio

        from caldav.async_davclient import AsyncDAVClient

        client = MockedDAVClient("")
        client.__class__ = type("MockedAsyncDAVClient", (MockedDAVClient, AsyncDAVClient), {})
        todo = self._todo(client)
        saves = []

        async def fake_save(**kwargs):
            saves.append(kwargs)

        todo.save = fake_save
        asyncio.run(todo.complete(handle_rrule=True, rrule_mode=mode))
        assert saves == [{"increase_seqno": False}]
        self._assert_thisandfuture(todo)


class TestReverseRelationSaves:
    """add_object() fixes up reverse relations.  It should PUT only the objects
    that actually change - not a related object that already points back, and
    not the new object itself a second time."""

    @staticmethod
    def _todo(uid, related=None):
        rel = "RELATED-TO;RELTYPE=%s:%s\n" % related if related else ""
        return (
            "BEGIN:VCALENDAR\nVERSION:2.0\nPRODID:-//test//EN\nBEGIN:VTODO\n"
            f"UID:{uid}\nDTSTAMP:20260101T000000Z\nSUMMARY:{uid}\n{rel}"
            "END:VTODO\nEND:VCALENDAR\n"
        )

    def _setup(self, client, calendar, parent_has_reverse):
        child = Todo(
            client=client,
            url="/calendar/child.ics",
            data=self._todo("child", ("PARENT", "parent")),
            parent=calendar,
        )
        parent = Todo(
            client=client,
            url="/calendar/parent.ics",
            data=self._todo("parent", ("CHILD", "child") if parent_has_reverse else None),
            parent=calendar,
        )
        return child, parent

    @pytest.mark.parametrize("parent_has_reverse", [True, False])
    def test_fix_reverse_relations_saves_only_changed(self, parent_has_reverse):
        client = MockedDAVClient("")
        calendar = Calendar(client, url="/calendar/")
        child, parent = self._setup(client, calendar, parent_has_reverse)
        calendar.get_object_by_uid = lambda uid: parent
        saved = []
        with mock.patch.object(Todo, "save", lambda self, *a, **kw: saved.append(self.id)):
            child._handle_reverse_relations(fix=True)
        assert saved == ([] if parent_has_reverse else ["parent"])
        assert "child" in parent.get_relatives(fetch_objects=False)["CHILD"]

    @pytest.mark.parametrize("parent_has_reverse", [True, False])
    def test_fix_reverse_relations_saves_only_changed_async(self, parent_has_reverse):
        import asyncio

        from caldav.async_davclient import AsyncDAVClient

        client = MockedDAVClient("")
        client.__class__ = type("MockedAsyncDAVClient", (MockedDAVClient, AsyncDAVClient), {})
        calendar = Calendar(client, url="/calendar/")
        child, parent = self._setup(client, calendar, parent_has_reverse)

        async def get_object_by_uid(uid):
            return parent

        async def save(self, *a, **kw):
            saved.append(self.id)

        calendar.get_object_by_uid = get_object_by_uid
        saved = []
        with mock.patch.object(Todo, "save", save):
            asyncio.run(child._handle_reverse_relations(fix=True))
        assert saved == ([] if parent_has_reverse else ["parent"])


class TestSequenceOnSave:
    """SEQUENCE handling on the save paths, see
    https://github.com/python-caldav/caldav/issues/739

    save() bumps SEQUENCE by default; every public path that ends up in
    save() must honour ``increase_seqno``, and paths that are not an
    organizer revision must not bump it."""

    _ical = (
        "BEGIN:VCALENDAR\nVERSION:2.0\nPRODID:-//test//EN\nBEGIN:VEVENT\n"
        "UID:seq-test@example.com\nDTSTAMP:20260101T000000Z\n"
        "DTSTART:20260601T100000Z\nDURATION:PT1H\nSEQUENCE:3\nSUMMARY:seq\n"
        "END:VEVENT\nEND:VCALENDAR\n"
    )

    _recurring = (
        "BEGIN:VCALENDAR\nVERSION:2.0\nPRODID:-//test//EN\nBEGIN:VEVENT\n"
        "UID:seq-rec@example.com\nDTSTAMP:20260101T000000Z\n"
        "DTSTART:20260601T100000Z\nDURATION:PT1H\nRRULE:FREQ=DAILY;COUNT=5\n"
        "SEQUENCE:2\nSUMMARY:master\nEND:VEVENT\nEND:VCALENDAR\n"
    )

    _override = (
        "BEGIN:VCALENDAR\nVERSION:2.0\nPRODID:-//test//EN\nBEGIN:VEVENT\n"
        "UID:seq-rec@example.com\nDTSTAMP:20260101T000000Z\n"
        "RECURRENCE-ID:20260602T100000Z\n"
        "DTSTART:20260602T120000Z\nDURATION:PT1H\n"
        "SEQUENCE:2\nSUMMARY:moved\nEND:VEVENT\nEND:VCALENDAR\n"
    )

    @staticmethod
    def _async_client():
        from caldav.async_davclient import AsyncDAVClient

        client = MockedDAVClient("")
        client.__class__ = type("MockedAsyncDAVClient", (MockedDAVClient, AsyncDAVClient), {})
        return client

    @staticmethod
    def _sequences(obj):
        return [
            int(c["SEQUENCE"])
            for c in obj.icalendar_instance.subcomponents
            if not isinstance(c, icalendar.Timezone)
        ]

    @staticmethod
    def _put_sync(func):
        put = []
        with mock.patch.object(
            CalendarObjectResource,
            "_create",
            lambda self_, id=None, path=None, precondition="auto", wildcard=None: put.append(self_),
        ):
            func()
        assert len(put) == 1
        return put[0]

    @staticmethod
    def _put_async(coro_func):
        import asyncio

        put = []

        async def fake_create(
            self_,
            id=None,
            path=None,
            precondition="auto",
            wildcard=None,
        ):
            put.append(self_)

        with mock.patch.object(CalendarObjectResource, "_create", fake_create):
            asyncio.run(coro_func())
        assert len(put) == 1
        return put[0]

    def _event(self, client):
        return Event(
            client,
            url="/calendar/x.ics",
            data=self._ical,
            parent=Calendar(client, url="/calendar/"),
        )

    def test_save_default_bumps(self):
        event = self._event(MockedDAVClient(""))
        assert self._sequences(self._put_sync(event.save)) == [4]

    def test_save_increase_seqno_false(self):
        event = self._event(MockedDAVClient(""))
        put = self._put_sync(lambda: event.save(increase_seqno=False))
        assert self._sequences(put) == [3]

    @pytest.mark.parametrize("method", ["add_event", "save_event", "add_object", "save_object"])
    def test_add_object_passes_increase_seqno(self, method):
        client = MockedDAVClient("")
        calendar = Calendar(client, url="/calendar/")
        largs = (Event,) if method.endswith("object") else ()
        put = self._put_sync(
            lambda: getattr(calendar, method)(*largs, self._ical, increase_seqno=False)
        )
        assert self._sequences(put) == [3]
        assert "SEQNO" not in put.data.upper()

    def test_add_event_default_bumps(self):
        ## Documents the (unchanged) default
        client = MockedDAVClient("")
        calendar = Calendar(client, url="/calendar/")
        put = self._put_sync(lambda: calendar.add_event(self._ical))
        assert self._sequences(put) == [4]

    def test_add_event_passes_increase_seqno_async(self):
        client = self._async_client()
        calendar = Calendar(client, url="/calendar/")
        put = self._put_async(lambda: calendar.add_event(self._ical, increase_seqno=False))
        assert self._sequences(put) == [3]
        assert "SEQNO" not in put.data.upper()

    def test_save_with_invites_passes_increase_seqno(self):
        client = MockedDAVClient("")
        calendar = Calendar(client, url="/calendar/")
        with mock.patch.object(CalendarObjectResource, "add_organizer"):
            put = self._put_sync(
                lambda: calendar.save_with_invites(self._ical, [], increase_seqno=False)
            )
        assert self._sequences(put) == [3]

    def test_save_with_invites_passes_increase_seqno_async(self):
        client = self._async_client()
        calendar = Calendar(client, url="/calendar/")

        async def add_organizer(self_):
            pass

        with mock.patch.object(CalendarObjectResource, "add_organizer", add_organizer):
            put = self._put_async(
                lambda: calendar.save_with_invites(self._ical, [], increase_seqno=False)
            )
        assert self._sequences(put) == [3]

    def _override_setup(self, client, calendar):
        master = Event(client, url="/calendar/rec.ics", data=self._recurring, parent=calendar)
        override = Event(client, url="/calendar/rec.ics", data=self._override, parent=calendar)
        return master, override

    @pytest.mark.parametrize("increase_seqno", [True, False])
    def test_save_recurrence_bumps_the_override_not_the_master(self, increase_seqno):
        client = MockedDAVClient("")
        calendar = Calendar(client, url="/calendar/")
        master, override = self._override_setup(client, calendar)
        calendar.get_event_by_uid = lambda uid: master
        put = self._put_sync(lambda: override.save(increase_seqno=increase_seqno))
        assert self._sequences(put) == [2, 3 if increase_seqno else 2]

    @pytest.mark.parametrize("increase_seqno", [True, False])
    def test_save_recurrence_bumps_the_override_not_the_master_async(self, increase_seqno):
        client = self._async_client()
        calendar = Calendar(client, url="/calendar/")
        master, override = self._override_setup(client, calendar)

        async def get_event_by_uid(uid):
            return master

        calendar.get_event_by_uid = get_event_by_uid
        put = self._put_async(lambda: override.save(increase_seqno=increase_seqno))
        assert self._sequences(put) == [2, 3 if increase_seqno else 2]

    @pytest.mark.parametrize("increase_seqno", [True, False])
    def test_save_recurrence_override_without_sequence(self, increase_seqno):
        ## An override without SEQUENCE under a master that has one gets
        ## the master's SEQUENCE + 1, so the change is still announced.
        client = MockedDAVClient("")
        calendar = Calendar(client, url="/calendar/")
        master, override = self._override_setup(client, calendar)
        override.icalendar_component.pop("SEQUENCE")
        calendar.get_event_by_uid = lambda uid: master
        put = self._put_sync(lambda: override.save(increase_seqno=increase_seqno))
        comps = [c for c in put.icalendar_instance.subcomponents if "RECURRENCE-ID" in c]
        assert int(put.icalendar_instance.subcomponents[0]["SEQUENCE"]) == 2
        if increase_seqno:
            assert int(comps[0]["SEQUENCE"]) == 3
        else:
            assert "SEQUENCE" not in comps[0]

    @pytest.mark.parametrize("increase_seqno", [True, False])
    def test_save_recurrence_override_without_sequence_async(self, increase_seqno):
        client = self._async_client()
        calendar = Calendar(client, url="/calendar/")
        master, override = self._override_setup(client, calendar)
        override.icalendar_component.pop("SEQUENCE")

        async def get_event_by_uid(uid):
            return master

        calendar.get_event_by_uid = get_event_by_uid
        put = self._put_async(lambda: override.save(increase_seqno=increase_seqno))
        comps = [c for c in put.icalendar_instance.subcomponents if "RECURRENCE-ID" in c]
        assert int(put.icalendar_instance.subcomponents[0]["SEQUENCE"]) == 2
        if increase_seqno:
            assert int(comps[0]["SEQUENCE"]) == 3
        else:
            assert "SEQUENCE" not in comps[0]

    def _invite(self, client):
        data = self._ical.replace("PRODID:-//test//EN\n", "PRODID:-//test//EN\nMETHOD:REQUEST\n")
        return Event(client, url="/inbox/x.ics", data=data)

    def test_reply_to_invite_does_not_bump(self):
        """An attendee's PARTSTAT reply is not an organizer revision"""
        client = MockedDAVClient("")
        invite = self._invite(client)
        target = mock.MagicMock()
        with (
            mock.patch.object(client.features, "is_supported", return_value=False),
            mock.patch.object(client, "principal"),
            mock.patch.object(Event, "change_attendee_status"),
        ):
            invite.accept_invite(calendar=target)
        target.add_event.assert_called_once()
        assert target.add_event.call_args.kwargs.get("increase_seqno") is False

    def test_reply_to_invite_does_not_bump_auto_schedule(self):
        client = MockedDAVClient("")
        invite = self._invite(client)
        existing = mock.MagicMock()
        cal = mock.MagicMock()
        cal.event_by_uid.return_value = existing
        principal = mock.MagicMock()
        principal.calendars.return_value = [cal]
        with (
            mock.patch.object(client.features, "is_supported", return_value=True),
            mock.patch.object(client, "principal", return_value=principal),
            mock.patch.object(Event, "change_attendee_status"),
        ):
            invite.accept_invite(calendar=mock.MagicMock())
        existing.save.assert_called_once_with(increase_seqno=False)

    def test_reply_to_invite_does_not_bump_async(self):
        import asyncio

        client = self._async_client()
        client.username = "attendee@example.com"
        invite = self._invite(client)
        target = mock.MagicMock()
        target.add_event = mock.AsyncMock()
        principal = mock.MagicMock()
        principal.get_property = mock.AsyncMock(return_value=None)
        with (
            mock.patch.object(client.features, "is_supported", return_value=False),
            mock.patch.object(client, "principal", mock.AsyncMock(return_value=principal)),
            mock.patch.object(Event, "change_attendee_status", mock.AsyncMock()),
        ):
            asyncio.run(invite.accept_invite(calendar=target))
        target.add_event.assert_awaited_once()
        assert target.add_event.call_args.kwargs.get("increase_seqno") is False

    def test_reply_to_invite_does_not_bump_auto_schedule_async(self):
        import asyncio

        client = self._async_client()
        client.username = "attendee@example.com"
        invite = self._invite(client)
        existing = mock.MagicMock()
        existing.load = mock.AsyncMock()
        existing.save = mock.AsyncMock()
        existing.change_attendee_status = mock.AsyncMock()
        cal = mock.MagicMock()
        cal.event_by_uid = mock.AsyncMock(return_value=existing)
        principal = mock.MagicMock()
        principal.get_property = mock.AsyncMock(return_value=None)
        principal.calendars = mock.AsyncMock(return_value=[cal])
        with (
            mock.patch.object(client.features, "is_supported", return_value=True),
            mock.patch.object(client, "principal", mock.AsyncMock(return_value=principal)),
            mock.patch.object(Event, "change_attendee_status", mock.AsyncMock()),
        ):
            asyncio.run(invite.accept_invite(calendar=mock.MagicMock()))
        existing.save.assert_awaited_once_with(increase_seqno=False)


class TestOlsonTzidHint:
    @staticmethod
    def _add_event(client: DAVClient, *largs: Any, **kwargs: Any) -> CalendarObjectResource:
        put = []
        with mock.patch.object(
            CalendarObjectResource, "_create", lambda self_, *largs, **kwargs: put.append(self_)
        ):
            Calendar(client, url="/calendar/").add_event(*largs, **kwargs)
        return put[0]

    @staticmethod
    def _berlin() -> datetime:
        return datetime(2026, 6, 6, 20, tzinfo=ZoneInfo("Europe/Berlin"))

    @pytest.mark.parametrize(
        "support, vtimezone",
        [
            (None, True),
            ("unsupported", True),
            ("fragile", True),
            ("quirk", False),
            ("full", False),
        ],
    )
    def test_add_event_sends_vtimezone_unless_olson_tzid_is_full(
        self, support: str | None, vtimezone: bool
    ) -> None:
        from caldav.compatibility_hints import FeatureSet

        client = MockedDAVClient("")
        if support:
            client.features = FeatureSet({"save-load.icalendar.olson-tzid": {"support": support}})
        put = self._add_event(client, summary="tz", dtstart=self._berlin())
        assert "DTSTART;TZID=Europe/Berlin:20260606T200000" in put.data
        assert ("BEGIN:VTIMEZONE" in put.data) is vtimezone

    def test_add_event_passes_add_vtimezones_on(self) -> None:
        put = self._add_event(
            MockedDAVClient(""), summary="tz", dtstart=self._berlin(), add_vtimezones=False
        )
        assert "VTIMEZONE" not in put.data

    def test_add_vtimezones_true_overrides_the_hint(self) -> None:
        from caldav.compatibility_hints import FeatureSet

        client = MockedDAVClient("")
        client.features = FeatureSet({"save-load.icalendar.olson-tzid": {"support": "full"}})
        put = self._add_event(client, summary="tz", dtstart=self._berlin(), add_vtimezones=True)
        assert "BEGIN:VTIMEZONE" in put.data

    def test_add_vtimezones_does_not_become_a_property(self) -> None:
        ical = icalendar.Calendar.from_ical(
            "BEGIN:VCALENDAR\nVERSION:2.0\nPRODID:-//test//EN\n"
            "BEGIN:VTIMEZONE\nTZID:Europe/Berlin\n"
            "BEGIN:STANDARD\nDTSTART:19701025T030000\n"
            "TZOFFSETFROM:+0200\nTZOFFSETTO:+0100\n"
            "END:STANDARD\nEND:VTIMEZONE\n"
            "BEGIN:VEVENT\nUID:complete@example.com\nDTSTAMP:20261101T000000Z\n"
            "DTSTART;TZID=Europe/Berlin:20261207T130000\nSUMMARY:complete\n"
            "END:VEVENT\nEND:VCALENDAR\n"
        )
        put = self._add_event(MockedDAVClient(""), ical, add_vtimezones=False)
        assert put.icalendar_instance.to_ical() == ical.to_ical()


class TestFreeBusyQuery:
    """Calendar.freebusy_request(), the RFC4791 free-busy-query REPORT (section 7.10)."""

    START = datetime(2026, 10, 12, 10, tzinfo=timezone.utc)
    END = datetime(2026, 10, 13, 2, tzinfo=timezone.utc)
    EXACT = {"start": "20261012T100000Z", "end": "20261013T020000Z"}
    WIDENED = {"start": "20261011T100000Z", "end": "20261014T020000Z"}

    ## An answer as in RFC4791 section 7.10, for the range with a day more on each side
    ANSWER = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Example Corp.//CalDAV Server//EN
BEGIN:VFREEBUSY
DTSTAMP:20261001T000000Z
DTSTART:20261011T100000Z
DTEND:20261014T020000Z
{}END:VFREEBUSY
END:VCALENDAR
"""

    STANDARD_ANSWER = ANSWER.format("""UID:fb-1
ORGANIZER:mailto:a@example.com
FREEBUSY;FBTYPE=BUSY-TENTATIVE:20261013T010000Z/20261013T030000Z
FREEBUSY:20261011T120000Z/20261011T130000Z,20261012T090000Z/20261012T110000Z
FREEBUSY:20261012T080000Z/20261012T100000Z
FREEBUSY:20261012T120000Z/PT1H
FREEBUSY:20261013T020000Z/20261013T030000Z
""")

    ## Radicale 3.8.1 for a UTC and a tentative event
    RADICALE_ANSWER = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//PYVOBJECT//NONSGML Version 0.9.9//EN
BEGIN:VFREEBUSY
DTSTART:20261012T090000Z
DTEND:20261012T110000Z
DTSTAMP:20261001T000000Z
FBTYPE:BUSY
END:VFREEBUSY
BEGIN:VFREEBUSY
DTSTART:20261012T120000Z
DTEND:20261012T130000Z
DTSTAMP:20261001T000000Z
FBTYPE:BUSY-TENTATIVE
END:VFREEBUSY
END:VCALENDAR
"""

    ## Radicale 3.8.1 when nothing is busy
    EMPTY_ANSWER = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//PYVOBJECT//NONSGML Version 0.9.9//EN
END:VCALENDAR
"""

    MULTISTATUS = (
        '<?xml version="1.0"?>\n<multistatus xmlns="DAV:"><response>'
        "<href>/cal/a.ics</href></response></multistatus>"
    )

    RANGE = ["DTSTART:20261012T100000Z", "DTEND:20261013T020000Z"]
    IN_RANGE = "FREEBUSY:20261012T120000Z/20261012T130000Z"
    STANDARD_PERIODS = [
        "FREEBUSY:20261012T100000Z/20261012T110000Z",
        "FREEBUSY:20261012T120000Z/PT1H",
        "FREEBUSY;FBTYPE=BUSY-TENTATIVE:20261013T010000Z/20261013T020000Z",
    ]

    MANY_PERIODS = "FREEBUSY;X-A={}:" + ",".join(["20261012T120000Z/PT1H"] * 100) + "\n"

    ## answers for the wider range that can't be used
    UNUSABLE = [
        pytest.param(RADICALE_ANSWER, 200, id="radicale_vfreebusy_per_busy_time"),
        pytest.param(EMPTY_ANSWER, 200, id="radicale_nothing_busy"),
        pytest.param(MULTISTATUS, 207, id="radicale_before_3_2_3_multistatus"),
        pytest.param("", 200, id="empty"),
        pytest.param("<html><body>Error</body></html>", 200, id="html"),
        pytest.param(ANSWER.format("FREEBUSY:20261012T110000Z\n"), 200, id="no_period"),
        pytest.param(ANSWER.format("FREEBUSY;VALUE=TEXT:busy\n"), 200, id="text_value"),
        pytest.param(
            ANSWER.format("FREEBUSY;VALUE=DATE-TIME:20261012T110000Z\n"), 200, id="date_time_value"
        ),
        pytest.param(
            ANSWER.replace("20261011T100000Z", "20261012T090000").format(""),
            200,
            id="floating_dtstart",
        ),
        pytest.param(
            ANSWER.replace("20261014T020000Z", "20261012T090000Z").format(""),
            200,
            id="ends_before_the_range",
        ),
        pytest.param(
            f"BEGIN:VFREEBUSY\nDTSTAMP:20261001T000000Z\n{IN_RANGE}\nEND:VFREEBUSY\n",
            200,
            id="vfreebusy_without_vcalendar",
        ),
        pytest.param(
            ANSWER.format("FREEBUSY:20261012T110000/20261012T120000\n"), 200, id="floating_period"
        ),
        pytest.param(
            ANSWER.format("FREEBUSY;TZID=/example.org/Nowhere:20261012T110000/20261012T120000\n"),
            200,
            id="unknown_tzid",
        ),
        pytest.param(
            ANSWER.format("FREEBUSY;TZID=Europe:20261012T110000/PT1H\n"),
            200,
            id="tzid_that_is_a_directory",
        ),
        pytest.param(
            ANSWER.format(
                f"BEGIN:VFREEBUSY\nDTSTAMP:20261001T000000Z\n{IN_RANGE}\nEND:VFREEBUSY\n"
            ),
            200,
            id="vfreebusy_in_a_vfreebusy",
        ),
        pytest.param(
            ANSWER.format(f"{IN_RANGE}\n")
            .replace("BEGIN:VCALENDAR\nVERSION:2.0", "BEGIN:VEVENT\nUID:x")
            .replace("END:VCALENDAR", "END:VEVENT"),
            200,
            id="vfreebusy_in_a_vevent",
        ),
        pytest.param(
            ANSWER.format(MANY_PERIODS.format("a" * 3000)), 200, id="long_parameter_repeated"
        ),
        pytest.param(
            ANSWER.format(f"{IN_RANGE}\nEND:VFREEBUSY\nBEGIN:VEVENT\nUID:x\n")
            .replace("END:VFREEBUSY\nEND:VCALENDAR", "END:VEVENT\nEND:VCALENDAR")
            .replace("UID:x\n", "UID:x\n" + MANY_PERIODS.format("a" * 3000)),
            200,
            id="long_parameter_repeated_in_a_vevent",
        ),
        pytest.param(
            STANDARD_ANSWER.replace("UID:fb-1", "UID:\udcff"),
            200,
            id="not_utf_8",
        ),
    ]

    @staticmethod
    def _response(answer: Exception | tuple[str, int] | str) -> Exception | DAVResponse:
        if isinstance(answer, Exception):
            return answer
        text, status = answer if isinstance(answer, tuple) else (answer, 200)
        return DAVResponse.from_bytes(text.encode(errors="surrogateescape"), status_code=status)

    def _request(
        self,
        mode: str,
        *answers: Exception | tuple[str, int] | str,
        start: datetime | date | None = START,
        end: datetime | date | None = END,
        **kwargs: Any,
    ) -> tuple[FreeBusy, list[dict[str, str]]]:
        """The FreeBusy object, and the ranges the server was asked for"""
        responses = [self._response(answer) for answer in answers]
        if mode == "async":
            from caldav.async_davclient import AsyncDAVClient

            client = AsyncDAVClient(url="https://caldav.example.com/dav/")
            client.report = mock.AsyncMock(side_effect=responses)
        else:
            client = DAVClient(url="https://caldav.example.com/dav/")
            client.report = mock.Mock(side_effect=responses)
        calendar = Calendar(client=client, url="https://caldav.example.com/dav/cal/")
        freebusy = calendar.freebusy_request(start, end, **kwargs)
        if mode == "async":
            import asyncio

            freebusy = asyncio.run(freebusy)
        ranges = []
        for call in client.report.call_args_list:
            [time_range] = lxml.etree.fromstring(to_wire(call.args[1])).xpath(
                "//C:time-range", namespaces={"C": "urn:ietf:params:xml:ns:caldav"}
            )
            ranges.append(dict(time_range.attrib))
        return freebusy, ranges

    @staticmethod
    def _lines(component: icalendar.Component) -> tuple[list[str], list[str]]:
        """The FREEBUSY lines in the order they have, and the other
        properties but DTSTAMP sorted"""
        lines = [str(line) for line in component.content_lines() if line]
        return (
            [line for line in lines if line.startswith("FREEBUSY")],
            sorted(
                line
                for line in lines
                if not line.startswith(("FREEBUSY", "BEGIN:", "END:", "DTSTAMP"))
            ),
        )

    @pytest.fixture(params=["sync", "async"])
    def mode(self, request: pytest.FixtureRequest) -> str:
        return request.param

    @pytest.mark.parametrize(
        ("answer", "periods", "properties"),
        [
            pytest.param(
                STANDARD_ANSWER,
                STANDARD_PERIODS,
                ["ORGANIZER:mailto:a@example.com", "UID:fb-1"],
                id="standard",
            ),
            pytest.param(
                ANSWER.format("FREEBUSY:20261011T120000Z/20261011T130000Z\n"),
                [],
                [],
                id="busy_only_in_the_day_more",
            ),
            pytest.param(
                ANSWER.format("FREEBUSY;TZID=Europe/Berlin:20261012T100000/20261012T130000\n"),
                ["FREEBUSY:20261012T100000Z/20261012T110000Z"],
                [],
                id="zoned_in_utc",
            ),
            pytest.param(
                ANSWER.format("FREEBUSY;TZID=Europe/Berlin:20261011T100000/20261011T110000\n"),
                [],
                [],
                id="zoned_only_in_the_day_more",
            ),
            pytest.param(
                ANSWER.replace("DTEND:20261014T020000Z", "DURATION:P3D").format(IN_RANGE + "\n"),
                [IN_RANGE],
                [],
                id="duration_replaced",
            ),
        ],
    )
    def test_answer_for_a_day_more_on_each_side_is_cut(
        self, mode: str, answer: str, periods: list[str], properties: list[str]
    ) -> None:
        freebusy, ranges = self._request(mode, answer)
        assert ranges == [self.WIDENED]
        [component] = freebusy.icalendar_instance.walk("VFREEBUSY")
        assert self._lines(component) == (periods, sorted(self.RANGE + properties))
        assert "DTSTAMP" in component
        [read] = icalendar.Calendar.from_ical(freebusy.data).walk("VFREEBUSY")
        assert self._lines(read) == self._lines(component)

    def test_every_vfreebusy_is_cut_and_keeps_its_properties(self, mode: str) -> None:
        answer = self.ANSWER.format(
            f"UID:fb-1\nFREEBUSY:20261012T090000Z/20261012T110000Z\nEND:VFREEBUSY\n"
            f"BEGIN:VFREEBUSY\nDTSTAMP:20261001T000000Z\nUID:fb-2\n{self.IN_RANGE}\n"
        )
        freebusy, ranges = self._request(mode, answer)
        assert ranges == [self.WIDENED]
        first, second = freebusy.icalendar_instance.walk("VFREEBUSY")
        assert self._lines(first) == (
            ["FREEBUSY:20261012T100000Z/20261012T110000Z"],
            sorted(self.RANGE + ["UID:fb-1"]),
        )
        assert self._lines(second) == ([self.IN_RANGE], sorted(self.RANGE + ["UID:fb-2"]))

    @pytest.mark.parametrize(
        ("start", "end", "time_range", "properties"),
        [
            pytest.param(
                datetime(2026, 10, 12, 12, tzinfo=ZoneInfo("Europe/Berlin")),
                datetime(2026, 10, 13, 4, tzinfo=ZoneInfo("Europe/Berlin")),
                WIDENED,
                RANGE,
                id="zoned",
            ),
            pytest.param(
                date(2026, 10, 12),
                date(2026, 10, 13),
                {"start": "20261011T000000Z", "end": "20261014T000000Z"},
                ["DTSTART:20261012T000000Z", "DTEND:20261013T000000Z"],
                id="dates",
            ),
            pytest.param(
                START.replace(microsecond=500000),
                END.replace(microsecond=500000),
                WIDENED,
                RANGE,
                id="microseconds",
            ),
            pytest.param(
                None,
                END,
                {"end": "20261014T020000Z"},
                ["DTSTART:20261011T100000Z", "DTEND:20261013T020000Z"],
                id="open_start",
            ),
            pytest.param(
                START,
                None,
                {"start": "20261011T100000Z"},
                ["DTSTART:20261012T100000Z", "DTEND:20261014T020000Z"],
                id="open_end",
            ),
        ],
    )
    def test_range_in_utc(
        self,
        mode: str,
        start: datetime | date | None,
        end: datetime | date | None,
        time_range: dict[str, str],
        properties: list[str],
    ) -> None:
        freebusy, ranges = self._request(
            mode, self.ANSWER.format(self.IN_RANGE + "\n"), start=start, end=end
        )
        assert ranges == [time_range]
        [component] = freebusy.icalendar_instance.walk("VFREEBUSY")
        assert self._lines(component) == ([self.IN_RANGE], sorted(properties))
        assert freebusy.icalendar_instance == icalendar.Calendar.from_ical(freebusy.data)

    def test_datetime_of_another_class_is_taken_as_the_time_it_is(self, mode: str) -> None:
        """astimezone() of a pandas.Timestamp needs the time zone"""

        class Timestamp(datetime):
            def astimezone(self, tz: tzinfo) -> "Timestamp":
                return super().astimezone(tz)

        freebusy, ranges = self._request(
            mode,
            self.STANDARD_ANSWER,
            start=Timestamp(2026, 10, 12, 10, tzinfo=timezone.utc),
            end=Timestamp(2026, 10, 13, 2, tzinfo=timezone.utc),
        )
        assert ranges == [self.WIDENED]
        [component] = freebusy.icalendar_instance.walk("VFREEBUSY")
        assert self._lines(component)[0] == self.STANDARD_PERIODS

    def test_time_range_of_a_time_that_is_no_datetime_is_in_utc(self) -> None:
        """arrow.Arrow isn't a datetime"""

        class Arrow:
            def astimezone(self, tz: tzinfo) -> datetime:
                zone = timezone(timedelta(hours=2))
                return datetime(2026, 10, 12, 10, 20, 30, tzinfo=zone).astimezone(tz)

        assert cdav.TimeRange(Arrow(), None).attributes["start"] == "20261012T082030Z"

    @pytest.mark.parametrize(
        "lines",
        [
            pytest.param("FREEBUSY;X-A=" + "a" * 3000 + IN_RANGE[8:] + "\n", id="long_parameter"),
            pytest.param(
                MANY_PERIODS.replace("X-A={}", "FBTYPE=BUSY-UNAVAILABLE"), id="many_periods"
            ),
            pytest.param(
                "FREEBUSY;FBTYPE=BUSY-UNAVAILABLE;TZID=America/North_Dakota/New_Salem:"
                + ",".join(["20261012T090000/PT1H"] * 100)
                + "\n",
                id="many_periods_with_tzid",
            ),
        ],
    )
    def test_answer_that_does_not_become_much_longer_is_cut(self, mode: str, lines: str) -> None:
        _, ranges = self._request(mode, self.ANSWER.format(lines))
        assert ranges == [self.WIDENED]

    def test_range_up_to_the_last_datetime(self, mode: str) -> None:
        _, ranges = self._request(
            mode, self.STANDARD_ANSWER, end=datetime.max.replace(tzinfo=timezone.utc)
        )
        assert ranges == [{"start": "20261011T100000Z", "end": "99991231T235959Z"}]

    @pytest.mark.parametrize(("answer", "status"), UNUSABLE)
    def test_answer_that_cant_be_cut_is_asked_for_again_without_the_day_more(
        self, mode: str, answer: str, status: int
    ) -> None:
        """Busy times out of the range must not leak from the first answer"""
        freebusy, ranges = self._request(mode, (answer, status), self.STANDARD_ANSWER)
        assert ranges == [self.WIDENED, self.EXACT]
        assert freebusy.data == FreeBusy(freebusy.parent, self.STANDARD_ANSWER).data

    @pytest.mark.parametrize(
        "exception",
        [
            error.ResponseError,
            ValueError,
            TypeError,
            AttributeError,
            OverflowError,
            OSError,
            RecursionError,
            AssertionError,
            KeyError,
            IndexError,
            struct.error,
        ],
    )
    def test_answer_icalendar_fails_on_is_asked_for_again(
        self, mode: str, exception: type[Exception]
    ) -> None:
        """icalendar 6 raises AttributeError for a FREEBUSY period of dates,
        for example, which icalendar 7 reads"""
        with mock.patch("caldav.collection.vcal.parse_ical", side_effect=exception("unreadable")):
            freebusy, ranges = self._request(mode, self.STANDARD_ANSWER, self.STANDARD_ANSWER)
        assert ranges == [self.WIDENED, self.EXACT]
        assert freebusy.data == FreeBusy(freebusy.parent, self.STANDARD_ANSWER).data

    @pytest.mark.parametrize(
        "exception",
        [
            error.ResponseError,
            ValueError,
            TypeError,
            AttributeError,
            OverflowError,
            OSError,
            RecursionError,
            AssertionError,
            KeyError,
            IndexError,
            struct.error,
        ],
    )
    def test_answer_icalendar_cant_write_is_asked_for_again(
        self, mode: str, exception: type[Exception]
    ) -> None:
        """icalendar 7 reads CATEGORIES with VALUE=BINARY, but raises
        TypeError when it should write them"""
        with mock.patch.object(icalendar.Calendar, "to_ical", side_effect=exception("unwritable")):
            freebusy, ranges = self._request(mode, self.STANDARD_ANSWER, self.STANDARD_ANSWER)
        assert ranges == [self.WIDENED, self.EXACT]
        assert freebusy.data == FreeBusy(freebusy.parent, self.STANDARD_ANSWER).data

    def test_answer_nested_too_deeply_is_asked_for_again(self, mode: str) -> None:
        with mock.patch.object(icalendar.Calendar, "walk", side_effect=RecursionError):
            freebusy, ranges = self._request(mode, self.STANDARD_ANSWER, self.STANDARD_ANSWER)
        assert ranges == [self.WIDENED, self.EXACT]
        assert freebusy.data == FreeBusy(freebusy.parent, self.STANDARD_ANSWER).data

    def test_error_from_the_parse_other_than_those_is_raised(self, mode: str) -> None:
        with mock.patch("caldav.collection.vcal.parse_ical", side_effect=RuntimeError("bug")):
            with pytest.raises(RuntimeError, match="bug"):
                self._request(mode, self.STANDARD_ANSWER)

    def test_error_from_the_cut_other_than_valueerror_is_raised(self, mode: str) -> None:
        with mock.patch("caldav.collection.cut_freebusy", side_effect=TypeError("bug")):
            with pytest.raises(TypeError, match="bug"):
                self._request(mode, self.STANDARD_ANSWER)

    @pytest.mark.parametrize("status", [400, 413, 500, 504, 507])
    def test_failed_query_is_made_again_without_the_day_more(self, mode: str, status: int) -> None:
        """Radicale answers 400 if an event has max_freebusy_occurrence occurrences or more"""
        freebusy, ranges = self._request(mode, ("", status), self.STANDARD_ANSWER)
        assert ranges == [self.WIDENED, self.EXACT]
        assert freebusy.data == FreeBusy(freebusy.parent, self.STANDARD_ANSWER).data

    def test_query_that_fails_for_exactly_the_range_too_raises(self, mode: str) -> None:
        with pytest.raises(error.ReportError):
            self._request(mode, ("", 400), ("", 400))

    def test_missing_calendar_is_asked_for_only_once(self, mode: str) -> None:
        with pytest.raises(error.NotFoundError):
            self._request(mode, ("", 404))

    @pytest.mark.parametrize(
        ("exception", "again"),
        [
            *(
                pytest.param(error.AuthorizationError(preconditions=[tag]), True, id=tag)
                for tag in (
                    "{DAV:}number-of-matches-within-limits",
                    "{urn:ietf:params:xml:ns:caldav}min-date-time",
                    "{urn:ietf:params:xml:ns:caldav}max-date-time",
                )
            ),
            pytest.param(
                error.AuthorizationError(
                    preconditions=[
                        "{http://sabredav.org/ns}exception",
                        "{DAV:}number-of-matches-within-limits",
                    ]
                ),
                True,
                id="sabre_dav",
            ),
            pytest.param(
                error.AuthorizationError(preconditions=["{http://sabredav.org/ns}exception"]),
                False,
                id="sabre_dav_forbidden",
            ),
            pytest.param(
                error.AuthorizationError(preconditions=["{DAV:}need-privileges"]),
                False,
                id="need_privileges",
            ),
            pytest.param(error.AuthorizationError(), False, id="forbidden"),
            pytest.param(error.RateLimitError(), False, id="rate_limit"),
            pytest.param(lxml.etree.XMLSyntaxError("", 0, 0, 0), True, id="broken_xml"),
        ],
    )
    def test_error_is_asked_for_again_only_if_the_range_may_be_the_reason(
        self, mode: str, exception: Exception, again: bool
    ) -> None:
        if again:
            freebusy, ranges = self._request(mode, exception, self.STANDARD_ANSWER)
            assert ranges == [self.WIDENED, self.EXACT]
            assert freebusy.data == FreeBusy(freebusy.parent, self.STANDARD_ANSWER).data
        else:
            with pytest.raises(type(exception)):
                self._request(mode, exception)

    def test_rest_of_the_answer_is_kept(self, mode: str) -> None:
        answer = self.STANDARD_ANSWER.replace(
            "BEGIN:VFREEBUSY",
            "METHOD:REPLY\nBEGIN:VEVENT\nUID:x\nDTSTAMP:20261001T000000Z\n"
            "DTSTART:20261011T100000Z\nEND:VEVENT\nBEGIN:VFREEBUSY",
        )
        freebusy, _ = self._request(mode, answer)
        calendar = icalendar.Calendar.from_ical(freebusy.data)
        assert calendar["METHOD"] == "REPLY"
        assert [part.name for part in calendar.subcomponents] == ["VEVENT", "VFREEBUSY"]
        assert calendar.subcomponents[0]["DTSTART"].to_ical() == b"20261011T100000Z"

    def test_query_is_made_at_depth_1(self, mode: str) -> None:
        freebusy, _ = self._request(mode, ("", 400), self.STANDARD_ANSWER)
        report = freebusy.parent.client.report
        assert [call.args[2] for call in report.call_args_list] == [1, 1]

    def test_answer_is_fixed_before_it_is_read(self, mode: str) -> None:
        answer = self.ANSWER.format(f"CREATED:00001231T000000Z\n{self.IN_RANGE}\n")
        freebusy, ranges = self._request(mode, answer)
        assert ranges == [self.WIDENED]
        assert "CREATED:19700101T000000Z" in freebusy.data

    @pytest.mark.parametrize(
        ("answer", "status", "raised"),
        [
            pytest.param(
                MULTISTATUS, 207, error.ResponseError, id="radicale_before_3_2_3_multistatus"
            ),
            pytest.param(
                ANSWER.format("FREEBUSY:20261012T110000Z\n"), 200, ValueError, id="no_period"
            ),
        ],
    )
    def test_answer_icalendar_cant_read_fails_on_read_as_before(
        self, mode: str, answer: str, status: int, raised: type[Exception]
    ) -> None:
        freebusy, _ = self._request(mode, (answer, status), (answer, status))
        with pytest.raises(raised):
            freebusy.icalendar_instance  # noqa: B018

    @pytest.mark.parametrize(
        ("start", "end", "time_range"),
        [
            pytest.param(
                END, START, {"start": "20261013T020000Z", "end": "20261012T100000Z"}, id="inverted"
            ),
            pytest.param(
                START, START, {"start": "20261012T100000Z", "end": "20261012T100000Z"}, id="empty"
            ),
            pytest.param(
                START.replace(microsecond=200000),
                START.replace(microsecond=800000),
                {"start": "20261012T100000Z", "end": "20261012T100000Z"},
                id="within_a_second",
            ),
        ],
    )
    def test_range_not_ending_after_its_start_is_sent_and_returned_as_given(
        self, mode: str, start: datetime, end: datetime, time_range: dict[str, str]
    ) -> None:
        freebusy, ranges = self._request(mode, self.STANDARD_ANSWER, start=start, end=end)
        assert ranges == [time_range]
        assert freebusy.data == FreeBusy(freebusy.parent, self.STANDARD_ANSWER).data

    def test_without_workarounds_range_is_sent_and_answer_returned_as_given(
        self, mode: str
    ) -> None:
        freebusy, ranges = self._request(
            mode, self.STANDARD_ANSWER, compatibility_workarounds=False
        )
        assert ranges == [self.EXACT]
        assert freebusy.data == FreeBusy(freebusy.parent, self.STANDARD_ANSWER).data


class TestFreeBusyScheduleResponse:
    """Unit tests for parsing RFC6638 schedule-response to a freebusy request.

    The XML fixture is taken directly from RFC 6638 Appendix B.5.
    Three attendees are requested; two succeed (with VFREEBUSY calendar-data),
    one fails with "3.7;Invalid calendar user".
    """

    # RFC 6638 §B.5 server response (slightly compacted for readability)
    RFC6638_B5_XML = b"""\
<?xml version="1.0" encoding="utf-8" ?>
<C:schedule-response xmlns:D="DAV:"
       xmlns:C="urn:ietf:params:xml:ns:caldav">
<C:response>
<C:recipient>
<D:href>mailto:wilfredo@example.com</D:href>
</C:recipient>
<C:request-status>2.0;Success</C:request-status>
<C:calendar-data>BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Example Corp.//CalDAV Server//EN
METHOD:REPLY
BEGIN:VFREEBUSY
UID:4FD3AD926350
DTSTAMP:20090602T200733Z
DTSTART:20090602T000000Z
DTEND:20090604T000000Z
ORGANIZER;CN="Cyrus Daboo":mailto:cyrus@example.com
ATTENDEE;CN="Wilfredo Sanchez Vega":mailto:wilfredo@example.com
FREEBUSY;FBTYPE=BUSY:20090602T110000Z/20090602T120000Z
FREEBUSY;FBTYPE=BUSY:20090603T170000Z/20090603T180000Z
END:VFREEBUSY
END:VCALENDAR
</C:calendar-data>
</C:response>
<C:response>
<C:recipient>
<D:href>mailto:bernard@example.net</D:href>
</C:recipient>
<C:request-status>2.0;Success</C:request-status>
<C:calendar-data>BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Example Corp.//CalDAV Server//EN
METHOD:REPLY
BEGIN:VFREEBUSY
UID:4FD3AD926350
DTSTAMP:20090602T200733Z
DTSTART:20090602T000000Z
DTEND:20090604T000000Z
ORGANIZER;CN="Cyrus Daboo":mailto:cyrus@example.com
ATTENDEE;CN="Bernard Desruisseaux":mailto:bernard@example.net
FREEBUSY;FBTYPE=BUSY:20090602T150000Z/20090602T160000Z
FREEBUSY;FBTYPE=BUSY:20090603T090000Z/20090603T100000Z
FREEBUSY;FBTYPE=BUSY:20090603T180000Z/20090603T190000Z
END:VFREEBUSY
END:VCALENDAR
</C:calendar-data>
</C:response>
<C:response>
<C:recipient>
<D:href>mailto:mike@example.org</D:href>
</C:recipient>
<C:request-status>3.7;Invalid calendar user</C:request-status>
</C:response>
</C:schedule-response>"""

    def _make_schedule_response(self):
        """Return a DAVResponse wrapping the RFC 6638 §B.5 XML."""
        from caldav.davclient import DAVResponse

        resp = mock.MagicMock()
        resp.status_code = 200
        resp.reason = "OK"
        resp.headers = {"Content-Type": "application/xml; charset=utf-8"}
        resp.content = self.RFC6638_B5_XML
        return DAVResponse(resp)

    def test_schedule_response_returns_three_recipients(self):
        """Parsing the B.5 response must yield one entry per recipient."""
        response = self._make_schedule_response()
        result = response._parse_scheduling_response_objects(parent=mock.MagicMock())
        assert len(result) == 3

    def test_schedule_response_successful_recipients_have_calendar_data(self):
        """Recipients with 2.0;Success must have calendar-data containing VFREEBUSY."""
        response = self._make_schedule_response()
        result = response._parse_scheduling_response_objects(parent=mock.MagicMock())
        wilfredo = result["mailto:wilfredo@example.com"]
        bernard = result["mailto:bernard@example.net"]
        assert "VFREEBUSY" in wilfredo.data
        assert "VFREEBUSY" in bernard.data
        # Wilfredo has 2 busy slots; Bernard has 3
        assert wilfredo.data.count("\nFREEBUSY") == 2
        assert bernard.data.count("\nFREEBUSY") == 3

    def test_schedule_response_failed_recipient_has_no_calendar_data(self):
        """Recipients with a non-2.x status must have no calendar data"""
        response = self._make_schedule_response()
        result = response._parse_scheduling_response_objects(parent=mock.MagicMock())
        assert result["errors"]["mailto:mike@example.org"] == "3.7;Invalid calendar user"
        assert not result.get("mailto:mike@example.org")


class TestRateLimitHelpers:
    """Unit tests for the shared rate-limit helper functions in caldav.lib.error."""

    def test_parse_retry_after_integer(self):
        assert error.parse_retry_after("30") == 30.0

    def test_parse_retry_after_zero(self):
        assert error.parse_retry_after("0") == 0.0

    def test_parse_retry_after_http_date(self):
        from email.utils import format_datetime

        future = datetime.now(timezone.utc) + timedelta(seconds=60)
        result = error.parse_retry_after(format_datetime(future))
        assert result is not None
        assert 55 <= result <= 65

    def test_parse_retry_after_unparseable(self):
        assert error.parse_retry_after("banana") is None

    def test_parse_retry_after_empty(self):
        assert error.parse_retry_after("") is None

    def test_compute_sleep_server_value_used(self):
        assert error.compute_sleep_seconds(30.0, None, None) == 30.0

    def test_compute_sleep_default_fallback(self):
        assert error.compute_sleep_seconds(None, 5, None) == 5.0

    def test_compute_sleep_server_overrides_default(self):
        # Server-provided value takes priority over default
        assert error.compute_sleep_seconds(10.0, 5, None) == 10.0

    def test_compute_sleep_max_cap_applied(self):
        assert error.compute_sleep_seconds(3600.0, None, 60) == 60.0

    def test_compute_sleep_max_zero_returns_none(self):
        assert error.compute_sleep_seconds(30.0, None, 0) is None

    def test_compute_sleep_no_info_returns_none(self):
        assert error.compute_sleep_seconds(None, None, None) is None

    def test_compute_sleep_zero_seconds_returns_none(self):
        assert error.compute_sleep_seconds(0.0, None, None) is None

    def test_raise_if_rate_limited_429_no_header(self):
        with pytest.raises(error.RateLimitError) as exc_info:
            error.raise_if_rate_limited(429, "http://x/", None)
        assert exc_info.value.retry_after is None
        assert exc_info.value.retry_after_seconds is None

    def test_raise_if_rate_limited_429_with_header(self):
        with pytest.raises(error.RateLimitError) as exc_info:
            error.raise_if_rate_limited(429, "http://x/", "30")
        assert exc_info.value.retry_after == "30"
        assert exc_info.value.retry_after_seconds == 30.0
        assert exc_info.value.status == 429

    def test_raise_if_rate_limited_503_with_header(self):
        with pytest.raises(error.RateLimitError):
            error.raise_if_rate_limited(503, "http://x/", "10")

    def test_raise_if_rate_limited_503_no_header_does_not_raise(self):
        # 503 without Retry-After should pass silently
        error.raise_if_rate_limited(503, "http://x/", None)

    def test_raise_if_rate_limited_200_does_not_raise(self):
        error.raise_if_rate_limited(200, "http://x/", None)


class TestRateLimiting:
    """
    Unit tests for 429/503 rate-limit handling (issue #627).
    No real server communication - uses mock.patch on the session.
    """

    def _make_response(self, status_code, headers=None):
        """Build a minimal mock HTTP response."""
        r = mock.MagicMock()
        r.status_code = status_code
        r.headers = headers or {}
        r.reason = "Too Many Requests" if status_code == 429 else "Service Unavailable"
        return r

    @mock.patch("caldav.davclient.requests.Session.request")
    def test_429_no_retry_after_raises(self, mocked):
        """429 without Retry-After header always raises RateLimitError with retry_after_seconds=None."""
        mocked.return_value = self._make_response(429)
        client = DAVClient(url="http://cal.example.com/")
        with pytest.raises(error.RateLimitError) as exc_info:
            client.request("/")
        assert exc_info.value.retry_after is None
        assert exc_info.value.retry_after_seconds is None

    @mock.patch("caldav.davclient.requests.Session.request")
    def test_429_with_integer_retry_after(self, mocked):
        """429 with integer Retry-After header parses the seconds correctly."""
        mocked.return_value = self._make_response(429, {"Retry-After": "30"})
        client = DAVClient(url="http://cal.example.com/")
        with pytest.raises(error.RateLimitError) as exc_info:
            client.request("/")
        assert exc_info.value.retry_after == "30"
        assert exc_info.value.retry_after_seconds == 30

    @mock.patch("caldav.davclient.requests.Session.request")
    def test_429_with_http_date_retry_after(self, mocked):
        """429 with HTTP-date Retry-After header computes seconds from now."""
        from email.utils import format_datetime

        future = datetime.now(timezone.utc) + timedelta(seconds=60)
        retry_after_str = format_datetime(future)
        mocked.return_value = self._make_response(429, {"Retry-After": retry_after_str})
        client = DAVClient(url="http://cal.example.com/")
        with pytest.raises(error.RateLimitError) as exc_info:
            client.request("/")
        assert exc_info.value.retry_after == retry_after_str
        # Should be close to 60s (allow a few seconds tolerance)
        assert exc_info.value.retry_after_seconds is not None
        assert 55 <= exc_info.value.retry_after_seconds <= 65

    @mock.patch("caldav.davclient.requests.Session.request")
    def test_429_with_unparseable_retry_after(self, mocked):
        """429 with a garbled Retry-After header still raises; retry_after_seconds is None."""
        mocked.return_value = self._make_response(429, {"Retry-After": "banana"})
        client = DAVClient(url="http://cal.example.com/")
        with pytest.raises(error.RateLimitError) as exc_info:
            client.request("/")
        assert exc_info.value.retry_after == "banana"
        assert exc_info.value.retry_after_seconds is None

    @mock.patch("caldav.davclient.requests.Session.request")
    def test_503_without_retry_after_does_not_raise_rate_limit(self, mocked):
        """503 without Retry-After falls through as a normal (non-rate-limit) response."""
        mocked.return_value = self._make_response(503)
        client = DAVClient(url="http://cal.example.com/")
        # Should NOT raise RateLimitError; returns a DAVResponse with status 503
        response = client.request("/")
        assert response.status == 503

    @mock.patch("caldav.davclient.requests.Session.request")
    def test_503_with_retry_after_raises(self, mocked):
        """503 with Retry-After header raises RateLimitError."""
        mocked.return_value = self._make_response(503, {"Retry-After": "10"})
        client = DAVClient(url="http://cal.example.com/")
        with pytest.raises(error.RateLimitError) as exc_info:
            client.request("/")
        assert exc_info.value.retry_after_seconds == 10

    @mock.patch("caldav.davclient.requests.Session.request")
    def test_rate_limit_handle_sleeps_and_retries(self, mocked):
        """With rate_limit_handle=True the client sleeps then retries, returning the second response."""
        ok_response = mock.MagicMock()
        ok_response.status_code = 200
        ok_response.headers = {}
        mocked.side_effect = [
            self._make_response(429, {"Retry-After": "5"}),
            ok_response,
        ]
        client = DAVClient(url="http://cal.example.com/", rate_limit_handle=True)
        with mock.patch("caldav.davclient.time.sleep") as mock_sleep:
            response = client.request("/")
        mock_sleep.assert_called_once_with(5)
        assert response.status == 200
        assert mocked.call_count == 2

    @mock.patch("caldav.davclient.requests.Session.request")
    def test_rate_limit_handle_default_sleep_used_when_no_retry_after(self, mocked):
        """With rate_limit_default_sleep set, that value is used when server omits Retry-After."""
        ok_response = mock.MagicMock()
        ok_response.status_code = 200
        ok_response.headers = {}
        mocked.side_effect = [
            self._make_response(429),
            ok_response,
        ]
        client = DAVClient(
            url="http://cal.example.com/", rate_limit_handle=True, rate_limit_default_sleep=3
        )
        with mock.patch("caldav.davclient.time.sleep") as mock_sleep:
            response = client.request("/")
        mock_sleep.assert_called_once_with(3)
        assert response.status == 200

    @mock.patch("caldav.davclient.requests.Session.request")
    def test_rate_limit_handle_no_sleep_info_raises(self, mocked):
        """rate_limit_handle=True but no Retry-After and no default sleep re-raises RateLimitError."""
        mocked.return_value = self._make_response(429)
        client = DAVClient(url="http://cal.example.com/", rate_limit_handle=True)
        with pytest.raises(error.RateLimitError):
            client.request("/")

    @mock.patch("caldav.davclient.requests.Session.request")
    def test_rate_limit_max_sleep_caps_sleep_time(self, mocked):
        """rate_limit_max_sleep caps the sleep even when server requests longer."""
        ok_response = mock.MagicMock()
        ok_response.status_code = 200
        ok_response.headers = {}
        mocked.side_effect = [
            self._make_response(429, {"Retry-After": "3600"}),
            ok_response,
        ]
        client = DAVClient(
            url="http://cal.example.com/", rate_limit_handle=True, rate_limit_max_sleep=60
        )
        with mock.patch("caldav.davclient.time.sleep") as mock_sleep:
            client.request("/")
        mock_sleep.assert_called_once_with(60)

    @mock.patch("caldav.davclient.requests.Session.request")
    def test_rate_limit_max_sleep_zero_raises(self, mocked):
        """rate_limit_max_sleep=0 means never sleep, always raise."""
        mocked.return_value = self._make_response(429, {"Retry-After": "30"})
        client = DAVClient(
            url="http://cal.example.com/", rate_limit_handle=True, rate_limit_max_sleep=0
        )
        with pytest.raises(error.RateLimitError):
            client.request("/")

    @mock.patch("caldav.davclient.requests.Session.request")
    def test_rate_limit_adaptive_sleep_increases_on_repeated_retries(self, mocked):
        """On repeated 429s the sleep grows: first sleep uses Retry-After, second adds half of already-slept."""
        ok_response = mock.MagicMock()
        ok_response.status_code = 200
        ok_response.headers = {}
        mocked.side_effect = [
            self._make_response(429, {"Retry-After": "4"}),
            self._make_response(429, {"Retry-After": "4"}),
            ok_response,
        ]
        client = DAVClient(url="http://cal.example.com/", rate_limit_handle=True)
        with mock.patch("caldav.davclient.time.sleep") as mock_sleep:
            response = client.request("/")
        assert mock_sleep.call_count == 2
        assert mock_sleep.call_args_list[0] == mock.call(4.0)
        assert mock_sleep.call_args_list[1] == mock.call(6.0)  # 4 + 4/2
        assert response.status == 200
        assert mocked.call_count == 3

    @mock.patch("caldav.davclient.requests.Session.request")
    def test_rate_limit_max_sleep_stops_adaptive_retries(self, mocked):
        """When accumulated sleep exceeds rate_limit_max_sleep, retrying stops."""
        mocked.return_value = self._make_response(429, {"Retry-After": "4"})
        client = DAVClient(
            url="http://cal.example.com/", rate_limit_handle=True, rate_limit_max_sleep=5
        )
        with mock.patch("caldav.davclient.time.sleep"):
            with pytest.raises(error.RateLimitError):
                client.request("/")


class TestUnpromptedBasicAuth:
    """Issue #713: a 401 without WWW-Authenticate leaves nothing to negotiate with,
    so build_auth_object() is never reached and the credentials are never sent
    (Yahoo Calendar does this). Over TLS, with no auth_type/auth pinned, the client
    should guess Basic once rather than give up silently.
    """

    def _make_response(self, status_code, headers=None, body=b""):
        r = mock.MagicMock()
        r.status_code = status_code
        r.headers = headers or {}
        r.reason = "Unauthorized" if status_code == 401 else "OK"
        r.content = body
        r.text = body.decode() if body else ""
        return r

    @mock.patch("caldav.davclient.requests.Session.request")
    def test_401_without_www_authenticate_retries_with_basic_over_tls(self, mocked):
        """No WWW-Authenticate, https, no auth_type configured: retry once with Basic."""
        ok = self._make_response(200)
        mocked.side_effect = [self._make_response(401), ok]
        client = DAVClient(url="https://cal.example.com/", username="user", password="pass")
        response = client.request("/")
        assert response.status == 200
        assert mocked.call_count == 2
        assert client.auth_type == "basic"
        second_call_kwargs = mocked.call_args_list[1].kwargs
        assert second_call_kwargs["auth"] is not None

    @mock.patch("caldav.davclient.requests.Session.request")
    def test_401_without_www_authenticate_over_plain_http_does_not_guess(self, mocked):
        """Same server behaviour, but plain http:// - never send credentials unprompted."""
        mocked.return_value = self._make_response(401)
        client = DAVClient(url="http://cal.example.com/", username="user", password="pass")
        with pytest.raises(error.AuthorizationError):
            client.request("/")
        assert mocked.call_count == 1
        assert client.auth is None

    @mock.patch("caldav.davclient.requests.Session.request")
    def test_401_without_www_authenticate_does_not_loop_forever(self, mocked):
        """If the Basic guess also gets a bare 401, raise rather than retry again."""
        mocked.return_value = self._make_response(401)
        client = DAVClient(url="https://cal.example.com/", username="user", password="pass")
        with pytest.raises(error.AuthorizationError):
            client.request("/")
        assert mocked.call_count == 2

    @mock.patch("caldav.davclient.requests.Session.request")
    def test_explicit_auth_type_is_not_overridden(self, mocked):
        """auth_type set explicitly already builds the auth object at init time,
        so this path must never touch it."""
        mocked.return_value = self._make_response(401)
        client = DAVClient(
            url="https://cal.example.com/",
            username="user",
            password="pass",
            auth_type="digest",
        )
        with pytest.raises(error.AuthorizationError):
            client.request("/")
        assert client.auth_type == "digest"

    @mock.patch("caldav.davclient.requests.Session.request")
    def test_explicit_auth_object_is_not_overridden(self, mocked):
        """An auth= object passed in directly (no auth_type) must also suppress the guess."""
        mocked.return_value = self._make_response(401)
        client = DAVClient(
            url="https://cal.example.com/",
            username="user",
            password="pass",
            auth=object(),
        )
        with pytest.raises(error.AuthorizationError):
            client.request("/")
        assert mocked.call_count == 1
        assert client.auth_type is None

    @mock.patch("caldav.davclient.requests.Session.request")
    def test_401_with_www_authenticate_still_negotiates_normally(self, mocked):
        """A 401 that DOES carry WWW-Authenticate must still take the normal
        negotiation branch, not the new unprompted-basic one."""
        ok = self._make_response(200)
        mocked.side_effect = [self._make_response(401, {"WWW-Authenticate": 'Basic realm="x"'}), ok]
        client = DAVClient(url="https://cal.example.com/", username="user", password="pass")
        response = client.request("/")
        assert response.status == 200
        assert mocked.call_count == 2
        # normal negotiation builds self.auth but (pre-existing behaviour) never sets
        # self.auth_type - unlike the unprompted-basic guess, which does.
        assert client.auth is not None
        assert client.auth_type is None

    @mock.patch("caldav.davclient.requests.Session.request")
    def test_failed_guess_does_not_stick_and_does_not_retry(self, mocked):
        """A wrong guess is unwound (self.auth/auth_type reset), so a later request from
        the same client can still negotiate a server-declared scheme - but the guess
        itself is not repeated a second time."""
        mocked.return_value = self._make_response(401)
        client = DAVClient(url="https://cal.example.com/", username="user", password="pass")
        with pytest.raises(error.AuthorizationError):
            client.request("/")
        assert mocked.call_count == 2
        assert client.auth is None
        assert client.auth_type is None
        assert client._unprompted_basic_tried is True

        # A later request on the same client, now facing a real challenge, still negotiates.
        mocked.reset_mock()
        ok = self._make_response(200)
        mocked.side_effect = [
            self._make_response(401, {"WWW-Authenticate": 'Digest realm="x"'}),
            ok,
        ]
        response = client.request("/")
        assert response.status == 200
        assert client.auth is not None
        assert client.auth_type is None  # negotiation doesn't set auth_type, only auth


VALID_SYNC_TOKEN_BODY = (
    b'<?xml version="1.0" encoding="utf-8"?>\n'
    b'<D:error xmlns:D="DAV:"><D:valid-sync-token/></D:error>'
)


class TestRedirectedRequests:
    """Zimbra answers a PUT under a name other than ``<uid>.ics`` with a
    302 to ``<uid>.ics`` and stores nothing.  niquests/requests follow a
    302 as a GET without the body, which answers 404 - and the data was
    lost without an error.  A redirected request other than GET/HEAD is
    repeated with its method and body, on the same host only.
    """

    ICAL = (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//x//y//EN\r\n"
        "BEGIN:VEVENT\r\nUID:redirect-uid\r\nDTSTAMP:20260119T120000Z\r\n"
        "DTSTART:20260119T120000Z\r\nSUMMARY:x\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
    )

    def _make_response(self, status_code, headers=None):
        r = mock.MagicMock()
        r.status_code = status_code
        r.headers = headers or {}
        r.reason = "x"
        r.content = b""
        r.text = ""
        return r

    def _server(self, location):
        """A server redirecting PUTs of other-name.ics to ``location``."""
        calls = []

        def request(method, url, **kwargs):
            calls.append((method, url, kwargs))
            if url.endswith("other-name.ics"):
                return self._make_response(302, {"Location": location})
            if method == "PUT":
                return self._make_response(201)
            return self._make_response(404)

        return request, calls

    @mock.patch("caldav.davclient.requests.Session.request")
    def test_put_repeated_at_location(self, mocked):
        mocked.side_effect, calls = self._server("https://cal.example.com/cal/redirect-uid.ics")
        client = DAVClient(url="https://cal.example.com/cal/")
        response = client.put("https://cal.example.com/cal/other-name.ics", self.ICAL)
        assert response.status == 201
        assert [(m, u) for m, u, _ in calls] == [
            ("PUT", "https://cal.example.com/cal/other-name.ics"),
            ("PUT", "https://cal.example.com/cal/redirect-uid.ics"),
        ]
        assert calls[0][2]["allow_redirects"] is False
        assert calls[1][2]["data"] == calls[0][2]["data"]

    @mock.patch("caldav.davclient.requests.Session.request")
    def test_relative_location(self, mocked):
        mocked.side_effect, calls = self._server("/cal/redirect-uid.ics")
        client = DAVClient(url="https://cal.example.com/cal/")
        assert client.put("https://cal.example.com/cal/other-name.ics", self.ICAL).status == 201
        assert calls[1][1] == "https://cal.example.com/cal/redirect-uid.ics"

    @mock.patch("caldav.davclient.requests.Session.request")
    def test_other_port_not_followed(self, mocked):
        """The Zimbra docker image redirects to its internal port 8443."""
        mocked.side_effect, calls = self._server(
            "https://cal.example.com:8443/cal/redirect-uid.ics"
        )
        client = DAVClient(url="https://cal.example.com/cal/")
        response = client.put("https://cal.example.com/cal/other-name.ics", self.ICAL)
        assert response.status == 302
        assert len(calls) == 1

    @mock.patch("caldav.davclient.requests.Session.request")
    def test_get_left_to_the_http_library(self, mocked):
        mocked.return_value = self._make_response(200)
        DAVClient(url="https://cal.example.com/cal/").request("/cal/x.ics")
        assert mocked.call_args.kwargs.get("allow_redirects", True) is True

    @mock.patch("caldav.davclient.requests.Session.request")
    def test_save_follows_the_object(self, mocked):
        mocked.side_effect, calls = self._server("https://cal.example.com/cal/redirect-uid.ics")
        client = DAVClient(url="https://cal.example.com/cal/")
        cal = Calendar(client, url="https://cal.example.com/cal/")
        event = Event(
            client, url="https://cal.example.com/cal/other-name.ics", data=self.ICAL, parent=cal
        )
        event.save()
        assert str(event.url) == "https://cal.example.com/cal/redirect-uid.ics"
        assert len(calls) == 2

    @mock.patch("caldav.davclient.requests.Session.request")
    def test_save_raises_on_unfollowed_redirect(self, mocked):
        mocked.side_effect, calls = self._server(
            "https://cal.example.com:8443/cal/redirect-uid.ics"
        )
        client = DAVClient(url="https://cal.example.com/cal/")
        cal = Calendar(client, url="https://cal.example.com/cal/")
        event = Event(
            client, url="https://cal.example.com/cal/other-name.ics", data=self.ICAL, parent=cal
        )
        with pytest.raises(error.PutError):
            event.save()
        assert len(calls) == 1

    def _routes(self, routes, default_put=201):
        """A server answering ``routes[url]`` = (status, Location or None)."""
        calls = []

        def request(method, url, **kwargs):
            calls.append((method, url, kwargs))
            if url in routes:
                status, location = routes[url]
                return self._make_response(status, {"Location": location} if location else {})
            if method == "PUT":
                return self._make_response(default_put)
            return self._make_response(404)

        return request, calls

    @mock.patch("caldav.davclient.requests.Session.request")
    def test_http_to_https_upgrade_followed(self, mocked):
        """A non-GET method lost the library's redirect following; the
        upgrade to https on the same host must still work."""
        mocked.side_effect, calls = self._routes(
            {"http://cal.example.com/cal/": (308, "https://cal.example.com/cal/")}
        )
        client = DAVClient(url="http://cal.example.com/cal/")
        client.request("http://cal.example.com/cal/", "PROPFIND", "<x/>")
        assert [(m, u) for m, u, _ in calls] == [
            ("PROPFIND", "http://cal.example.com/cal/"),
            ("PROPFIND", "https://cal.example.com/cal/"),
        ]

    @mock.patch("caldav.davclient.requests.Session.request")
    def test_https_to_http_not_followed(self, mocked):
        mocked.side_effect, calls = self._routes(
            {"https://cal.example.com/cal/": (308, "http://cal.example.com/cal/")}
        )
        client = DAVClient(url="https://cal.example.com/cal/")
        assert client.request("https://cal.example.com/cal/", "PROPFIND", "<x/>").status == 308
        assert len(calls) == 1

    @mock.patch("caldav.davclient.requests.Session.request")
    def test_other_host_not_followed(self, mocked):
        mocked.side_effect, calls = self._routes(
            {"https://cal.example.com/cal/x.ics": (307, "https://evil.example.com/cal/x.ics")}
        )
        client = DAVClient(url="https://cal.example.com/cal/")
        assert client.put("https://cal.example.com/cal/x.ics", self.ICAL).status == 307
        assert len(calls) == 1

    @mock.patch("caldav.davclient.requests.Session.request")
    def test_host_compared_case_insensitively(self, mocked):
        mocked.side_effect, calls = self._routes(
            {"https://cal.example.com/cal/x.ics": (307, "https://CAL.Example.com/cal/y.ics")}
        )
        client = DAVClient(url="https://cal.example.com/cal/")
        assert client.put("https://cal.example.com/cal/x.ics", self.ICAL).status == 201
        assert len(calls) == 2

    @mock.patch("caldav.davclient.requests.Session.request")
    def test_chain_ends_at_the_last_hop(self, mocked):
        base = "https://cal.example.com/cal/"
        mocked.side_effect, calls = self._routes(
            {base + "a.ics": (307, base + "b.ics"), base + "b.ics": (308, base + "c.ics")}
        )
        client = DAVClient(url=base)
        response = client.put(base + "a.ics", self.ICAL)
        assert response.status == 201
        assert str(response.redirected_to) == base + "c.ics"
        assert len(calls) == 3

    @mock.patch("caldav.davclient.requests.Session.request")
    def test_redirect_loop_is_bounded(self, mocked):
        base = "https://cal.example.com/cal/"
        mocked.side_effect, calls = self._routes({base + "a.ics": (302, base + "a.ics")})
        client = DAVClient(url=base)
        cal = Calendar(client, url=base)
        event = Event(client, url=base + "a.ics", data=self.ICAL, parent=cal)
        with pytest.raises(error.PutError):
            event.save()
        puts = [c for c in calls if c[0] == "PUT"]
        assert len(puts) == DAVClient.MAX_REDIRECTS + 1

    @mock.patch("caldav.davclient.requests.Session.request")
    def test_303_to_a_put_is_success_at_the_location(self, mocked):
        """RFC 9110 section 15.4.4: the PUT succeeded, and the Location
        names the resource - presumably the object, renamed."""
        base = "https://cal.example.com/cal/"
        mocked.side_effect, calls = self._routes(
            {base + "other-name.ics": (303, base + "server-named.ics")}
        )
        client = DAVClient(url=base)
        cal = Calendar(client, url=base)
        event = Event(client, url=base + "other-name.ics", data=self.ICAL, parent=cal)
        event.save()
        assert str(event.url) == base + "server-named.ics"
        assert [m for m, _, _ in calls].count("PUT") == 1

    @mock.patch("caldav.davclient.requests.Session.request")
    def test_mkcalendar_adopts_the_location(self, mocked):
        base = "https://cal.example.com/cal/"
        calls = []

        def request(method, url, **kwargs):
            calls.append((method, url))
            if method == "MKCALENDAR" and url == base + "new/":
                return self._make_response(307, {"Location": base + "moved/"})
            if method == "MKCALENDAR":
                return self._make_response(201)
            return self._make_response(404)

        mocked.side_effect = request
        client = DAVClient(url=base)
        client.url = client.url.with_alias_at(False)
        cal = Calendar(client, url=None, parent=Calendar(client, url=base))
        cal._create(id="new")
        assert str(cal.url) == base + "moved/"
        assert cal.url.alias_at is False

    @mock.patch("caldav.davclient.requests.Session.request")
    def test_followed_url_keeps_the_url_settings(self, mocked):
        """The URL an object moves to inherits ``alias_at`` and
        ``host_aliases``, as every URL derived from its old one does."""
        base = "https://cal.example.com/cal/"
        for status in (302, 303):
            mocked.side_effect, calls = self._routes(
                {base + "other-name.ics": (status, base + "redirect-uid.ics")}
            )
            client = DAVClient(url=base)
            client.url = client.url.with_alias_at(False).with_host_alias("p01.example.com")
            cal = Calendar(client, url=base)
            event = Event(client, url=base + "other-name.ics", data=self.ICAL, parent=cal)
            event.save()
            assert str(event.url) == base + "redirect-uid.ics"
            assert event.url.alias_at is False
            assert event.url.host_aliases == frozenset({"p01.example.com"})


class TestAuthorizationErrorPreconditions:
    """Issue https://github.com/python-caldav/caldav/issues/738: a 403 may carry
    its reason as a precondition in a DAV:error body (RFC 4918 section 16).
    RFC 6578 section 3.2 answers an expired sync token that way, so the body
    must survive onto the AuthorizationError for a caller to tell "resync"
    from "forbidden".
    """

    def _make_response(self, status_code, body=b"", content_type="application/xml"):
        r = mock.MagicMock()
        r.status_code = status_code
        r.headers = {"Content-Type": content_type} if body else {}
        r.reason = "Forbidden"
        r.content = body
        r.text = body.decode() if body else ""
        return r

    @mock.patch("caldav.davclient.requests.Session.request")
    def test_403_precondition_is_kept(self, mocked):
        mocked.return_value = self._make_response(403, VALID_SYNC_TOKEN_BODY)
        client = DAVClient(url="https://cal.example.com/", username="user", password="pass")
        with pytest.raises(error.AuthorizationError) as exc_info:
            client.request("/")
        assert exc_info.value.preconditions == [dav.ValidSyncToken.tag]
        assert exc_info.value.body == VALID_SYNC_TOKEN_BODY
        assert exc_info.value.reason == "Forbidden"

    @pytest.mark.parametrize(
        "body,content_type",
        [
            (b"", "application/xml"),
            (b"<html><body>Forbidden</body></html>", "text/html"),
            (b"not xml at all <", "text/plain"),
            (b"<html>forbidden", "application/xml"),
            (b"<?xml version='1.0'?><foo><bar/></foo>", "application/xml"),
        ],
    )
    @mock.patch("caldav.davclient.requests.Session.request")
    def test_403_without_precondition(self, mocked, body, content_type):
        mocked.return_value = self._make_response(403, body, content_type)
        client = DAVClient(url="https://cal.example.com/", username="user", password="pass")
        with pytest.raises(error.AuthorizationError) as exc_info:
            client.request("/")
        assert exc_info.value.preconditions == []

    def test_parse_preconditions_is_robust(self):
        assert error.parse_preconditions(None) == []
        assert error.parse_preconditions(b"") == []
        assert error.parse_preconditions(mock.MagicMock()) == []
        assert error.parse_preconditions(b"<<<") == []
        assert error.parse_preconditions(VALID_SYNC_TOKEN_BODY.decode()) == [dav.ValidSyncToken.tag]
        assert error.parse_preconditions(
            b'<D:error xmlns:D="DAV:" xmlns:C="urn:ietf:params:xml:ns:caldav">'
            b"<C:no-uid-conflict><D:href>/x.ics</D:href></C:no-uid-conflict>"
            b"</D:error>"
        ) == ["{urn:ietf:params:xml:ns:caldav}no-uid-conflict"]

    def test_authorization_error_defaults(self):
        e = error.AuthorizationError(url="/", reason="Forbidden")
        assert e.preconditions == []
        assert e.body is None
        assert e.status is None

    @pytest.mark.parametrize("status", [401, 403])
    @mock.patch("caldav.davclient.requests.Session.request")
    def test_status_is_kept(self, mocked, status):
        """Issue https://github.com/python-caldav/caldav/issues/805: 401 (bad
        or missing credentials) and 403 (not allowed) are both an
        AuthorizationError, told apart by ``status``."""
        mocked.return_value = self._make_response(status)
        client = DAVClient(url="https://cal.example.com/", auth=mock.MagicMock())
        with pytest.raises(error.AuthorizationError) as exc_info:
            client.request("/")
        assert exc_info.value.status == status

    def test_status_from_httpx_response(self):
        """An httpx response names the reason ``reason_phrase``; the status
        is ``status_code`` in all the HTTP libraries."""
        client = DAVClient(url="https://cal.example.com/")
        r = mock.Mock(spec=["status_code", "reason_phrase", "content"])
        r.status_code, r.reason_phrase, r.content = 401, "Unauthorized", b""
        with pytest.raises(error.AuthorizationError) as exc_info:
            client._raise_authorization_error("https://cal.example.com/", r)
        assert exc_info.value.status == 401
        assert exc_info.value.reason == "Unauthorized"

    def test_error_from_response_keeps_status(self):
        r = mock.Mock(status=404, reason="Not Found", raw="", _raw=b"")
        assert error.error_from_response(error.NotFoundError, r).status == 404

    def _calendar(self, report_error, sync_token_support=None):
        client = DAVClient(url="https://cal.example.com/")
        if sync_token_support:
            client.features.set_feature("sync-token", sync_token_support)
        calendar = Calendar(client=client, url="https://cal.example.com/cal/")
        report = mock.patch.object(
            Calendar, "_request_report_build_resultlist", side_effect=report_error
        )
        search = mock.patch.object(Calendar, "search", return_value=[])
        return calendar, report, search

    def test_sync_token_expired_falls_back(self):
        e = error.AuthorizationError(
            url="/cal/", reason="Forbidden", preconditions=[dav.ValidSyncToken.tag]
        )
        calendar, report, search = self._calendar(e)
        with report, search as mocked_search:
            result = calendar.get_objects_by_sync_token("http://example.com/sync/1")
        mocked_search.assert_called_once()
        assert result.sync_token.startswith("fake-")

    def test_bare_403_propagates_when_sync_token_is_known_to_work(self):
        e = error.AuthorizationError(url="/cal/", reason="Forbidden")
        calendar, report, search = self._calendar(e, sync_token_support="full")
        with report, search as mocked_search:
            with pytest.raises(error.AuthorizationError):
                calendar.get_objects_by_sync_token("http://example.com/sync/1")
        mocked_search.assert_not_called()

    @pytest.mark.parametrize("support", [None, "fragile"])
    def test_bare_403_falls_back_unless_sync_token_is_known_to_work(self, support):
        """A 403 without a body from a server whose sync-token support is
        not configured as full (unconfigured, or fragile like Zimbra) is
        taken as "can't sync", not as a permission problem."""
        e = error.AuthorizationError(url="/cal/", reason="Forbidden")
        calendar, report, search = self._calendar(e, sync_token_support=support)
        with report, search as mocked_search:
            result = calendar.get_objects_by_sync_token("http://example.com/sync/1")
        mocked_search.assert_called_once()
        assert result.sync_token.startswith("fake-")

    @pytest.mark.parametrize("support", [None, "full"])
    def test_403_unsupported_report_falls_back(self, support):
        """Zimbra answers the sync REPORT with 403 and DAV:supported-report:
        the report is not supported, which is no permission problem."""
        e = error.AuthorizationError(
            url="/cal/", reason="Forbidden", preconditions=[dav.SupportedReport.tag]
        )
        calendar, report, search = self._calendar(e, sync_token_support=support)
        with report, search as mocked_search:
            result = calendar.get_objects_by_sync_token("http://example.com/sync/1")
        mocked_search.assert_called_once()
        assert result.sync_token.startswith("fake-")

    @pytest.mark.parametrize("support", [None, "full"])
    def test_403_with_other_precondition_propagates(self, support):
        e = error.AuthorizationError(
            url="/cal/", reason="Forbidden", preconditions=["{DAV:}need-privileges"]
        )
        calendar, report, search = self._calendar(e, sync_token_support=support)
        with report, search as mocked_search:
            with pytest.raises(error.AuthorizationError):
                calendar.get_objects_by_sync_token("http://example.com/sync/1")
        mocked_search.assert_not_called()

    def test_collection_sync_propagates_genuine_403(self):
        """SynchronizableCalendarObjectCollection.sync() must not hide what
        get_objects_by_sync_token() raises."""
        from caldav.collection import SynchronizableCalendarObjectCollection

        e = error.AuthorizationError(url="/cal/", reason="Forbidden")
        calendar, report, search = self._calendar(e, sync_token_support="full")
        collection = SynchronizableCalendarObjectCollection(
            calendar, [], "http://example.com/sync/1"
        )
        with report, search:
            with pytest.raises(error.AuthorizationError):
                collection.sync()

    @pytest.mark.parametrize("support,raises", [("full", True), (None, False)])
    def test_collection_sync_load_403(self, support, raises):
        """A 401/403 while loading a changed object inside sync() is raised
        when it is a permission problem, else sync() falls back."""
        from caldav.collection import SynchronizableCalendarObjectCollection

        e = error.AuthorizationError(url="/cal/x.ics", reason="Forbidden")
        calendar, _, search = self._calendar(e, sync_token_support=support)
        obj = Event(calendar.client, url="https://cal.example.com/cal/x.ics", parent=calendar)
        page = SynchronizableCalendarObjectCollection(calendar, [obj], "tok-2")
        collection = SynchronizableCalendarObjectCollection(calendar, [], "tok-1")
        with (
            search as mocked_search,
            mock.patch.object(Calendar, "get_objects_by_sync_token", return_value=page),
            mock.patch.object(Event, "load", side_effect=e),
        ):
            if raises:
                with pytest.raises(error.AuthorizationError):
                    collection.sync()
                mocked_search.assert_not_called()
            else:
                collection.sync()
                mocked_search.assert_called_once()

    def test_sync_report_error_still_falls_back(self):
        calendar, report, search = self._calendar(error.ReportError("nope"))
        with report, search as mocked_search:
            calendar.get_objects_by_sync_token("http://example.com/sync/1")
        mocked_search.assert_called_once()


def _dav_response(status, body=b"", content_type="application/xml"):
    """A DAVResponse for a REPORT answered with `status` and `body`."""
    r = mock.MagicMock()
    r.status_code = status
    r.reason = "whatever"
    r.headers = {"Content-Type": content_type} if body else {}
    r.content = body
    r.text = body.decode() if body else ""
    return DAVResponse(r)


SYNC_REPLY_WITH_REMOVAL = b"""<?xml version="1.0" encoding="utf-8"?>
<D:multistatus xmlns:D="DAV:">
  <D:response>
    <D:href>/cal/changed.ics</D:href>
    <D:propstat>
      <D:prop><D:getetag>"2"</D:getetag></D:prop>
      <D:status>HTTP/1.1 200 OK</D:status>
    </D:propstat>
  </D:response>
  <D:response>
    <D:href>/cal/removed.ics</D:href>
    <D:status>HTTP/1.1 404 Not Found</D:status>
  </D:response>
  <D:response>
    <D:href>/cal/recreated.ics</D:href>
    <D:status>HTTP/1.1 404 Not Found</D:status>
  </D:response>
  <D:response>
    <D:href>/cal/recreated.ics</D:href>
    <D:propstat>
      <D:prop><D:getetag>"3"</D:getetag></D:prop>
      <D:status>HTTP/1.1 200 OK</D:status>
    </D:propstat>
  </D:response>
  <D:sync-token>http://example.com/sync/2</D:sync-token>
</D:multistatus>"""


class TestSyncReportsRemovals:
    """RFC 6578 section 3.2 reports a removed member as a response with a
    404 status and no propstat.  The library returns an object for it like
    for any other member; ``deleted_urls`` says which ones were removed, so
    a caller doesn't have to guess from a missing ETag.  Cyrus lists a
    member removed and then changed; the change wins.
    """

    def _calendar(self):
        client = DAVClient(url="https://cal.example.com/")
        client.report = mock.MagicMock(return_value=_dav_response(207, SYNC_REPLY_WITH_REMOVAL))
        return Calendar(client=client, url="https://cal.example.com:443/cal/")

    def test_deleted_urls(self):
        result = self._calendar().get_objects_by_sync_token("http://example.com/sync/1")
        assert {str(u) for u in result.deleted_urls} == {
            "https://cal.example.com:443/cal/removed.ics"
        }
        assert len(result) == 3

    def test_sync_ignores_removal_of_unknown_member(self):
        calendar = self._calendar()
        collection = SynchronizableCalendarObjectCollection(
            calendar=calendar, objects=[], sync_token="http://example.com/sync/1"
        )
        with mock.patch.object(CalendarObjectResource, "load") as mocked_load:
            (updated, deleted) = collection.sync()
        ## removed.ics was never in the collection, so there is nothing to
        ## drop (Nextcloud reports purging a trashed object like this)
        assert deleted == []
        assert sorted(str(o.url) for o in updated) == [
            "https://cal.example.com:443/cal/changed.ics",
            "https://cal.example.com:443/cal/recreated.ics",
        ]
        assert mocked_load.call_count == 2

    def test_sync_ignores_unknown_member_gone_on_load(self):
        ## listed as changed, but gone by the time it is fetched
        calendar = self._calendar()
        collection = SynchronizableCalendarObjectCollection(
            calendar=calendar, objects=[], sync_token="http://example.com/sync/1"
        )
        with mock.patch.object(
            CalendarObjectResource, "load", side_effect=error.NotFoundError("404")
        ):
            (updated, deleted) = collection.sync()
        assert updated == []
        assert deleted == []

    def _cached_collection(self, calendar):
        """A collection that holds removed.ics from an earlier sync."""
        cached = CalendarObjectResource(
            calendar.client,
            url="https://cal.example.com:443/cal/removed.ics",
            parent=calendar,
            props={dav.GetEtag.tag: '"1"'},
        )
        return SynchronizableCalendarObjectCollection(
            calendar=calendar,
            objects=[cached],
            sync_token="http://example.com/sync/1",
            deleted_urls=["https://cal.example.com:443/cal/stale.ics"],
        )

    def test_sync_drops_a_removed_member_from_the_cache(self):
        collection = self._cached_collection(self._calendar())
        with mock.patch.object(CalendarObjectResource, "load"):
            (updated, deleted) = collection.sync()
        assert [str(o.url) for o in deleted] == ["https://cal.example.com:443/cal/removed.ics"]
        assert "https://cal.example.com:443/cal/removed.ics" not in {
            str(o.url) for o in collection.objects
        }
        ## the removals were handed back and dropped, so none are left to report
        assert collection.deleted_urls == set()

    def test_load_objects_skips_a_removed_member(self):
        with mock.patch.object(CalendarObjectResource, "load") as mocked_load:
            self._calendar().get_objects_by_sync_token(
                "http://example.com/sync/1", load_objects=True
            )
        assert mocked_load.call_count == 2

    def test_fallback_reports_no_removals(self):
        calendar = self._calendar()
        calendar.client.report.side_effect = error.ReportError("500")
        with mock.patch.object(Calendar, "search", return_value=[]):
            result = calendar.get_objects_by_sync_token("http://example.com/sync/1")
        assert result.sync_token.startswith("fake-")
        assert result.deleted_urls == set()


class TestAsyncProbeResponseNotReturnedAsReal:
    """async _async_request: when the probe GET for issue-#158 workaround does
    not receive a 401+WWW-Authenticate response, the original exception must be re-raised.

    Before the fix, a probe response with status != 401 (e.g. 200 HTML login page) fell
    through to response = DAVResponse(r, self), returning the probe GET response as if
    it were the real request's response — status 200 for a PUT that never happened.
    """

    @pytest.mark.asyncio
    async def test_probe_200_reraises_original_exception(self):
        """If the probe GET returns 200 (not a 401 challenge), the original error must propagate."""
        from unittest.mock import AsyncMock, patch

        from caldav.async_davclient import AsyncDAVClient

        client = AsyncDAVClient(url="http://cal.example.com/", password="secret")

        probe_resp = mock.MagicMock()
        probe_resp.status_code = 200
        probe_resp.reason = "OK"
        probe_resp.headers = {"Content-Type": "text/html"}
        probe_resp.reason_phrase = "OK"

        original_error = ConnectionError("server aborted connection")

        async def mock_request(*args, **kwargs):
            if kwargs.get("method") == "GET" and not kwargs.get("auth"):
                return probe_resp
            raise original_error

        with patch.object(client.session, "request", side_effect=mock_request):
            with pytest.raises((ConnectionError, Exception)):
                await client._async_request("/some/resource", "PUT", "data", {})


class TestRateLimitNoPlusNone:
    """Rate-limit retry must not raise TypeError when second 429 has no usable Retry-After.

    sleep_seconds += rate_limit_time_slept / 2 executed before the is-None check,
    so None += 2.5 raised TypeError instead of the documented RateLimitError.
    """

    def _make_response(self, status_code, headers=None):
        r = mock.MagicMock()
        r.status_code = status_code
        r.headers = headers or {}
        r.reason = "Too Many Requests"
        return r

    @mock.patch("caldav.davclient.requests.Session.request")
    def test_second_429_without_retry_after_raises_rate_limit_error(self, mocked):
        """Second 429 with Retry-After: 0 (compute_sleep_seconds → None) must raise
        RateLimitError, not TypeError."""
        ok = mock.MagicMock()
        ok.status_code = 200
        ok.headers = {}
        mocked.side_effect = [
            self._make_response(429, {"Retry-After": "5"}),
            self._make_response(429, {"Retry-After": "0"}),  # compute_sleep_seconds → None
        ]
        client = DAVClient(
            url="http://cal.example.com/",
            rate_limit_handle=True,
            rate_limit_default_sleep=None,
        )
        with mock.patch("caldav.davclient.time.sleep"):
            with pytest.raises(error.RateLimitError):
                client.request("/")


class TestDateToUtcConversion:
    """
    RFC 4791 §9.9: time-range start/end MUST be UTC datetime values.
    Plain date objects must be coerced to midnight UTC before use in
    REPORT XML and before being stored on the searcher (for client-side
    filtering).
    """

    def test_to_utc_date_string_with_date_gives_midnight_utc(self):
        """_to_utc_date_string(date) must produce a valid UTC datetime string."""
        from datetime import date

        from caldav.elements.cdav import _to_utc_date_string

        result = _to_utc_date_string(date(2026, 5, 1))
        assert result == "20260501T000000Z"

    def test_to_utc_date_string_with_datetime_unchanged(self):
        """_to_utc_date_string(datetime) must still work correctly."""
        from datetime import datetime, timezone

        from caldav.elements.cdav import _to_utc_date_string

        result = _to_utc_date_string(datetime(2026, 5, 1, 12, 0, 0, tzinfo=timezone.utc))
        assert result == "20260501T120000Z"

    def test_time_range_xml_with_date_produces_utc_attrs(self):
        """TimeRange built with plain date objects must emit UTC datetime attributes."""
        from datetime import date

        from caldav.elements.cdav import TimeRange

        tr = TimeRange(start=date(2026, 5, 1), end=date(2026, 6, 1))
        assert tr.attributes["start"] == "20260501T000000Z"
        assert tr.attributes["end"] == "20260601T000000Z"

    def test_search_with_date_emits_utc_datetime_in_report_xml(self):
        """calendar.search(start=date(...)) must send UTC datetime strings in
        the REPORT body, not bare date strings."""
        from datetime import date

        class CapturingClient(MockedDAVClient):
            def __init__(self):
                super().__init__("<multistatus xmlns='DAV:'/>")
                self.report_bodies = []
                self.report_depths = []

            def request(self, url=None, method="GET", body=None, headers=None, *args, **kwargs):
                if method == "REPORT" and body:
                    self.report_bodies.append(body)
                    self.report_depths.append((headers or {}).get("Depth"))
                return super().request(url, method, body, headers, *args, **kwargs)

        client = CapturingClient()
        calendar = Calendar(client, url="/cal/")
        ## post_filter=False, else the range is widened by a day on each side
        calendar.search(event=True, start=date(2026, 5, 1), end=date(2026, 6, 1), post_filter=False)

        assert client.report_bodies, "expected at least one REPORT request"
        body = client.report_bodies[0]
        if isinstance(body, bytes):
            body = body.decode()
        assert "20260501T000000Z" in body, f"UTC start not found in REPORT body:\n{body}"
        assert "20260601T000000Z" in body, f"UTC end not found in REPORT body:\n{body}"
        # Must NOT contain bare date strings without time component
        assert "20260501Z" not in body
        assert "20260601Z" not in body
        ## calendar-query is a Depth: 1 REPORT (RFC 4791 section 7.8),
        ## unlike sync-collection, which shares the helper
        assert client.report_depths[0] == "1"

    def test_searcher_coerces_date_to_datetime(self):
        """calendar.searcher(start=date(...)) must store datetime on the searcher,
        not bare date objects — otherwise icalendar_searcher warns during
        client-side filtering (check_component is called per result object)."""
        from datetime import date, datetime, timezone

        client = MockedDAVClient("<multistatus xmlns='DAV:'/>")
        calendar = Calendar(client, url="/cal/")
        searcher = calendar.searcher(
            event=True,
            start=date(2026, 5, 1),
            end=date(2026, 6, 1),
        )
        assert isinstance(searcher.start, datetime), (
            f"searcher.start should be datetime, got {type(searcher.start)}"
        )
        assert isinstance(searcher.end, datetime), (
            f"searcher.end should be datetime, got {type(searcher.end)}"
        )
        assert searcher.start == datetime(2026, 5, 1, 0, 0, 0, tzinfo=timezone.utc)
        assert searcher.end == datetime(2026, 6, 1, 0, 0, 0, tzinfo=timezone.utc)


class TestExpandConfigSection:
    """Unit tests for caldav.config.expand_config_section."""

    def test_normal_section_returns_single_item(self):
        from caldav.config import expand_config_section

        config = {"default": {"caldav_url": "https://example.com/"}}
        assert expand_config_section(config, "default") == ["default"]

    def test_meta_section_with_contains(self):
        from caldav.config import expand_config_section

        config = {
            "work": {"caldav_url": "https://work.example.com/"},
            "personal": {"caldav_url": "https://personal.example.com/"},
            "all": {"contains": ["work", "personal"]},
        }
        assert expand_config_section(config, "all") == ["work", "personal"]

    def test_star_returns_all_non_disabled_sections(self):
        from caldav.config import expand_config_section

        config = {
            "work": {"caldav_url": "https://work.example.com/"},
            "personal": {"caldav_url": "https://personal.example.com/"},
            "hidden": {"caldav_url": "https://hidden.example.com/", "disable": True},
        }
        result = expand_config_section(config, "*")
        assert set(result) == {"work", "personal"}

    def test_glob_pattern(self):
        from caldav.config import expand_config_section

        config = {
            "work_a": {"caldav_url": "https://a.example.com/"},
            "work_b": {"caldav_url": "https://b.example.com/"},
            "personal": {"caldav_url": "https://c.example.com/"},
        }
        result = expand_config_section(config, "work_*")
        assert set(result) == {"work_a", "work_b"}

    def test_recursive_meta_section(self):
        from caldav.config import expand_config_section

        config = {
            "a": {"caldav_url": "https://a.example.com/"},
            "b": {"caldav_url": "https://b.example.com/"},
            "ab": {"contains": ["a", "b"]},
            "c": {"caldav_url": "https://c.example.com/"},
            "all": {"contains": ["ab", "c"]},
        }
        assert set(expand_config_section(config, "all")) == {"a", "b", "c"}

    def test_missing_section_is_an_error(self):
        """A section named directly that is not there is a ValueError, not a KeyError."""
        from caldav.config import expand_config_section

        config = {"work": {"caldav_url": "https://work.example.com/"}}
        with pytest.raises(ValueError, match="home"):
            expand_config_section(config, "home")

    def test_missing_default_is_no_configuration(self):
        """plann asks for "default" when none was named; a file without one is not an error."""
        from caldav.config import expand_config_section

        assert expand_config_section({"work": {"caldav_url": "https://w.example.com/"}}) == []
        assert expand_config_section({"default": {"caldav_url": "x", "disable": True}}) == []

    def test_disable_respected_for_named_sections(self):
        """disable:true must suppress named sections, not just glob '*' results.

        The old code used the literal string 'section' instead of the variable,
        so disable was only effective under the '*' glob path.
        """
        from caldav.config import expand_config_section

        config = {
            "work": {"caldav_url": "https://work.example.com/", "disable": True},
            "home": {"caldav_url": "https://home.example.com/"},
            "all": {"contains": ["work", "home"]},
        }
        assert expand_config_section(config, "all") == ["home"]
        with pytest.raises(ValueError, match="work"):
            expand_config_section(config, "work")


class TestConfigSectionInheritance:
    """Unit tests for caldav.config.config_section (inherits key)."""

    def test_inherits_copies_parent_values(self):
        from caldav.config import config_section

        config = {
            "base": {"caldav_url": "https://example.com/", "caldav_username": "alice"},
            "child": {"inherits": "base", "caldav_username": "bob"},
        }
        result = config_section(config, "child")
        assert result["caldav_url"] == "https://example.com/"
        # child's own value overrides parent's
        assert result["caldav_username"] == "bob"

    def test_inherits_does_not_affect_parent(self):
        from caldav.config import config_section

        config = {
            "base": {"caldav_url": "https://example.com/", "caldav_username": "alice"},
            "child": {"inherits": "base", "calendar_name": "Inbox"},
        }
        parent = config_section(config, "base")
        assert "calendar_name" not in parent

    def test_inherits_recursive(self):
        from caldav.config import config_section

        config = {
            "grandparent": {"caldav_url": "https://example.com/"},
            "parent": {"inherits": "grandparent", "caldav_username": "alice"},
            "child": {"inherits": "parent", "caldav_password": "secret"},
        }
        result = config_section(config, "child")
        assert result["caldav_url"] == "https://example.com/"
        assert result["caldav_username"] == "alice"
        assert result["caldav_password"] == "secret"

    def test_result_is_a_leaf(self):
        """plann hands the result to extract_conn_params_from_section, which
        refused it as long as the inherits key was left in"""
        from caldav.config import config_section, extract_conn_params_from_section

        config = {
            "base": {"caldav_url": "https://dav.example.com/", "contains": ["x"]},
            "default": {"inherits": "base", "caldav_user": "bob"},
            "x": {},
        }
        result = config_section(config, "default")
        assert "inherits" not in result and "contains" not in result
        assert extract_conn_params_from_section(result) == {
            "url": "https://dav.example.com/",
            "username": "bob",
        }

    def test_test_server_with_inherits(self, tmp_path):
        import json

        from caldav.testing.selection import get_all_test_servers

        config_file = tmp_path / "calendar.conf"
        config_file.write_text(
            json.dumps(
                {
                    "base": {"caldav_url": "https://dav.example.com/"},
                    "srv": {"inherits": "base", "test_allowed": True},
                }
            )
        )
        assert get_all_test_servers(str(config_file))["srv"]["url"] == "https://dav.example.com/"

    def test_broken_section_does_not_hide_test_servers(self, tmp_path):
        import json

        from caldav.testing.selection import get_all_test_servers

        config_file = tmp_path / "calendar.conf"
        config_file.write_text(
            json.dumps(
                {
                    "srv": {"caldav_url": "https://dav.example.com/", "test_allowed": True},
                    "broken": {"inherits": "nosuch"},
                    "a": {"inherits": "b"},
                    "b": {"inherits": "a"},
                }
            )
        )
        assert list(get_all_test_servers(str(config_file))) == ["srv"]

    def test_test_server_with_features_only(self, tmp_path):
        """Without a URL, the client finds one from the profile's auto-connect hints."""
        import json

        from caldav.testing.selection import get_all_test_servers

        config_file = tmp_path / "calendar.conf"
        config_file.write_text(json.dumps({"srv": {"features": "xandikos", "test_allowed": True}}))
        assert "srv" in get_all_test_servers(str(config_file))

    def test_disabled_and_meta_sections_are_no_test_servers(self, tmp_path):
        """A disabled section is not tested against, and a meta-section
        with test_allowed used to make get_all_test_servers fail."""
        import json

        from caldav.testing.selection import get_all_test_servers

        config_file = tmp_path / "calendar.conf"
        config_file.write_text(
            json.dumps(
                {
                    "srv": {"caldav_url": "https://dav.example.com/", "test_allowed": True},
                    "off": {
                        "caldav_url": "https://off.example.com/",
                        "test_allowed": True,
                        "disable": True,
                    },
                    "all": {"contains": ["srv", "off"], "test_allowed": True},
                }
            )
        )
        assert list(get_all_test_servers(str(config_file))) == ["srv"]

    def test_test_tooling_in_config_is_deprecated(self, tmp_path):
        """get_test_setting and get_all_test_servers moved to caldav.testing.selection."""
        import json

        from caldav import config

        config_file = tmp_path / "calendar.conf"
        config_file.write_text(
            json.dumps({"srv": {"caldav_url": "https://dav.example.com/", "test_allowed": True}})
        )
        with pytest.warns(DeprecationWarning, match="caldav.testing.selection"):
            assert "srv" in config.get_all_test_servers(str(config_file))
        with pytest.warns(DeprecationWarning, match="caldav.testing.selection"):
            assert config.get_test_setting({"test_allowed": True}, "test_allowed")
        with pytest.raises(AttributeError):
            config.no_such_name  # noqa: B018

    def test_own_contains_and_disable_are_kept(self):
        """only the parents' contains and disable are dropped"""
        from caldav.config import config_section

        config = {"meta": {"contains": ["a"], "disable": True}, "a": {}}
        assert config_section(config, "meta") == {"contains": ["a"], "disable": True}

    def test_parent_disable_is_not_inherited(self):
        from caldav.config import config_section

        config = {
            "base": {"caldav_url": "https://dav.example.com/", "disable": True},
            "child": {"inherits": "base"},
        }
        assert config_section(config, "child") == {"caldav_url": "https://dav.example.com/"}

    def test_kind_mismatch_is_refused(self):
        import calendaring_config
        import pytest

        from caldav.config import config_section

        config = {
            "jmap": {"kind": "jmap", "url": "https://jmap.example.com/"},
            "child": {"inherits": "jmap", "caldav_url": "https://dav.example.com/"},
        }
        with pytest.raises(calendaring_config.ConfigError):
            config_section(config, "child")

    def test_missing_section_is_empty(self):
        from caldav.config import config_section

        assert config_section({"a": {}}, "nosuch") == {}


class TestExpandEnvVars:
    """Unit tests for caldav.config.expand_env_vars."""

    def test_simple_var(self, monkeypatch):
        from caldav.config import expand_env_vars

        monkeypatch.setenv("TEST_CALDAV_URL", "https://env.example.com/")
        assert expand_env_vars("${TEST_CALDAV_URL}") == "https://env.example.com/"

    def test_default_when_missing(self):
        import os

        from caldav.config import expand_env_vars

        os.environ.pop("MISSING_CALDAV_VAR", None)
        assert expand_env_vars("${MISSING_CALDAV_VAR:-fallback}") == "fallback"

    def test_empty_default_when_missing(self):
        import os

        from caldav.config import expand_env_vars

        os.environ.pop("MISSING_CALDAV_VAR", None)
        assert expand_env_vars("${MISSING_CALDAV_VAR}") == ""

    def test_recursive_in_dict(self, monkeypatch):
        from caldav.config import expand_env_vars

        monkeypatch.setenv("TEST_USER", "alice")
        result = expand_env_vars({"caldav_username": "${TEST_USER}"})
        assert result == {"caldav_username": "alice"}

    def test_env_var_in_config_section(self, tmp_path, monkeypatch):
        """end-to-end: env var in config file is expanded before use."""
        import json

        from caldav.config import get_all_file_connection_params

        monkeypatch.setenv("MY_CALDAV_PASS", "s3cr3t")
        config = {
            "default": {
                "caldav_url": "https://example.com/",
                "caldav_username": "alice",
                "caldav_password": "${MY_CALDAV_PASS}",
            }
        }
        config_file = tmp_path / "calendar.conf"
        config_file.write_text(json.dumps(config))
        results = get_all_file_connection_params(str(config_file))
        assert results[0]["password"] == "s3cr3t"


class TestReadConfigYaml:
    """caldav.config.read_config must not let a config file build Python objects."""

    def test_python_tag_is_refused(self, tmp_path):
        from caldav.config import read_config

        marker = tmp_path / "ran"
        config_file = tmp_path / "calendar.conf"
        config_file.write_text(
            f"default:\n  caldav_url: !!python/object/apply:os.mkdir ['{marker}']\n"
        )
        with pytest.raises(ValueError, match="calendar.conf"):
            read_config(str(config_file))
        assert not marker.exists()

    def test_plain_yaml_still_works(self, tmp_path):
        from caldav.config import read_config

        config_file = tmp_path / "calendar.conf"
        config_file.write_text("default:\n  caldav_url: https://dav.example.com/\n")
        assert read_config(str(config_file)) == {
            "default": {"caldav_url": "https://dav.example.com/"}
        }


class TestTestKeyPrefix:
    """Keys starting with ``test_`` are reserved for test tooling (issue 786)."""

    def _write(self, tmp_path, section):
        import json

        config_file = tmp_path / "calendar.conf"
        config_file.write_text(
            json.dumps({"srv": {"caldav_url": "https://dav.example.com/", **section}})
        )
        return str(config_file)

    def test_test_allowed(self, tmp_path):
        from caldav.testing.selection import get_all_test_servers

        assert "srv" in get_all_test_servers(self._write(tmp_path, {"test_allowed": True}))

    def test_testing_allowed_is_deprecated(self, tmp_path):
        from caldav.testing.selection import get_all_test_servers

        config_file = self._write(tmp_path, {"testing_allowed": True})
        with pytest.warns(FutureWarning, match="test_allowed"):
            assert "srv" in get_all_test_servers(config_file)

    def test_deprecated_key_does_not_break_the_test_run(self, tmp_path):
        """pyproject.toml's filterwarnings must let the warning through
        rather than turn the developer's own config into a test error."""
        from caldav.config import resolve_features
        from caldav.testing.selection import get_all_test_servers

        config_file = self._write(tmp_path, {"testing_allowed": True})
        assert "srv" in get_all_test_servers(config_file)
        resolve_features("zimbra")

    def test_test_priority(self, tmp_path):
        from caldav.testing.selection import _ConfiguredServer, get_all_test_servers

        config_file = self._write(tmp_path, {"test_allowed": True, "test_priority": 5})
        params = get_all_test_servers(config_file)["srv"]
        assert _ConfiguredServer("srv", params).priority == 5
        assert "test_priority" not in extract_conn_keys(params)

    def test_priority_is_deprecated(self, tmp_path):
        from caldav.testing.selection import _ConfiguredServer, get_all_test_servers

        config_file = self._write(tmp_path, {"test_allowed": True, "priority": 5})
        with pytest.warns(FutureWarning, match="test_priority"):
            params = get_all_test_servers(config_file)["srv"]
            assert _ConfiguredServer("srv", params).priority == 5

    def test_embedded_server_priority(self):
        from caldav.testing import RadicaleServer

        assert RadicaleServer({"test_priority": 3}).priority == 3
        with pytest.warns(FutureWarning, match="test_priority"):
            assert RadicaleServer({"priority": 4}).priority == 4


def extract_conn_keys(params):
    from caldav.config import CONNKEYS

    return {k for k in params if k in CONNKEYS}


class TestGetAllFileConnectionParams:
    """Unit tests for caldav.config.get_all_file_connection_params."""

    def test_single_section_returns_one_dict(self, tmp_path):
        import json

        from caldav.config import get_all_file_connection_params

        config = {
            "default": {
                "caldav_url": "https://example.com/dav/",
                "caldav_username": "user",
                "caldav_password": "pass",
            }
        }
        config_file = tmp_path / "calendar.conf"
        config_file.write_text(json.dumps(config))
        results = get_all_file_connection_params(str(config_file), "default")
        assert len(results) == 1
        assert results[0]["url"] == "https://example.com/dav/"
        assert results[0]["username"] == "user"

    def test_calendar_name_extracted_from_section(self, tmp_path):
        import json

        from caldav.config import get_all_file_connection_params

        config = {
            "default": {
                "caldav_url": "https://example.com/dav/",
                "caldav_username": "user",
                "calendar_name": "My Calendar",
            }
        }
        config_file = tmp_path / "calendar.conf"
        config_file.write_text(json.dumps(config))
        results = get_all_file_connection_params(str(config_file), "default")
        assert len(results) == 1
        assert results[0]["calendar_name"] == "My Calendar"

    def test_calendar_url_extracted_from_section(self, tmp_path):
        import json

        from caldav.config import get_all_file_connection_params

        config = {
            "default": {
                "caldav_url": "https://example.com/dav/",
                "caldav_username": "user",
                "calendar_url": "/dav/user/mycalendar/",
            }
        }
        config_file = tmp_path / "calendar.conf"
        config_file.write_text(json.dumps(config))
        results = get_all_file_connection_params(str(config_file), "default")
        assert len(results) == 1
        assert results[0]["calendar_url"] == "/dav/user/mycalendar/"

    def test_section_with_features_but_no_url(self, tmp_path):
        """A section without caldav_url is usable when it has features —
        the client constructor resolves the URL from auto-connect.url hints."""
        import json

        from caldav.config import get_all_file_connection_params

        config = {
            "ecloud": {
                "caldav_username": "user@e.email",
                "caldav_password": "pass",
                "features": "ecloud",
            }
        }
        config_file = tmp_path / "calendar.conf"
        config_file.write_text(json.dumps(config))
        results = get_all_file_connection_params(str(config_file), "ecloud")
        assert len(results) == 1
        assert results[0]["username"] == "user@e.email"
        assert results[0]["features"]

    def test_get_connection_params_features_but_no_url(self, tmp_path):
        """Same as above, but through get_connection_params — the code path
        used by get_davclient(config_section=...)."""
        import json

        from caldav.config import get_connection_params

        config = {
            "ecloud": {
                "caldav_username": "user@e.email",
                "caldav_password": "pass",
                "features": "ecloud",
            }
        }
        config_file = tmp_path / "calendar.conf"
        config_file.write_text(json.dumps(config))
        params = get_connection_params(
            config_file=str(config_file), config_section="ecloud", environment=False
        )
        assert params is not None
        assert params["username"] == "user@e.email"
        assert params["features"]

    def test_meta_section_returns_multiple_dicts(self, tmp_path):
        import json

        from caldav.config import get_all_file_connection_params

        config = {
            "work": {
                "caldav_url": "https://work.example.com/dav/",
                "caldav_username": "wuser",
            },
            "personal": {
                "caldav_url": "https://personal.example.com/dav/",
                "caldav_username": "puser",
            },
            "all": {"contains": ["work", "personal"]},
        }
        config_file = tmp_path / "calendar.conf"
        config_file.write_text(json.dumps(config))
        results = get_all_file_connection_params(str(config_file), "all")
        assert len(results) == 2
        urls = {r["url"] for r in results}
        assert urls == {
            "https://work.example.com/dav/",
            "https://personal.example.com/dav/",
        }


class TestNameOutsideTestMode:
    """Without test mode, ``name=`` picks a config section.

    It used to be read only in test mode and dropped otherwise, so
    get_davclient(name="bedework3") quietly connected to the default
    section: a personal server, where the caller meant a test server."""

    CONFIG = {
        "default": {"caldav_url": "https://personal.example.com/"},
        "work": {"caldav_url": "https://work.example.com/"},
    }

    def _config_file(self, tmp_path):
        import json

        config_file = tmp_path / "calendar.conf"
        config_file.write_text(json.dumps(self.CONFIG))
        return str(config_file)

    def _params(self, tmp_path, **kwargs):
        from caldav.config import get_connection_params

        return get_connection_params(
            config_file=self._config_file(tmp_path), environment=False, **kwargs
        )

    def test_name_selects_section(self, tmp_path):
        params = self._params(tmp_path, name="work")
        assert params["url"] == "https://work.example.com/"

    def test_unknown_name_raises(self, tmp_path):
        from calendaring_config import ConfigError

        with pytest.raises(ConfigError):
            self._params(tmp_path, name="bedework3")

    def test_config_section_wins_over_name(self, tmp_path):
        """caldav-server-tester passes --name as a label beside
        --config-section; the section decides."""
        params = self._params(tmp_path, name="label", config_section="work")
        assert params["url"] == "https://work.example.com/"

    def test_get_davclient(self, tmp_path):
        from caldav import get_davclient

        client = get_davclient(
            config_file=self._config_file(tmp_path), environment=False, name="work"
        )
        assert str(client.url) == "https://work.example.com/"

    def test_get_calendars_targets(self, tmp_path):
        """get_calendars() reads the file through its own path."""
        from caldav import DAVClient
        from caldav.base_client import _get_calendars_targets

        targets = _get_calendars_targets(
            DAVClient, config_file=self._config_file(tmp_path), environment=False, name="work"
        )
        assert [str(client.url) for client, _, _ in targets] == ["https://work.example.com/"]

    def test_caldav_url_outranks_name(self, tmp_path, monkeypatch):
        """As for config_section=, a CALDAV_URL replaces the config file,
        so name= has no say then.  Documented, not wanted."""
        from caldav.config import get_connection_params

        monkeypatch.delenv("PYTHON_CALDAV_USE_TEST_SERVER", raising=False)
        monkeypatch.setenv("CALDAV_URL", "https://env.example.com/")
        params = get_connection_params(config_file=self._config_file(tmp_path), name="nonexistent")
        assert params["url"] == "https://env.example.com/"


class TestExplicitParamsMerge:
    """get_connection_params explicit kwargs must be merged with env/file config.

    The old code only returned explicit_params when 'url' or 'features' was present;
    params like password-only were silently discarded when an env/file source was found.
    """

    def test_explicit_password_merged_with_env_url(self, monkeypatch):
        """get_connection_params(password='secret') with CALDAV_URL in env must include the password."""
        from caldav.config import get_connection_params

        monkeypatch.setenv("CALDAV_URL", "https://env.example.com/")
        monkeypatch.setenv("CALDAV_USERNAME", "envuser")
        # Unset file config to avoid config-file interference
        monkeypatch.delenv("CALDAV_CONFIG_FILE", raising=False)
        result = get_connection_params(password="secret", check_config_file=False)
        assert result is not None
        assert result.get("password") == "secret"
        assert result.get("url") == "https://env.example.com/"

    def test_explicit_none_does_not_clobber_env_url(self, monkeypatch):
        """Gate finding F8: a kwarg that is explicitly None is "not supplied",
        not "unset it".

        The common CLI wrapper -- get_davclient(url=args.url,
        username=args.user, password=args.password) where the user only gave
        --password -- overlaid url=None on top of the winning source and
        wiped CALDAV_URL."""
        from caldav.config import get_connection_params

        monkeypatch.setenv("CALDAV_URL", "https://env.example.com/")
        monkeypatch.setenv("CALDAV_USERNAME", "envuser")
        monkeypatch.delenv("CALDAV_CONFIG_FILE", raising=False)
        result = get_connection_params(
            url=None, username=None, password="secret", check_config_file=False
        )
        assert result is not None
        assert result.get("url") == "https://env.example.com/"
        assert result.get("username") == "envuser"
        assert result.get("password") == "secret"

    def test_empty_string_username_is_still_explicit(self, monkeypatch):
        """An empty username is meaningful (servers with no auth) and must
        not be discarded along with the Nones."""
        from caldav.config import get_connection_params

        monkeypatch.setenv("CALDAV_URL", "https://env.example.com/")
        monkeypatch.setenv("CALDAV_USERNAME", "envuser")
        monkeypatch.delenv("CALDAV_CONFIG_FILE", raising=False)
        result = get_connection_params(username="", check_config_file=False)
        assert result is not None
        assert result.get("username") == ""

    def test_explicit_params_merged_with_test_server_config(self, monkeypatch):
        """Gate finding F8: the testconfig branch returned the test-server
        config verbatim, dropping the explicit kwargs entirely."""
        from caldav.config import get_connection_params
        from caldav.testing import selection

        monkeypatch.setattr(
            selection,
            "_get_test_server_config",
            lambda *a, **kw: {"url": "https://testserver.example.com/", "username": "testuser"},
        )
        result = get_connection_params(testconfig=True, password="secret")
        assert result is not None
        assert result.get("url") == "https://testserver.example.com/"
        assert result.get("password") == "secret"


class TestSharedConfigFormat:
    """The config file is read through calendaring-config (issue 786)."""

    @pytest.fixture(autouse=True)
    def _clean_env(self, no_config_files):
        pass

    def _write(self, tmp_path, config, name="calendar.conf"):
        import json

        config_file = tmp_path / name
        config_file.parent.mkdir(parents=True, exist_ok=True)
        config_file.write_text(json.dumps(config))
        config_file.chmod(0o600)
        return str(config_file)

    def test_kind_section(self, tmp_path):
        from caldav.config import get_connection_params

        config_file = self._write(
            tmp_path, {"default": {"kind": "caldav", "url": "https://dav.example.com/"}}
        )
        assert get_connection_params(config_file=config_file) == {"url": "https://dav.example.com/"}

    def test_password_command(self, tmp_path):
        import sys

        from caldav.config import get_connection_params

        config_file = self._write(
            tmp_path,
            {
                "default": {
                    "caldav_url": "https://dav.example.com/",
                    "caldav_password_command": [sys.executable, "-c", "print('s3cr3t')"],
                }
            },
        )
        assert get_connection_params(config_file=config_file)["password"] == "s3cr3t"

    def test_environment_overrides_key_by_key(self, tmp_path, monkeypatch):
        """https://github.com/python-caldav/caldav/issues/780"""
        from caldav.config import get_connection_params

        config_file = self._write(tmp_path, {"default": {"caldav_url": "https://dav.example.com/"}})
        monkeypatch.setenv("CALDAV_PASSWORD", "from-env")
        assert get_connection_params(config_file=config_file) == {
            "url": "https://dav.example.com/",
            "password": "from-env",
        }
        assert "password" not in get_connection_params(config_file=config_file, environment=False)

    def test_environment_values_are_converted(self, monkeypatch):
        from caldav.config import get_connection_params

        monkeypatch.setenv("CALDAV_URL", "https://env.example.com/")
        monkeypatch.setenv("CALDAV_REQUIRE_TLS", "false")
        monkeypatch.setenv("CALDAV_HUGE_TREE", "1")
        monkeypatch.setenv("CALDAV_SSL_VERIFY_CERT", "/etc/ssl/ca.pem")
        monkeypatch.setenv("CALDAV_HEADERS", '{"X-Test": "1"}')
        monkeypatch.setenv("CALDAV_FEATURES", "radicale")
        params = get_connection_params(check_config_file=False)
        assert params["require_tls"] is False
        assert params["huge_tree"] is True
        assert params["ssl_verify_cert"] == "/etc/ssl/ca.pem"
        assert params["headers"] == {"X-Test": "1"}
        assert isinstance(params["features"], dict)

    def test_bad_headers_is_an_error(self, monkeypatch):
        from caldav.config import get_connection_params

        monkeypatch.setenv("CALDAV_URL", "https://env.example.com/")
        monkeypatch.setenv("CALDAV_HEADERS", "X-Test: 1")
        with pytest.raises(ValueError, match="headers"):
            get_connection_params(check_config_file=False)

    def test_unknown_key_is_warned_about(self, tmp_path, caplog):
        from caldav.config import get_connection_params

        config_file = self._write(
            tmp_path,
            {
                "default": {
                    "caldav_url": "https://dav.example.com/",
                    "caldav_pasword": "typo",
                    "calendar_name": "Work",
                    "test_allowed": True,
                    "testing_allowed": True,
                    "x_colour": "blue",
                    "extra_config": {},
                }
            },
        )
        with caplog.at_level("WARNING", logger="caldav"):
            get_connection_params(config_file=config_file)
        assert [r.getMessage() for r in caplog.records if r.levelname == "WARNING"] == [
            "config section default: unknown key 'pasword'"
        ]

    def test_other_kinds_are_skipped(self, tmp_path):
        from caldav.config import get_all_file_connection_params

        config_file = self._write(
            tmp_path,
            {
                "dav": {"kind": "caldav", "url": "https://dav.example.com/"},
                "mail": {"kind": "jmap", "url": "https://jmap.example.com/"},
                "files": {"url": "~/calendars"},
                "plain": {"url": "https://plain.example.com/"},
                "all": {"contains": ["*"]},
            },
        )
        urls = [p["url"] for p in get_all_file_connection_params(config_file, "all")]
        assert urls == ["https://dav.example.com/", "https://plain.example.com/"]

    def test_pycal_path_is_searched_first(self, tmp_path):
        from caldav.config import get_connection_params

        home = tmp_path / "home" / ".config"
        self._write(
            home, {"default": {"caldav_url": "https://old.example.com/"}}, "caldav/calendar.conf"
        )
        self._write(
            home, {"default": {"caldav_url": "https://new.example.com/"}}, "pycal/calendar.yaml"
        )
        assert get_connection_params()["url"] == "https://new.example.com/"

    def test_jmap_url_does_not_hide_the_file(self, tmp_path, monkeypatch):
        from caldav.config import get_all_file_connection_params, get_connection_params

        config_file = self._write(tmp_path, {"default": {"caldav_url": "https://dav.example.com/"}})
        monkeypatch.setenv("JMAP_URL", "https://jmap.example.com/")
        assert get_connection_params(config_file=config_file)["url"] == "https://dav.example.com/"
        assert get_all_file_connection_params(config_file, environment=True)[0]["url"] == (
            "https://dav.example.com/"
        )

    def test_environment_secrets_without_the_file(self, monkeypatch):
        from caldav.config import get_connection_params

        monkeypatch.setenv("CALDAV_URL", "https://env.example.com/")
        monkeypatch.setenv("CALDAV_PASSWORD_COMMAND", "pass show dav")
        with pytest.raises(ValueError, match="must be a list"):
            get_connection_params(check_config_file=False)

    def test_headers_error_hides_the_value(self, monkeypatch):
        from caldav.config import get_connection_params

        monkeypatch.setenv("CALDAV_URL", "https://env.example.com/")
        monkeypatch.setenv("CALDAV_HEADERS", "Authorization: Bearer s3cr3t")
        with pytest.raises(ValueError) as e:
            get_connection_params(check_config_file=False)
        assert "s3cr3t" not in str(e.value)

    def test_calendaring_variables_come_first(self, tmp_path, monkeypatch):
        from caldav.config import get_connection_params

        config_file = self._write(
            tmp_path,
            {
                "a": {"caldav_url": "https://a.example.com/"},
                "b": {"caldav_url": "https://b.example.com/"},
            },
        )
        monkeypatch.setenv("CALDAV_CONFIG_FILE", config_file)
        monkeypatch.setenv("CALDAV_CONFIG_SECTION", "a")
        monkeypatch.setenv("CALENDARING_CONFIG_SECTION", "b")
        assert get_connection_params()["url"] == "https://b.example.com/"

    def test_extract_reads_the_new_format(self, tmp_path, caplog):
        import sys

        from caldav.config import extract_conn_params_from_section

        config_file = self._write(tmp_path, {})
        command = [sys.executable, "-c", "print('s3cr3t')"]
        new = {"kind": "caldav", "url": "https://dav.example.com/", "password_command": command}
        assert extract_conn_params_from_section(new, config_file) == {
            "url": "https://dav.example.com/",
            "password": "s3cr3t",
        }
        with pytest.raises(ValueError, match="file"):
            extract_conn_params_from_section(new)
        assert extract_conn_params_from_section({"kind": "jmap", "url": "x"}) is None
        # plann passes its command line arguments too: no warnings about those
        cli = {"caldav_url": "https://dav.example.com/", "caldav_proxy": None, "calendar_name": "W"}
        with caplog.at_level("WARNING", logger="caldav"):
            assert extract_conn_params_from_section({**cli, "debug": True}) == {
                "url": "https://dav.example.com/"
            }
        assert not caplog.records
        assert "features" in extract_conn_params_from_section({"features": "radicale"})

    def test_extract_names_the_section_in_errors(self, tmp_path):
        import sys

        from caldav.config import extract_conn_params_from_section

        config_file = self._write(tmp_path, {})
        failing = {"caldav_url": "u", "caldav_password_command": [sys.executable, "-c", "exit(3)"]}
        with pytest.raises(ValueError, match="section work "):
            extract_conn_params_from_section(failing, config_file, section_name="work")
        with pytest.raises(ValueError):
            extract_conn_params_from_section(failing, config_file)

    def test_test_servers_name_the_section_in_errors(self, tmp_path):
        import sys

        from caldav.testing.selection import get_all_test_servers

        config_file = self._write(
            tmp_path,
            {
                "scratch": {
                    "caldav_url": "https://test.example.com/",
                    "caldav_password_command": [sys.executable, "-c", "exit(3)"],
                    "test_allowed": True,
                }
            },
        )
        with pytest.raises(ValueError, match="section scratch "):
            get_all_test_servers(config_file)

    def test_test_servers_in_the_new_format(self, tmp_path):
        import sys

        from caldav.testing.selection import get_all_test_servers

        command = [sys.executable, "-c", "print('s3cr3t')"]
        config_file = self._write(
            tmp_path,
            {
                "scratch": {
                    "kind": "caldav",
                    "url": "https://test.example.com/",
                    "password_command": command,
                    "test_allowed": True,
                    "test_priority": 5,
                }
            },
        )
        params = get_all_test_servers(config_file)["scratch"]
        assert params["url"] == "https://test.example.com/"
        assert params["password"] == "s3cr3t"
        assert params["test_priority"] == 5


class TestResolveFeaturesMutation:
    """resolve_features and testing.py server classes must deepcopy hint dicts.

    Returning or shallow-copying a module-level dict then mutating a nested key
    permanently corrupts the module-level dict for all subsequent users.
    """

    def test_resolve_features_string_returns_independent_copy(self):
        """resolve_features('xandikos') must return a deep copy, not the module object."""
        from caldav import compatibility_hints as hints
        from caldav.config import resolve_features

        original_domain = hints.xandikos.get("auto-connect.url", {}).get("domain", "<sentinel>")
        result = resolve_features("xandikos")
        # Mutate the returned copy
        if "auto-connect.url" in result and isinstance(result["auto-connect.url"], dict):
            result["auto-connect.url"]["domain"] = "MUTATED:9999"
        # Original must be unchanged
        assert hints.xandikos.get("auto-connect.url", {}).get("domain") == original_domain


class TestResolveProperties:
    """Tests for _resolve_properties unbound variable bug (issue #647 / calendar-cli #114)."""

    def _make_calendar(self, path="/calendar/"):
        client = DAVClient(url="https://example.com")
        return Calendar(client=client, url=f"https://example.com{path}")

    def test_resolve_properties_empty_dict_production_mode(self):
        """In PRODUCTION mode, error.assert_ only logs; _resolve_properties must
        not crash with UnboundLocalError when properties dict is empty."""
        cal = self._make_calendar()
        with mock.patch.object(error, "debugmode", "PRODUCTION"):
            result = cal._resolve_properties({})
        assert result == {}

    def test_resolve_properties_unmatched_paths_production_mode(self):
        """Same but with a non-empty properties dict where path does not match."""
        cal = self._make_calendar("/calendar/")
        with mock.patch.object(error, "debugmode", "PRODUCTION"):
            result = cal._resolve_properties(
                {"/other/path/": {"foo": "bar"}, "/yet/another/": {"baz": "qux"}}
            )
        assert result == {}


class TestAddOrganizer:
    """Unit tests for CalendarObjectResource.add_organizer() (issue #524)."""

    _ev = """\
BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Test//Test//EN
BEGIN:VEVENT
UID:test-add-organizer@example.com
DTSTAMP:20240101T000000Z
DTSTART:20240601T100000Z
DTEND:20240601T110000Z
SUMMARY:Test event
END:VEVENT
END:VCALENDAR
"""

    def _make_event(self):
        return Event(data=self._ev)

    def test_add_organizer_email_string(self):
        """Passing a plain email string sets the ORGANIZER field."""
        ev = self._make_event()
        ev.add_organizer("organizer@example.com")
        organizer = ev.icalendar_component.get("organizer")
        assert organizer is not None
        assert "organizer@example.com" in str(organizer)

    def test_add_organizer_mailto_string(self):
        """Passing a mailto: URI sets the ORGANIZER field."""
        ev = self._make_event()
        ev.add_organizer("mailto:organizer@example.com")
        organizer = ev.icalendar_component.get("organizer")
        assert str(organizer) == "mailto:organizer@example.com"

    def test_add_organizer_vcal_address(self):
        """Passing a vCalAddress directly sets the ORGANIZER field."""
        from icalendar import vCalAddress

        ev = self._make_event()
        addr = vCalAddress("mailto:organizer@example.com")
        ev.add_organizer(addr)
        organizer = ev.icalendar_component.get("organizer")
        assert str(organizer) == "mailto:organizer@example.com"

    def test_add_organizer_replaces_existing(self):
        """Calling add_organizer twice replaces the first value, no duplicate."""
        ev = self._make_event()
        ev.add_organizer("first@example.com")
        ev.add_organizer("second@example.com")
        comp = ev.icalendar_component
        ## icalendar stores repeated properties as a list; ORGANIZER should be
        ## a single value, not a list.
        organizer = comp.get("organizer")
        assert not isinstance(organizer, list), "ORGANIZER should not be duplicated"
        assert "second@example.com" in str(organizer)

    def test_add_organizer_no_arg_uses_principal(self):
        """Calling add_organizer() without arguments uses the current principal."""
        from icalendar import vCalAddress

        ev = self._make_event()
        mock_client = mock.MagicMock()
        mock_principal = mock.MagicMock()
        mock_principal.get_vcal_address.return_value = vCalAddress("mailto:me@example.com")
        mock_client.principal.return_value = mock_principal
        ev.client = mock_client
        ev.add_organizer()
        organizer = ev.icalendar_component.get("organizer")
        assert str(organizer) == "mailto:me@example.com"

    def test_add_organizer_no_arg_no_client_raises(self):
        """Calling add_organizer() without arguments and no client raises ValueError."""
        ev = self._make_event()
        ev.client = None
        with pytest.raises(ValueError):
            ev.add_organizer()

    def test_add_organizer_principal_object(self):
        """Passing a Principal object directly calls get_vcal_address() on it."""
        from icalendar import vCalAddress

        ev = self._make_event()
        mock_principal = mock.MagicMock(spec=Principal)
        mock_principal.get_vcal_address.return_value = vCalAddress("mailto:organizer@example.com")
        ev.add_organizer(mock_principal)
        organizer = ev.icalendar_component.get("organizer")
        assert str(organizer) == "mailto:organizer@example.com"
        mock_principal.get_vcal_address.assert_called_once()


class TestChangeAttendeeStatusFallback:
    """Unit tests for change_attendee_status() fallback when calendar_user_address_set() is unavailable.

    Covers issue https://github.com/python-caldav/caldav/issues/399: accept_invite() fails on servers
    that do not expose the calendar-user-address-set property (RFC6638 §2.4.1).
    """

    _invite = """\
BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Test//Test//EN
METHOD:REQUEST
BEGIN:VEVENT
UID:test-invite-399@example.com
DTSTAMP:20240101T000000Z
DTSTART:20240601T100000Z
DTEND:20240601T110000Z
SUMMARY:Test invite
ORGANIZER:mailto:organizer@example.com
ATTENDEE;PARTSTAT=NEEDS-ACTION:mailto:attendee@example.com
END:VEVENT
END:VCALENDAR
"""

    def _make_event_with_mock_client(self, username):
        from caldav.collection import Principal
        from caldav.lib import error as caldav_error

        ev = Event(data=self._invite)
        mock_client = mock.MagicMock()
        mock_client.username = username
        mock_principal = mock.MagicMock(spec=Principal)
        mock_principal.calendar_user_address_set.side_effect = caldav_error.NotFoundError(
            "calendar-user-address-set not supported"
        )
        mock_client.principal.return_value = mock_principal
        ev.client = mock_client
        return ev

    def test_change_attendee_status_falls_back_to_email_username(self):
        """When calendar_user_address_set() raises NotFoundError and username is an email,
        change_attendee_status() should use the username as the attendee address."""
        ev = self._make_event_with_mock_client("attendee@example.com")
        ev.change_attendee_status(partstat="ACCEPTED")
        attendee = ev.icalendar_component["attendee"]
        assert attendee.params.get("PARTSTAT") == "ACCEPTED"

    def test_change_attendee_status_raises_when_username_not_email(self):
        """When calendar_user_address_set() raises NotFoundError and username is not an email,
        change_attendee_status() should re-raise NotFoundError with a descriptive message."""
        from caldav.lib import error as caldav_error

        ev = self._make_event_with_mock_client("just_a_username")
        with pytest.raises(caldav_error.NotFoundError):
            ev.change_attendee_status(partstat="ACCEPTED")

    @pytest.mark.asyncio
    async def test_change_attendee_status_auto_detects_async_principal(self):
        """Async auto-detection updates only the current principal's attendee."""
        from caldav.aio import AsyncDAVClient

        client = AsyncDAVClient(
            url="https://calendar.example.com/",
            username="not-an-email",
            enable_rfc6764=False,
        )
        principal = Principal(client=client, url="https://calendar.example.com/principal/")
        principal.calendar_user_address_set = mock.AsyncMock(
            return_value=["mailto:attendee@example.com"]
        )
        client.principal = mock.AsyncMock(return_value=principal)
        event_data = self._invite.replace(
            "ATTENDEE;PARTSTAT=NEEDS-ACTION:mailto:attendee@example.com",
            "ATTENDEE;PARTSTAT=NEEDS-ACTION:mailto:attendee@example.com\n"
            "ATTENDEE;PARTSTAT=TENTATIVE:mailto:other@example.com",
        )
        ev = Event(client=client, data=event_data)

        try:
            result = ev.change_attendee_status(partstat="ACCEPTED")
            assert hasattr(result, "__await__")
            await result
        finally:
            await client.close()

        attendees = ev.icalendar_component.get("attendee")
        assert isinstance(attendees, list)
        assert attendees[0].params["PARTSTAT"] == "ACCEPTED"
        assert attendees[1].params["PARTSTAT"] == "TENTATIVE"
        principal.calendar_user_address_set.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_change_attendee_status_async_principal_argument_is_awaited(self):
        """An explicit Principal is resolved asynchronously before matching."""
        from caldav.aio import AsyncDAVClient

        client = AsyncDAVClient(
            url="https://calendar.example.com/",
            username="attendee@example.com",
            enable_rfc6764=False,
        )
        principal = Principal(client=client, url="https://calendar.example.com/principal/")
        principal.calendar_user_address_set = mock.AsyncMock(
            return_value=["mailto:attendee@example.com"]
        )
        ev = Event(client=client, data=self._invite)

        try:
            await ev.change_attendee_status(principal, partstat="ACCEPTED")
        finally:
            await client.close()

        attendee = ev.icalendar_component["attendee"]
        assert attendee.params["PARTSTAT"] == "ACCEPTED"

    @pytest.mark.asyncio
    async def test_change_attendee_status_async_falls_back_to_email_username(self):
        """Async auto-detection falls back when address-set is unavailable."""
        from caldav.aio import AsyncDAVClient

        client = AsyncDAVClient(
            url="https://calendar.example.com/",
            username="attendee@example.com",
            enable_rfc6764=False,
        )
        principal = Principal(client=client, url="https://calendar.example.com/principal/")
        principal.calendar_user_address_set = mock.AsyncMock(
            side_effect=error.NotFoundError("calendar-user-address-set unavailable")
        )
        client.principal = mock.AsyncMock(return_value=principal)
        ev = Event(client=client, data=self._invite)

        try:
            await ev.change_attendee_status(partstat="ACCEPTED")
        finally:
            await client.close()

        attendee = ev.icalendar_component["attendee"]
        assert attendee.params["PARTSTAT"] == "ACCEPTED"

    @pytest.mark.asyncio
    async def test_change_attendee_status_async_missing_attendee_uses_principal_url(self):
        """Async missing-attendee errors use the principal URL without sync I/O."""
        from caldav.aio import AsyncDAVClient

        client = AsyncDAVClient(
            url="https://calendar.example.com/",
            username="attendee@example.com",
            enable_rfc6764=False,
        )
        principal = Principal(client=client, url="https://calendar.example.com/principal/")
        principal.calendar_user_address_set = mock.AsyncMock(
            return_value=["mailto:not-in-event@example.com"]
        )
        client.principal = mock.AsyncMock(return_value=principal)
        ev = Event(client=client, data=self._invite)

        try:
            with pytest.raises(error.NotFoundError, match=str(principal.url)):
                await ev.change_attendee_status(partstat="ACCEPTED")
        finally:
            await client.close()

    @pytest.mark.asyncio
    async def test_change_attendee_status_async_empty_addresses_do_not_false_succeed(self):
        """Empty address hrefs fall back to the principal URL and still require a match."""
        from caldav.aio import AsyncDAVClient

        client = AsyncDAVClient(
            url="https://calendar.example.com/",
            username="attendee@example.com",
            enable_rfc6764=False,
        )
        principal = Principal(client=client, url="https://calendar.example.com/principal/")
        principal.calendar_user_address_set = mock.AsyncMock(return_value=[None, ""])
        client.principal = mock.AsyncMock(return_value=principal)
        ev = Event(client=client, data=self._invite)

        try:
            with pytest.raises(error.NotFoundError) as exc_info:
                await ev.change_attendee_status(partstat="ACCEPTED")
        finally:
            await client.close()

        assert str(principal.url) in str(exc_info.value)

    @pytest.mark.asyncio
    async def test_change_attendee_status_explicit_async_attendee_is_synchronous(self):
        """An explicit attendee keeps the in-memory synchronous API on async clients."""
        from caldav.aio import AsyncDAVClient

        client = AsyncDAVClient(
            url="https://calendar.example.com/",
            username="attendee@example.com",
            enable_rfc6764=False,
        )
        ev = Event(client=client, data=self._invite)

        try:
            result = ev.change_attendee_status("attendee@example.com", partstat="ACCEPTED")
        finally:
            await client.close()

        assert result is None
        attendee = ev.icalendar_component["attendee"]
        assert attendee.params["PARTSTAT"] == "ACCEPTED"


class TestAddAttendee:
    """add_attendee() crashes with UnboundLocalError on uppercase MAILTO: scheme.

    RFC 3986 §3.1 specifies URI schemes are case-insensitive, so "MAILTO:user@example.com"
    is valid and common in real-world iCalendar data.  The old code only matched lowercase
    "mailto:" — uppercase fell through all string branches, leaving attendee_obj unassigned.
    """

    _base_event = """\
BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Test//Test//EN
BEGIN:VEVENT
UID:test-add-attendee@example.com
DTSTAMP:20240101T000000Z
DTSTART:20240601T100000Z
DTEND:20240601T110000Z
SUMMARY:Test event
END:VEVENT
END:VCALENDAR
"""

    def test_add_attendee_uppercase_mailto(self):
        """add_attendee('MAILTO:user@example.com') must not raise UnboundLocalError."""
        ev = Event(data=self._base_event)
        ev.add_attendee("MAILTO:user@example.com")
        attendee = ev.icalendar_component["attendee"]
        assert "user@example.com" in str(attendee).lower()

    def test_add_attendee_mixed_case_mailto(self):
        """Mixed-case scheme variants like 'Mailto:' must also work."""
        ev = Event(data=self._base_event)
        ev.add_attendee("Mailto:user@example.com")
        attendee = ev.icalendar_component["attendee"]
        assert "user@example.com" in str(attendee).lower()


class TestChangeAttendeeStatusNoAttendees:
    """change_attendee_status() raises bare KeyError when event has no ATTENDEE property.

    ical_obj["attendee"] raises KeyError when the key is absent; the NotFoundError-catching
    loop in the Principal branch never sees it, so the "Principal is not invited" message
    is unreachable and callers get an unexpected KeyError instead.

    Also: the not-found message contained a literal '%s' placeholder that was never
    substituted.
    """

    _event_no_attendees = """\
BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Test//Test//EN
BEGIN:VEVENT
UID:test-no-attendees@example.com
DTSTAMP:20240101T000000Z
DTSTART:20240601T100000Z
DTEND:20240601T110000Z
SUMMARY:Event with no attendees
END:VEVENT
END:VCALENDAR
"""

    def test_change_attendee_status_no_attendees_raises_not_found(self):
        """Calling change_attendee_status on an event with no ATTENDEE must raise
        NotFoundError, not KeyError."""
        ev = Event(data=self._event_no_attendees)
        with pytest.raises(error.NotFoundError):
            ev.change_attendee_status("mailto:nobody@example.com", partstat="ACCEPTED")

    def test_change_attendee_status_error_message_contains_attendee(self):
        """The not-found error message must contain the attendee address, not a literal '%s'."""
        ev = Event(data=self._event_no_attendees)
        with pytest.raises(error.NotFoundError) as exc_info:
            ev.change_attendee_status("mailto:nobody@example.com", partstat="ACCEPTED")
        assert "%s" not in str(exc_info.value)
        assert "nobody@example.com" in str(exc_info.value)


class TestFeatureSetCopyFeatureSet:
    """FeatureSet.copy_feature_set() correctness bugs.

    Merging a plain-string feature over an existing string-valued feature raised
    bare AssertionError because the 'support' not in server_node guard prevented the
    update branch from running.

    An unknown feature name produced a UserWarning but was still stored in
    _server_features; a later collapse()/is_supported() then hit a message-less
    AssertionError far from the originating config.  Unknown features must be skipped
    (continue after warning) so bad keys never contaminate the feature set.
    """

    def test_string_feature_can_be_overridden(self):
        """copy_feature_set must accept a string value that overrides an existing string."""
        from caldav.compatibility_hints import FeatureSet

        fs = FeatureSet({"scheduling": "unsupported"})
        fs.copy_feature_set({"scheduling": "fragile"})
        assert fs.is_supported("scheduling") is False  # fragile → False per is_supported semantics

    def test_string_feature_full_override(self):
        """Overriding 'unsupported' with 'full' must make is_supported return True."""
        from caldav.compatibility_hints import FeatureSet

        fs = FeatureSet({"scheduling": "unsupported"})
        fs.copy_feature_set({"scheduling": "full"})
        assert fs.is_supported("scheduling") is True

    def test_unknown_feature_warns_and_does_not_store(self):
        """An unknown feature name must emit UserWarning and must NOT be stored."""
        import warnings

        from caldav.compatibility_hints import FeatureSet

        fs = FeatureSet({})
        with warnings.catch_warnings(record=True) as w:
            warnings.simplefilter("always")
            fs.copy_feature_set({"totally_nonexistent_feature_xyz": "full"})

        assert any("totally_nonexistent_feature_xyz" in str(warning.message) for warning in w)
        # The bad key must NOT be in the internal feature dict
        assert "totally_nonexistent_feature_xyz" not in fs._server_features

    def test_copyFeatureSet_is_deprecated_alias(self):
        """The old camelCase name still works but emits DeprecationWarning."""
        from caldav.compatibility_hints import FeatureSet

        fs = FeatureSet({"scheduling": "unsupported"})
        with pytest.warns(DeprecationWarning, match="copy_feature_set") as rec:
            fs.copyFeatureSet({"scheduling": "full"})
        assert fs.is_supported("scheduling") is True
        ## the warning should point at the caller, not at the alias
        assert rec[0].filename == __file__


class TestXMLEntityHardening:
    """XML parser must not expand entity references from untrusted server data.

    etree.XMLParser without resolve_entities=False expands inline DOCTYPE
    entities, allowing a malicious server to inject arbitrary text into
    parsed values.  With resolve_entities=False the entity reference is
    left as-is (text becomes None for element content).
    """

    def test_xml_entity_not_expanded(self):
        """Entity defined in DOCTYPE must NOT be expanded into element text."""
        xml = b"""<?xml version="1.0"?>
<!DOCTYPE foo [<!ENTITY xxe "INJECTED">]>
<multistatus xmlns="DAV:">
  <response>
    <href>/</href>
    <propstat>
      <prop><displayname>&xxe;</displayname></prop>
      <status>HTTP/1.1 200 OK</status>
    </propstat>
  </response>
</multistatus>"""
        resp = MockedDAVResponse(xml)
        assert resp.tree is not None
        displayname_el = resp.tree.find(".//{DAV:}displayname")
        assert displayname_el is not None
        assert displayname_el.text != "INJECTED", (
            "XML entity was expanded — resolve_entities=False is missing from the parser"
        )


class TestDAVClientCredentialPrecedence:
    """DAVClient credential handling bugs.

    - URL with username but no password (user@host) crashed with TypeError inside
      urllib.parse.unquote(None).
    - URL credentials had higher precedence than explicit kwargs; async client was
      the opposite (explicit kwargs win).  Now sync matches async: explicit kwargs win.
    """

    def test_url_with_user_but_no_password_does_not_crash(self):
        """DAVClient(url='https://user@host/', password='p') must not raise TypeError."""
        client = DAVClient(url="https://user@cal.example.com/dav/", password="secret")
        assert client.username == "user"
        assert client.password == "secret"

    def test_explicit_kwargs_take_precedence_over_url_credentials(self):
        """Explicit username/password kwargs must override credentials embedded in the URL."""
        client = DAVClient(
            url="https://urluser:urlpass@cal.example.com/dav/",
            username="kwarguser",
            password="kwargpass",
        )
        assert client.username == "kwarguser"
        assert client.password == "kwargpass"

    def test_explicit_username_does_not_borrow_url_password(self):
        """Gate finding F6: credentials are a pair, not two independent fields.

        Merging them field by field produced ``username="alice"`` with
        ``password="hunter2"`` — alice's login shipping bob's password."""
        client = DAVClient(
            url="https://bob:hunter2@cal.example.com/dav/",
            username="alice",
        )
        assert client.username == "alice"
        assert client.password is None

    def test_explicit_password_still_pairs_with_the_url_username(self):
        """Overriding only the password keeps the pair coherent: the username
        still comes from the URL, so there is no account mismatch."""
        client = DAVClient(
            url="https://bob:hunter2@cal.example.com/dav/",
            password="s3cret",
        )
        assert client.username == "bob"
        assert client.password == "s3cret"


class TestRepeatedHrefCalendarData:
    """RFC 4918 section 14.24 forbids an href to appear in more than one
    DAV:response, but Bedework 5 answers an expanded calendar-query with one
    response per recurrence instance, all under the href of the resource."""

    @staticmethod
    def _response(recurrence_id: str) -> str:
        return f"""  <DAV:response>
    <DAV:href>/ucaldav/user/vbede/cal/yearly.ics</DAV:href>
    <DAV:propstat>
      <DAV:prop>
    <calendar-data content-type="text/calendar"><![CDATA[BEGIN:VCALENDAR
PRODID://Bedework.org//BedeWork V3.14//EN
VERSION:2.0
BEGIN:VEVENT
RECURRENCE-ID;VALUE=DATE:{recurrence_id}
DTEND;VALUE=DATE:{int(recurrence_id) + 1}
DTSTAMP:20260913T141843Z
DTSTART;VALUE=DATE:{recurrence_id}
SUMMARY:yearly
UID:yearly
END:VEVENT
END:VCALENDAR
]]></calendar-data>
      </DAV:prop>
      <DAV:status>HTTP/1.1 200 ok</DAV:status>
    </DAV:propstat>
  </DAV:response>
"""

    def _calendar_data(self, *recurrence_ids: str) -> str:
        xml = (
            '<DAV:multistatus xmlns="urn:ietf:params:xml:ns:caldav" xmlns:DAV="DAV:">\n'
            + "".join(self._response(rid) for rid in recurrence_ids)
            + "</DAV:multistatus>"
        )
        result = MockedDAVResponse(xml).expand_simple_props(props=[cdav.CalendarData()])
        assert list(result) == ["/ucaldav/user/vbede/cal/yearly.ics"]
        return result["/ucaldav/user/vbede/cal/yearly.ics"][cdav.CalendarData.tag]

    def test_instances_are_merged(self) -> None:
        cal = icalendar.Calendar.from_ical(self._calendar_data("20261102", "20271102"))
        recurrence_ids = [str(e["RECURRENCE-ID"].to_ical(), "ascii") for e in cal.walk("VEVENT")]
        assert recurrence_ids == ["20261102", "20271102"]

    def test_repeated_instance_is_not_duplicated(self) -> None:
        cal = icalendar.Calendar.from_ical(self._calendar_data("20261102", "20261102"))
        assert len(cal.walk("VEVENT")) == 1

    @staticmethod
    def _with_timezone(tzid: str, uid: str) -> str:
        return (
            "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//test//EN\r\n"
            f"BEGIN:VTIMEZONE\r\nTZID:{tzid}\r\n"
            "BEGIN:STANDARD\r\nDTSTART:19701025T030000\r\n"
            "TZOFFSETFROM:+0200\r\nTZOFFSETTO:+0100\r\nEND:STANDARD\r\n"
            "END:VTIMEZONE\r\n"
            f"BEGIN:VEVENT\r\nUID:{uid}\r\nDTSTAMP:20260913T141843Z\r\n"
            f"DTSTART;TZID={tzid}:20261102T100000\r\nSUMMARY:{uid}\r\nEND:VEVENT\r\n"
            "END:VCALENDAR\r\n"
        )

    def test_distinct_timezones_are_all_kept(self) -> None:
        from caldav.response import _merge_calendar_data

        merged = _merge_calendar_data(
            self._with_timezone("Europe/Oslo", "a"),
            self._with_timezone("America/New_York", "b"),
        )
        tzids = sorted(
            str(tz["TZID"]) for tz in icalendar.Calendar.from_ical(merged).walk("VTIMEZONE")
        )
        assert tzids == ["America/New_York", "Europe/Oslo"]

    def test_repeated_timezone_is_not_duplicated(self) -> None:
        from caldav.response import _merge_calendar_data

        merged = _merge_calendar_data(
            self._with_timezone("Europe/Oslo", "a"),
            self._with_timezone("Europe/Oslo", "b"),
        )
        cal = icalendar.Calendar.from_ical(merged)
        assert len(cal.walk("VTIMEZONE")) == 1
        assert len(cal.walk("VEVENT")) == 2


class TestPropstatStatusValidation:
    """Gate finding F7: a failing propstat status must raise, not vanish.

    Deduplicating the propstat loops dropped the per-propstat
    ``validate_status()`` call, so a ``500``/``403``/``507`` propstat yielded
    a silently-empty value instead of a ``ResponseError`` -- and the calendar
    was then dropped from ``get_calendars()`` with only a log line.
    ``_validate_status`` raises unconditionally; it is not an assert, so
    ``python -O`` does not disable it either.
    """

    XML = """
<multistatus xmlns="DAV:">
  <response>
    <href>/dav/calendars/user/broken/</href>
    <propstat>
      <prop><displayname/></prop>
      <status>HTTP/1.1 500 Internal Server Error</status>
    </propstat>
  </response>
</multistatus>
"""

    def test_server_error_propstat_raises(self):
        with pytest.raises(error.ResponseError) as excinfo:
            MockedDAVResponse(self.XML).expand_simple_props(props=[dav.DisplayName()])
        assert excinfo.value.status == 500

    def test_insufficient_storage_propstat_raises(self):
        xml = self.XML.replace("500 Internal Server Error", "507 Insufficient Storage")
        with pytest.raises(error.ResponseError) as excinfo:
            MockedDAVResponse(xml).expand_simple_props(props=[dav.DisplayName()])
        assert excinfo.value.status == 507

    def test_404_propstat_is_still_a_missing_property(self):
        """The 404 quirk must survive: a 404 propstat means "not set here",
        not "the request failed"."""
        xml = self.XML.replace("500 Internal Server Error", "404 Not Found")
        result = MockedDAVResponse(xml).expand_simple_props(props=[dav.DisplayName()])
        assert result == {"/dav/calendars/user/broken/": {"{DAV:}displayname": None}}

    def test_a_404_without_a_reason_phrase_is_a_404(self):
        """Bedework 5 answers a calendar-multiget naming a missing href with a
        bare "HTTP/1.1 404": no reason phrase, nor the space RFC 9112 section
        4 keeps before an empty one."""
        xml = self.XML.replace("500 Internal Server Error", "404")
        result = MockedDAVResponse(xml).expand_simple_props(props=[dav.DisplayName()])
        assert result == {"/dav/calendars/user/broken/": {"{DAV:}displayname": None}}
        gone = """
<multistatus xmlns="DAV:">
  <response>
    <href>/dav/calendars/user/cal/missing.ics</href>
    <status>HTTP/1.1 404</status>
  </response>
</multistatus>
"""
        [result] = MockedDAVResponse(gone).parse_propfind()
        assert result.status == 404

    def test_a_multiget_of_a_missing_object_answered_without_a_reason_phrase(self):
        """The Bedework 5 case: multiget(raise_notfound=True) reports it missing."""
        gone = """
<multistatus xmlns="DAV:">
  <response>
    <href>/calendar/bedework/missing.ics</href>
    <status>HTTP/1.1 404</status>
  </response>
</multistatus>
"""
        calendar = Calendar(MockedDAVClient(gone), url="/calendar/bedework/")
        with pytest.raises(error.NotFoundError):
            calendar.multiget([URL("/calendar/bedework/missing.ics")], raise_notfound=True)

    def test_a_failure_without_a_reason_phrase_still_raises(self):
        xml = self.XML.replace("500 Internal Server Error", "500")
        with pytest.raises(error.ResponseError) as excinfo:
            MockedDAVResponse(xml).expand_simple_props(props=[dav.DisplayName()])
        assert excinfo.value.status == 500

    @pytest.mark.parametrize(
        "status", ["500 Internal Server Error", "HTTP/1.1 Internal Server Error"]
    )
    def test_unparseable_status_line_leaves_status_unset(self, status):
        """A status line the client cannot read is no evidence of a code:
        ``status`` stays None rather than claiming 200."""
        xml = self.XML.replace("HTTP/1.1 500 Internal Server Error", status)
        with pytest.raises(error.ResponseError) as excinfo:
            MockedDAVResponse(xml).expand_simple_props(props=[dav.DisplayName()])
        assert excinfo.value.status is None


class TestAsyncDAVClientCredentialPairing:
    """Gate finding F6, async twin: same field-by-field merge, same result."""

    def test_explicit_username_does_not_borrow_url_password(self):
        from caldav.async_davclient import AsyncDAVClient

        client = AsyncDAVClient(
            url="https://bob:hunter2@cal.example.com/dav/",
            username="alice",
        )
        assert client.username == "alice"
        assert client.password is None

    def test_explicit_password_still_pairs_with_the_url_username(self):
        from caldav.async_davclient import AsyncDAVClient

        client = AsyncDAVClient(
            url="https://bob:hunter2@cal.example.com/dav/",
            password="s3cret",
        )
        assert client.username == "bob"
        assert client.password == "s3cret"


class TestWarnUnreadableDisplayName:
    """The shared helper backing the sync/async name-matching loops.

    Warn unless we positively know the server can't read DAV:displayname via
    PROPFIND (propfind.displayname non-supported); warn when the feature is
    supported or when there is no feature matrix to consult.
    """

    @staticmethod
    def _client(features):
        client = mock.MagicMock()
        client.features = features
        return client

    def test_warns_when_feature_supported(self, caplog):
        from caldav.base_client import _warn_unreadable_display_name
        from caldav.compatibility_hints import FeatureSet

        cal = mock.MagicMock()
        cal.url = "http://cal.example.com/cal/"
        with caplog.at_level("WARNING", logger="caldav"):
            _warn_unreadable_display_name(
                self._client(FeatureSet()), cal, "Work", Exception("boom")
            )
        assert any("Could not read display name" in r.message for r in caplog.records)

    def test_silent_when_feature_unsupported(self, caplog):
        from caldav.base_client import _warn_unreadable_display_name
        from caldav.compatibility_hints import FeatureSet

        features = FeatureSet({"propfind.displayname": {"support": "unsupported"}})
        with caplog.at_level("WARNING", logger="caldav"):
            _warn_unreadable_display_name(
                self._client(features), mock.MagicMock(), "Work", Exception("boom")
            )
        assert not caplog.records

    def test_silent_when_parent_propfind_unsupported(self, caplog):
        from caldav.base_client import _warn_unreadable_display_name
        from caldav.compatibility_hints import FeatureSet

        # propfind.displayname falls back to the propfind parent when not probed
        features = FeatureSet({"propfind": {"support": "unsupported"}})
        with caplog.at_level("WARNING", logger="caldav"):
            _warn_unreadable_display_name(
                self._client(features), mock.MagicMock(), "Work", Exception("boom")
            )
        assert not caplog.records

    def test_warns_when_no_feature_matrix(self, caplog):
        from caldav.base_client import _warn_unreadable_display_name

        client = mock.MagicMock()
        client.features = None
        with caplog.at_level("WARNING", logger="caldav"):
            _warn_unreadable_display_name(client, mock.MagicMock(), "Work", Exception("boom"))
        assert any("Could not read display name" in r.message for r in caplog.records)


class TestRecurringCompleteHelpers:
    """Pure (no-I/O) unit tests for the recurring-task completion helpers.

    These exercise the icalendar-mutation logic shared by the sync and async
    ``complete()`` paths without touching a server.
    """

    def _make_todo(self, data: str = todo6) -> Todo:
        client = MockedDAVClient("")
        cal_url = "https://somwhere.in.the.universe.example/some/caldav/root/cal/"
        calendar = Calendar(client, url=cal_url)
        return Todo(client, data=data, parent=calendar, url=cal_url + "t.ics")

    def test_prepare_thisandfuture_advances_series(self) -> None:
        todo = self._make_todo()
        before = len(todo.icalendar_instance.subcomponents)
        todo._prepare_recurring_thisandfuture(datetime(2026, 6, 14, tzinfo=timezone.utc))
        subs = todo.icalendar_instance.subcomponents
        ## a completed recurrence + a new THISANDFUTURE instance were added
        assert len(subs) == before + 2
        last = subs[-1]
        assert last["RECURRENCE-ID"].params.get("RANGE") == "THISANDFUTURE"
        ## one of the recurrences is now marked COMPLETED
        assert any(str(s.get("STATUS")) == "COMPLETED" for s in subs)

    def test_build_safe_completed_returns_completed_copy(self) -> None:
        todo = self._make_todo()
        orig_dtstart = todo.icalendar_component["DTSTART"].dt
        completed = todo._build_recurring_safe_completed(datetime(2026, 6, 14, tzinfo=timezone.utc))
        assert completed is not None
        ## the standalone copy is completed and no longer recurring
        assert str(completed.icalendar_component["STATUS"]) == "COMPLETED"
        assert "RRULE" not in completed.icalendar_component
        ## the master task advanced to its next occurrence and stays recurring
        assert todo.icalendar_component["DTSTART"].dt > orig_dtstart
        assert "RRULE" in todo.icalendar_component

    def test_build_safe_completed_none_when_count_one(self) -> None:
        ## A recurring task with COUNT=1 is not really recurring
        todo = self._make_todo()
        todo.icalendar_component["RRULE"]["COUNT"] = [1]
        assert (
            todo._build_recurring_safe_completed(datetime(2026, 6, 14, tzinfo=timezone.utc)) is None
        )

    def test_build_safe_completed_none_leaves_count_alone(self) -> None:
        ## No next occurrence (here an RRULE carrying both COUNT and UNTIL,
        ## invalid but seen in the wild): the caller falls back to a plain
        ## completion, which must not save a COUNT lowered on the way.
        todo = self._make_todo(
            todo6.replace("RRULE:FREQ=YEARLY", "RRULE:FREQ=YEARLY;COUNT=3;UNTIL=19950101T000000Z")
        )
        assert (
            todo._build_recurring_safe_completed(datetime(2026, 6, 14, tzinfo=timezone.utc)) is None
        )
        assert todo.icalendar_component["RRULE"]["COUNT"] == [3]

    def test_build_safe_completed_count_one_skips_next(self) -> None:
        ## COUNT=1 is the last occurrence: return None before looking for a
        ## next one, so inputs _next() cannot handle (here an all-day
        ## DTSTART with BYDAY) still fall back to a plain completion.
        data = todo6.replace("DTSTART:19920415T133000Z", "DTSTART;VALUE=DATE:19920414").replace(
            "DUE:19920516T045959Z\n", ""
        )
        data = data.replace("RRULE:FREQ=YEARLY", "RRULE:FREQ=WEEKLY;COUNT=1;BYDAY=TU")
        todo = self._make_todo(data)
        assert (
            todo._build_recurring_safe_completed(datetime(2026, 6, 14, tzinfo=timezone.utc)) is None
        )
        assert todo.icalendar_component["RRULE"]["COUNT"] == [1]

    ## Issue https://github.com/python-caldav/caldav/issues/782: a
    ## fixed-time task (BY* in the RRULE) done before its DTSTART
    EARLY = todo6.replace("RRULE:FREQ=YEARLY", "RRULE:FREQ=YEARLY;BYMONTH=4,9")

    def test_next_fixed_time_completed_early(self) -> None:
        todo = self._make_todo(self.EARLY)
        ## done two days before the 1992-04-15 13:30 occurrence
        early = datetime(1992, 4, 13, 10, tzinfo=timezone.utc)
        assert todo._next(early) == datetime(1992, 9, 15, 13, 30, tzinfo=timezone.utc)
        ## done after DTSTART: unchanged
        late = datetime(1992, 4, 16, 10, tzinfo=timezone.utc)
        assert todo._next(late) == datetime(1992, 9, 15, 13, 30, tzinfo=timezone.utc)

    def test_next_floating_fixed_time_completed_early(self) -> None:
        """A floating DTSTART is taken as local time before the comparison."""
        todo = self._make_todo(
            self.EARLY.replace("DTSTART:19920415T133000Z", "DTSTART:19920415T133000").replace(
                "DUE:19920516T045959Z", "DUE:19920516T045959"
            )
        )
        dtstart = datetime(1992, 4, 15, 13, 30).astimezone(timezone.utc)
        assert todo._next(dtstart - timedelta(days=2)) == datetime(1992, 9, 15, 13, 30).astimezone(
            timezone.utc
        )

    def test_safe_completion_completed_early_advances(self) -> None:
        todo = self._make_todo(self.EARLY)
        completed = todo._build_recurring_safe_completed(
            datetime(1992, 4, 13, 10, tzinfo=timezone.utc)
        )
        assert completed is not None
        assert todo.icalendar_component["DTSTART"].dt == datetime(
            1992, 9, 15, 13, 30, tzinfo=timezone.utc
        )

    def test_thisandfuture_completed_early_advances(self) -> None:
        todo = self._make_todo(self.EARLY)
        todo._prepare_recurring_thisandfuture(datetime(1992, 4, 13, 10, tzinfo=timezone.utc))
        thisandfuture = todo.icalendar_instance.subcomponents[-1]
        nxt = datetime(1992, 9, 15, 13, 30, tzinfo=timezone.utc)
        assert thisandfuture["RECURRENCE-ID"].dt == nxt
        assert thisandfuture["DTSTART"].dt == nxt

    _prague_vtimezone = (
        "BEGIN:VTIMEZONE\nTZID:Europe/Prague\n"
        "BEGIN:STANDARD\nDTSTART:19701025T030000\n"
        "RRULE:FREQ=YEARLY;BYMONTH=10;BYDAY=-1SU\n"
        "TZOFFSETFROM:+0200\nTZOFFSETTO:+0100\n"
        "END:STANDARD\n"
        "BEGIN:DAYLIGHT\nDTSTART:19700329T020000\n"
        "RRULE:FREQ=YEARLY;BYMONTH=3;BYDAY=-1SU\n"
        "TZOFFSETFROM:+0100\nTZOFFSETTO:+0200\n"
        "END:DAYLIGHT\nEND:VTIMEZONE\n"
    )

    @staticmethod
    def _prague_vtodo(day: int, extra: str) -> str:
        return (
            "BEGIN:VTODO\nUID:vtimezone-thisandfuture@example.com\n"
            "DTSTAMP:20261101T000000Z\n"
            f"DTSTART;TZID=Europe/Prague:202611{day:02}T090000\n"
            f"DUE;TZID=Europe/Prague:202611{day:02}T100000\n"
            f"{extra}SUMMARY:Weekly chore\nEND:VTODO\n"
        )

    def _prague_todo(self, vtodos: str, vtimezone_first: bool = True) -> Todo:
        body = (
            self._prague_vtimezone + vtodos if vtimezone_first else vtodos + self._prague_vtimezone
        )
        return self._make_todo(
            "BEGIN:VCALENDAR\nVERSION:2.0\nPRODID:-//test//EN\n" + body + "END:VCALENDAR\n"
        )

    @pytest.mark.parametrize("vtimezone_first", [True, False])
    def test_prepare_thisandfuture_leaves_vtimezone_alone(self, vtimezone_first: bool) -> None:
        todo = self._prague_todo(self._prague_vtodo(2, "RRULE:FREQ=WEEKLY\n"), vtimezone_first)
        before = todo.icalendar_instance.walk("VTIMEZONE")[0].to_ical()

        todo._prepare_recurring_thisandfuture(datetime(2026, 11, 3, 12, tzinfo=timezone.utc))

        assert [tz.to_ical() for tz in todo.icalendar_instance.walk("VTIMEZONE")] == [before]
        master, completed, thisandfuture = todo.icalendar_instance.walk("VTODO")
        assert "RRULE" in master
        assert str(master["STATUS"]) == "NEEDS-ACTION"
        assert str(completed["STATUS"]) == "COMPLETED"
        assert completed["RECURRENCE-ID"].dt == master["DTSTART"].dt
        assert thisandfuture["RECURRENCE-ID"].params["RANGE"] == "THISANDFUTURE"

    def test_prepare_thisandfuture_completes_the_counted_series_not_the_vtimezone(self) -> None:
        todo = self._prague_todo(self._prague_vtodo(2, "RRULE:FREQ=WEEKLY;COUNT=2\n"))
        before = todo.icalendar_instance.walk("VTIMEZONE")[0].to_ical()

        todo._prepare_recurring_thisandfuture(datetime(2026, 11, 3, 12, tzinfo=timezone.utc))
        todo._prepare_recurring_thisandfuture(datetime(2026, 11, 10, 12, tzinfo=timezone.utc))

        assert [tz.to_ical() for tz in todo.icalendar_instance.walk("VTIMEZONE")] == [before]
        assert [str(t["STATUS"]) for t in todo.icalendar_instance.walk("VTODO")] == [
            "COMPLETED"
        ] * 3

    def test_prepare_thisandfuture_continues_a_series_with_the_vtimezone_last(self) -> None:
        todo = self._prague_todo(
            self._prague_vtodo(2, "RRULE:FREQ=WEEKLY\nSTATUS:NEEDS-ACTION\n")
            + self._prague_vtodo(
                2,
                "RECURRENCE-ID;TZID=Europe/Prague:20261102T090000\n"
                "STATUS:COMPLETED\nCOMPLETED:20261103T120000Z\n",
            )
            + self._prague_vtodo(
                9, "RECURRENCE-ID;RANGE=THISANDFUTURE;TZID=Europe/Prague:20261109T090000\n"
            ),
            vtimezone_first=False,
        )
        before = todo.icalendar_instance.walk("VTIMEZONE")[0].to_ical()

        todo._prepare_recurring_thisandfuture(datetime(2026, 11, 10, 12, tzinfo=timezone.utc))

        assert [tz.to_ical() for tz in todo.icalendar_instance.walk("VTIMEZONE")] == [before]
        *_, completed, thisandfuture = todo.icalendar_instance.walk("VTODO")
        assert str(completed["STATUS"]) == "COMPLETED"
        assert "RANGE" not in completed["RECURRENCE-ID"].params
        assert thisandfuture["RECURRENCE-ID"].params["RANGE"] == "THISANDFUTURE"

    def test_safe_completion_issues_two_puts(self, monkeypatch: Any) -> None:
        """The standalone completed copy must not be PUT twice.

        The old async twin had drifted into saving the completed copy once
        as still-pending and again as completed (3 PUTs total for the
        operation).  Completing in memory first means one PUT per object.
        """
        saves: list[Todo] = []

        def fake_save(self: Todo, *a: Any, **k: Any) -> Todo:
            saves.append(self)
            return self

        monkeypatch.setattr(Todo, "save", fake_save)
        todo = self._make_todo()
        todo._complete_recurring_safe(datetime(2026, 6, 14, tzinfo=timezone.utc))
        ## one PUT for the standalone completed copy, one for the advanced master
        assert len(saves) == 2

    _counted_todo = todo6.replace("RRULE:FREQ=YEARLY", "SEQUENCE:2\nRRULE:FREQ=YEARLY;COUNT=5")

    def _make_counted_todo(self) -> Todo:
        return self._make_todo(self._counted_todo)

    @staticmethod
    def _recurrence_state(todo: Todo) -> tuple:
        """What the "safe" completion advances in the master."""
        component = todo.icalendar_component
        return (
            component["DTSTART"].dt,
            list(component["RRULE"]["COUNT"]),
            component.get("SEQUENCE"),
        )

    @pytest.mark.parametrize("delete_fails", [False, True])
    def test_safe_completion_refused_master_deletes_copy(
        self, monkeypatch: Any, delete_fails: bool
    ) -> None:
        """A refused master must not leave the completed copy behind, nor
        the master advanced in memory, and a failing delete must not hide
        the refusal.  https://github.com/python-caldav/caldav/issues/765
        """
        todo = self._make_counted_todo()
        state = self._recurrence_state(todo)
        saves: list[Todo] = []
        deletes: list[Todo] = []

        def fake_save(self: Todo, *a: Any, **k: Any) -> Todo:
            saves.append(self)
            if self is todo:
                raise error.ScheduleTagMismatchError()
            return self

        def fake_delete(self: Todo, *a: Any, **k: Any) -> None:
            deletes.append(self)
            if delete_fails:
                raise ConnectionError()

        monkeypatch.setattr(Todo, "save", fake_save)
        monkeypatch.setattr(Todo, "delete", fake_delete)
        with pytest.raises(error.ScheduleTagMismatchError):
            todo._complete_recurring_safe(datetime(2026, 6, 14, tzinfo=timezone.utc))
        assert saves[1] is todo
        assert deletes == [saves[0]]
        assert self._recurrence_state(todo) == state

    @pytest.mark.parametrize("delete_fails", [False, True])
    def test_async_safe_completion_refused_master_deletes_copy(
        self, monkeypatch: Any, delete_fails: bool
    ) -> None:
        """Async twin of test_safe_completion_refused_master_deletes_copy."""
        import asyncio

        todo = self._make_counted_todo()
        state = self._recurrence_state(todo)
        saves: list[Todo] = []
        deletes: list[Todo] = []

        async def fake_save(self: Todo, *a: Any, **k: Any) -> Todo:
            saves.append(self)
            if self is todo:
                raise error.ETagMismatchError()
            return self

        async def fake_delete(self: Todo, *a: Any, **k: Any) -> None:
            deletes.append(self)
            if delete_fails:
                raise ConnectionError()

        monkeypatch.setattr(Todo, "save", fake_save)
        monkeypatch.setattr(Todo, "delete", fake_delete)
        with pytest.raises(error.ETagMismatchError):
            asyncio.run(
                todo._async_complete_recurring_safe(datetime(2026, 6, 14, tzinfo=timezone.utc))
            )
        assert saves[1] is todo
        assert deletes == [saves[0]]
        assert self._recurrence_state(todo) == state

    def test_safe_completion_refused_copy_resets_master(self, monkeypatch: Any) -> None:
        """If the completed copy cannot be saved, the master was not sent
        yet and is reset in memory."""
        todo = self._make_counted_todo()
        state = self._recurrence_state(todo)

        def fake_save(self: Todo, *a: Any, **k: Any) -> Todo:
            raise error.PutError()

        monkeypatch.setattr(Todo, "save", fake_save)
        with pytest.raises(error.PutError):
            todo._complete_recurring_safe(datetime(2026, 6, 14, tzinfo=timezone.utc))
        assert self._recurrence_state(todo) == state

    def test_async_safe_completion_refused_copy_resets_master(self, monkeypatch: Any) -> None:
        """Async twin of test_safe_completion_refused_copy_resets_master."""
        import asyncio

        todo = self._make_counted_todo()
        state = self._recurrence_state(todo)

        async def fake_save(self: Todo, *a: Any, **k: Any) -> Todo:
            raise error.PutError()

        monkeypatch.setattr(Todo, "save", fake_save)
        with pytest.raises(error.PutError):
            asyncio.run(
                todo._async_complete_recurring_safe(datetime(2026, 6, 14, tzinfo=timezone.utc))
            )
        assert self._recurrence_state(todo) == state

    @pytest.mark.parametrize(
        "failure,copy_deleted",
        [
            ## Refusals: the master was not stored
            (error.PutError(status=403), True),
            (error.RateLimitError(status=429), True),
            (error.RateLimitError(status=503), True),
            ## The master may have been stored, so the copy is kept
            (error.PutError(status=500), False),
            (ConnectionError(), False),
        ],
    )
    def test_safe_completion_master_failure(
        self, monkeypatch: Any, failure: Exception, copy_deleted: bool
    ) -> None:
        """The copy goes only if the server refused the master, while the
        master is reset whatever the failure, so that a retry on the same
        object does not skip an occurrence."""
        todo = self._make_counted_todo()
        state = self._recurrence_state(todo)
        saves: list[Todo] = []
        deletes: list[Todo] = []

        def fake_save(self: Todo, *a: Any, **k: Any) -> Todo:
            saves.append(self)
            if self is todo:
                raise failure
            return self

        monkeypatch.setattr(Todo, "save", fake_save)
        monkeypatch.setattr(Todo, "delete", lambda self, *a, **k: deletes.append(self))
        with pytest.raises(type(failure)):
            todo._complete_recurring_safe(datetime(2026, 6, 14, tzinfo=timezone.utc))
        assert deletes == ([saves[0]] if copy_deleted else [])
        assert self._recurrence_state(todo) == state

    @pytest.mark.parametrize(
        "failure,copy_deleted",
        [
            (error.PutError(status=403), True),
            (error.RateLimitError(status=429), True),
            (error.RateLimitError(status=503), True),
            (error.PutError(status=500), False),
            (ConnectionError(), False),
        ],
    )
    def test_async_safe_completion_master_failure(
        self, monkeypatch: Any, failure: Exception, copy_deleted: bool
    ) -> None:
        """Async twin of test_safe_completion_master_failure."""
        import asyncio

        todo = self._make_counted_todo()
        state = self._recurrence_state(todo)
        saves: list[Todo] = []
        deletes: list[Todo] = []

        async def fake_save(self: Todo, *a: Any, **k: Any) -> Todo:
            saves.append(self)
            if self is todo:
                raise failure
            return self

        async def fake_delete(self: Todo, *a: Any, **k: Any) -> None:
            deletes.append(self)

        monkeypatch.setattr(Todo, "save", fake_save)
        monkeypatch.setattr(Todo, "delete", fake_delete)
        with pytest.raises(type(failure)):
            asyncio.run(
                todo._async_complete_recurring_safe(datetime(2026, 6, 14, tzinfo=timezone.utc))
            )
        assert deletes == ([saves[0]] if copy_deleted else [])
        assert self._recurrence_state(todo) == state

    @staticmethod
    def _answer(status: int) -> DAVResponse:
        resp = mock.MagicMock()
        resp.status_code = status
        resp.reason = "whatever"
        resp.headers = {}
        resp.content = b""
        return DAVResponse(resp)

    @pytest.mark.parametrize(
        "master_answers,copy_deleted",
        [
            ([412], True),
            ([403], True),
            ## A server failure must not be hidden by a retry refusal.
            ([500, 500], False),
            ([500, 412], False),
            ([500, 403], False),
        ],
    )
    def test_safe_completion_master_answer(
        self, master_answers: list[int], copy_deleted: bool
    ) -> None:
        """As test_safe_completion_master_failure, but through the real
        save(), to see the status of the answer reach the decision."""
        todo = self._make_counted_todo()
        state = self._recurrence_state(todo)
        requests: list[tuple[str, str]] = []
        answers = iter(master_answers)

        def fake_request(url: Any, method: str = "GET", *a: Any, **k: Any) -> DAVResponse:
            requests.append((method, str(url)))
            if str(url) == str(todo.url):
                return self._answer(next(answers, master_answers[-1]))
            return self._answer(204 if method == "DELETE" else 201)

        todo.client.request = fake_request
        with pytest.raises(error.DAVError):
            todo._complete_recurring_safe(datetime(2026, 6, 14, tzinfo=timezone.utc))
        copy_url = requests[0][1]
        assert copy_url != str(todo.url)
        assert (("DELETE", copy_url) in requests) == copy_deleted
        assert self._recurrence_state(todo) == state
        assert state[2] == 2

    def test_async_safe_completion_master_answer(self) -> None:
        """Async twin of test_safe_completion_master_answer, for the 5xx."""
        import asyncio

        from caldav.async_davclient import AsyncDAVClient

        client = AsyncDAVClient(url="https://somwhere.in.the.universe.example/some/caldav/root")
        cal_url = "https://somwhere.in.the.universe.example/some/caldav/root/cal/"
        todo = Todo(
            client,
            data=self._counted_todo,
            parent=Calendar(client, url=cal_url),
            url=cal_url + "t.ics",
        )
        state = self._recurrence_state(todo)
        requests: list[str] = []

        async def fake_put(url: Any, *a: Any, **k: Any) -> DAVResponse:
            requests.append(str(url))
            return self._answer(500 if str(url) == str(todo.url) else 201)

        async def fake_delete(url: Any, *a: Any, **k: Any) -> DAVResponse:
            raise AssertionError("the completed copy has to stay after a 5xx")

        client.put = fake_put
        client.delete = fake_delete
        with pytest.raises(error.PutError):
            asyncio.run(
                todo._async_complete_recurring_safe(datetime(2026, 6, 14, tzinfo=timezone.utc))
            )
        assert str(todo.url) in requests
        assert self._recurrence_state(todo) == state

    def test_safe_completion_failing_build_resets_master(self, monkeypatch: Any) -> None:
        """COUNT is lowered before the completed copy is made."""
        todo = self._make_counted_todo()
        state = self._recurrence_state(todo)
        monkeypatch.setattr(Todo, "copy", mock.Mock(side_effect=ValueError()))
        with pytest.raises(ValueError):
            todo._complete_recurring_safe(datetime(2026, 6, 14, tzinfo=timezone.utc))
        assert self._recurrence_state(todo) == state

    def test_async_safe_completion_failing_build_resets_master(self, monkeypatch: Any) -> None:
        """Async twin of test_safe_completion_failing_build_resets_master."""
        import asyncio

        todo = self._make_counted_todo()
        state = self._recurrence_state(todo)
        monkeypatch.setattr(Todo, "copy", mock.Mock(side_effect=ValueError()))
        with pytest.raises(ValueError):
            asyncio.run(
                todo._async_complete_recurring_safe(datetime(2026, 6, 14, tzinfo=timezone.utc))
            )
        assert self._recurrence_state(todo) == state

    def test_safe_completion_failing_fallback_resets_master(self, monkeypatch: Any) -> None:
        """COUNT=1 falls back to a plain completion, whose save may fail."""
        todo = self._make_todo(todo6.replace("FREQ=YEARLY", "FREQ=YEARLY;COUNT=1"))

        def fake_save(self: Todo, *a: Any, **k: Any) -> Todo:
            raise error.PutError()

        monkeypatch.setattr(Todo, "save", fake_save)
        with pytest.raises(error.PutError):
            todo._complete_recurring_safe(datetime(2026, 6, 14, tzinfo=timezone.utc))
        assert todo.icalendar_component.get("STATUS") is None

    def test_safe_completion_count_one_keeps_timestamp(self, monkeypatch: Any) -> None:
        """When the "safe" mode falls back to a plain completion (COUNT=1),
        the caller's completion_timestamp must be kept, not replaced by now."""
        monkeypatch.setattr(Todo, "save", lambda self, *a, **k: self)
        todo = self._make_todo()
        todo.icalendar_component["RRULE"]["COUNT"] = [1]
        ts = datetime(2026, 6, 14, tzinfo=timezone.utc)
        todo.complete(completion_timestamp=ts, handle_rrule=True, rrule_mode="safe")
        assert todo.icalendar_component["COMPLETED"].dt == ts

    def test_async_safe_completion_count_one_keeps_timestamp(self, monkeypatch: Any) -> None:
        """Async twin of test_safe_completion_count_one_keeps_timestamp."""
        import asyncio

        async def fake_save(self: Todo, *a: Any, **k: Any) -> Todo:
            return self

        monkeypatch.setattr(Todo, "save", fake_save)
        todo = self._make_todo()
        todo.icalendar_component["RRULE"]["COUNT"] = [1]
        ts = datetime(2026, 6, 14, tzinfo=timezone.utc)
        asyncio.run(todo._async_complete(ts, handle_rrule=True, rrule_mode="safe"))
        assert todo.icalendar_component["COMPLETED"].dt == ts


class TestAdoptCanonicalUrl:
    """Gate finding F4: after creating a calendar on a server where
    ``create-calendar.stable-url`` is unsupported, the canonical URL is
    discovered by display name.  When two calendars share that name the
    docstring promises the requested URL is kept -- adopting one of them at
    random can re-point a freshly created calendar at a *pre-existing*
    unrelated calendar, so every later ``add_event()``, ``search()`` and
    ``delete()`` would hit the wrong calendar and the new one would be
    orphaned."""

    REQUESTED = "https://cal.example.com/dav/requested-id/"

    def _make_calendar(self, *relocated_urls: str) -> Calendar:
        client = mock.Mock(spec=DAVClient)
        client.url = URL("https://cal.example.com/")
        calendar = Calendar(client=client, url=self.REQUESTED)

        others = []
        for url in relocated_urls:
            other = mock.Mock()
            other.url = URL(url)
            other.get_display_name.return_value = "My Calendar"
            other.get_display_name.side_effect = None
            others.append(other)

        parent = mock.Mock()
        parent.calendars.return_value = others
        calendar.parent = parent
        return calendar

    def test_single_match_is_adopted(self) -> None:
        calendar = self._make_calendar("https://cal.example.com/dav/canonical/")
        calendar._adopt_canonical_url("My Calendar")
        assert str(calendar.url) == "https://cal.example.com/dav/canonical/"

    def test_ambiguous_name_keeps_requested_url(self) -> None:
        calendar = self._make_calendar(
            "https://cal.example.com/dav/canonical/",
            "https://cal.example.com/dav/some-old-calendar/",
        )
        calendar._adopt_canonical_url("My Calendar")
        assert str(calendar.url) == self.REQUESTED

    def _make_async_calendar(self, *relocated_urls: str) -> Calendar:
        calendar = self._make_calendar(*relocated_urls)
        others = calendar.parent.calendars.return_value
        for other in others:
            other.get_display_name = mock.AsyncMock(return_value="My Calendar")
        calendar.parent.calendars = mock.AsyncMock(return_value=others)
        return calendar

    def test_async_single_match_is_adopted(self) -> None:
        import asyncio

        calendar = self._make_async_calendar("https://cal.example.com/dav/canonical/")
        asyncio.run(calendar._async_adopt_canonical_url("My Calendar"))
        assert str(calendar.url) == "https://cal.example.com/dav/canonical/"

    def test_async_ambiguous_name_keeps_requested_url(self) -> None:
        import asyncio

        calendar = self._make_async_calendar(
            "https://cal.example.com/dav/canonical/",
            "https://cal.example.com/dav/some-old-calendar/",
        )
        asyncio.run(calendar._async_adopt_canonical_url("My Calendar"))
        assert str(calendar.url) == self.REQUESTED


class TestWrappedComponentHasNoCalendarUid:
    """A bare icalendar component handed to caldav is wrapped in a VCALENDAR.
    That wrapper must not carry an RFC 7986 UID of its own: servers that treat
    the calendar-level UID as the identity of the calendar object resource
    (Stalwart does) will see a randomly generated new UID on every save and
    reject the PUT with 412 no-uid-conflict."""

    def test_setting_a_bare_component_adds_no_calendar_uid(self) -> None:
        ievent = icalendar.Event()
        ievent.add("uid", "ctuid1")
        ievent.add("dtstart", datetime(2026, 10, 10, 15, 15))

        event = Event()
        event.icalendar_instance = ievent

        assert "UID" not in event.icalendar_instance
        assert event.icalendar_component["UID"] == "ctuid1"

    def test_two_wraps_yield_identical_data(self) -> None:
        """Saving the same component twice must produce byte-identical data --
        a fresh random calendar-level UID per wrap is what breaks the second
        PUT."""
        ievent = icalendar.Event()
        ievent.add("uid", "ctuid1")
        ievent.add("dtstart", datetime(2026, 10, 10, 15, 15))

        first = Event()
        first.icalendar_instance = ievent
        second = Event()
        second.icalendar_instance = ievent

        assert first.data == second.data


class TestFoldedUid:
    """A long UID may be folded over several lines (RFC 5545 section 3.1), and
    ``.id`` of an object not parsed yet has to unfold it."""

    UID = "040000008200E00074C5B7101A82E00800000000F0A1B2C3D4E5DA01000000000000000010000000AB12CD34EF56"
    URL = "http://cal.example.com/dav/user/mycal/"

    @classmethod
    def _ical(cls, fold: str) -> str:
        if fold == "to_ical":
            ievent = icalendar.Event()
            ievent.add("uid", cls.UID)
            ievent.add("dtstamp", datetime(2026, 1, 1, tzinfo=timezone.utc))
            ievent.add("dtstart", datetime(2026, 1, 2, tzinfo=timezone.utc))
            ievent.add("summary", "Long UID")
            ical = icalendar.Calendar()
            ical.add("prodid", "-//Example//EN")
            ical.add("version", "2.0")
            ical.add_component(ievent)
            return ical.to_ical().decode()
        eol = fold[:-1]
        uid = fold.join((cls.UID[:30], cls.UID[30:70], cls.UID[70:]))
        lines = [
            "BEGIN:VCALENDAR",
            "VERSION:2.0",
            "PRODID:-//Example//EN",
            "BEGIN:VEVENT",
            f"UID:{uid}",
            "DTSTAMP:20260101T000000Z",
            "DTSTART:20260102T000000Z",
            "SUMMARY:Long UID",
            "END:VEVENT",
            "END:VCALENDAR",
        ]
        return eol.join(lines) + eol

    def _calendar(self, ical: str):
        """A fake server with one object, ``ev1.ics``.  Returns the calendar
        and the (method, body) pairs sent."""
        sent = []
        ## keep CR through XML end-of-line normalisation
        multistatus = (
            '<d:multistatus xmlns:d="DAV:" xmlns:cal="urn:ietf:params:xml:ns:caldav">'
            "<d:response><d:href>/dav/user/mycal/ev1.ics</d:href><d:propstat><d:prop>"
            f"<cal:calendar-data>{ical.replace(chr(13), '&#13;')}</cal:calendar-data>"
            "</d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>"
            "</d:multistatus>"
        )

        class FakeServerClient(DAVClient):
            def request(self, url, method="GET", body="", headers=None):
                sent.append((method, body))
                resp = mock.MagicMock()
                resp.headers = {}
                if method == "GET":
                    resp.status_code, resp.reason = 200, "OK"
                    resp.headers = {"Content-Type": "text/calendar"}
                    resp.content = ical.encode()
                elif method == "REPORT":
                    resp.status_code, resp.reason = 207, "Multi-Status"
                    resp.content = multistatus.encode()
                else:
                    resp.status_code, resp.reason = 204, "No Content"
                    resp.content = b""
                return DAVResponse(resp, self)

        client = FakeServerClient(url="http://cal.example.com/dav/")
        return Calendar(client, url=self.URL), sent

    def _loaded(self, ical: str):
        calendar, sent = self._calendar(ical)
        event = Event(url=self.URL + "ev1.ics", parent=calendar).load()
        sent.clear()
        return event, sent

    @pytest.mark.parametrize("fold", ["\r\n ", "\n ", "\r\n\t", "to_ical"])
    def test_cheap_accessor_unfolds(self, fold) -> None:
        from caldav.datastate import RawDataState

        ical = self._ical(fold)
        assert self.UID not in ical
        assert RawDataState(ical).get_uid() == self.UID
        assert Event(data=ical).id == self.UID

    @pytest.mark.parametrize(("kind", "resource"), [("VEVENT", Event), ("VTODO", Todo)])
    @pytest.mark.parametrize("parent_uid", ["UID:parent-1", ""])
    def test_nested_alarm_uid_is_not_the_resource_id(self, kind, resource, parent_uid) -> None:
        ical = (
            f"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:{kind}\r\n"
            "DTSTART:20260101T000000Z\r\nBEGIN:VALARM\r\nUID:alarm-1\r\n"
            "ACTION:DISPLAY\r\nTRIGGER:-PT5M\r\nDESCRIPTION:Reminder\r\nEND:VALARM\r\n"
            + (parent_uid + "\r\n" if parent_uid else "")
            + f"END:{kind}\r\nEND:VCALENDAR\r\n"
        )
        assert resource(data=ical).id == ("parent-1" if parent_uid else None)

    @pytest.mark.parametrize("alarm", ["", "BEGIN:VALARM\r\nUID:alarm-1\r\nEND:VALARM\r\n"])
    def test_unwrapped_event_uid(self, alarm) -> None:
        data = f"BEGIN:VEVENT\r\n{alarm}UID:event-1\r\nEND:VEVENT\r\n"
        assert Event(data=data).id == "event-1"

    def test_timezone_before_resource_uid_needs_no_full_parse(self) -> None:
        from caldav.datastate import RawDataState

        zone = (
            "BEGIN:VTIMEZONE\r\nTZID:Example\r\nBEGIN:STANDARD\r\n"
            "DTSTART:19700101T000000\r\nTZOFFSETFROM:+0100\r\nTZOFFSETTO:+0100\r\n"
            "END:STANDARD\r\nEND:VTIMEZONE\r\n"
        )
        data = self._ical("\r\n ").replace("BEGIN:VEVENT", zone + "BEGIN:VEVENT")
        with mock.patch("caldav.datastate.parse_ical", side_effect=AssertionError):
            assert RawDataState(data).get_uid() == self.UID

    def test_folded_uid_needs_no_full_parse(self) -> None:
        from caldav.datastate import RawDataState

        with mock.patch("caldav.datastate.parse_ical", side_effect=AssertionError):
            assert RawDataState(self._ical("\r\n ")).get_uid() == self.UID

    def test_trailing_space_after_component_name_needs_no_full_parse(self) -> None:
        from caldav.datastate import RawDataState

        data = "BEGIN:VCALENDAR\r\nBEGIN:VEVENT \r\nUID:event-1\r\nEND:VEVENT \r\nEND:VCALENDAR\r\n"
        with mock.patch("caldav.datastate.parse_ical", side_effect=AssertionError):
            assert RawDataState(data).get_uid() == "event-1"

    @pytest.mark.parametrize("first_uid", ["UID;X-P=1:first", "uid:first"])
    def test_earlier_uid_line_is_left_to_the_parser(self, first_uid) -> None:
        """A UID line the cheap regex skips still belongs to the first resource."""
        from caldav.datastate import RawDataState

        data = (
            "BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\n" + first_uid + "\r\nEND:VEVENT\r\n"
            "BEGIN:VEVENT\r\nUID:second\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
        )
        assert RawDataState(data).get_uid() == "first"

    def test_escaped_uid_is_unescaped(self) -> None:
        ical = self._ical("\n ").replace(self.UID[:30], "a\\,b" + self.UID[:30])
        event = Event(data=ical)
        assert event.id == "a,b" + self.UID
        assert event.id == str(event.icalendar_component["UID"])

    @pytest.mark.parametrize("fold", ["\r\n ", "to_ical"])
    def test_search_and_load(self, fold) -> None:
        calendar, _ = self._calendar(self._ical(fold))
        assert [o.id for o in calendar.search(event=True)] == [self.UID]
        assert [o.id for o in calendar.get_events()] == [self.UID]
        assert Event(url=self.URL + "ev1.ics", parent=calendar).load().id == self.UID

    def test_save_no_create_existing(self) -> None:
        event, sent = self._loaded(self._ical("to_ical"))
        event.save(no_create=True)
        assert sent[-1][0] == "PUT"

    def test_save_no_overwrite_existing(self) -> None:
        event, sent = self._loaded(self._ical("to_ical"))
        with pytest.raises(error.ConsistencyError):
            event.save(no_overwrite=True)
        assert "PUT" not in [method for method, _ in sent]

    def test_save_unparsed_keeps_uid(self) -> None:
        """This save() takes the UID from ``.id``."""
        event, sent = self._loaded(self._ical("to_ical"))
        event.save(increase_seqno=False, only_this_recurrence=False)
        [(method, body)] = sent
        assert method == "PUT"
        put = icalendar.Calendar.from_ical(body)
        assert [str(c["UID"]) for c in put.walk("VEVENT")] == [self.UID]

    def test_save_unparsed_keeps_escaped_uid(self) -> None:
        ical = self._ical("\r\n ").replace(self.UID[:30], "a\\,b" + self.UID[:30])
        event, sent = self._loaded(ical)
        event.save(increase_seqno=False, only_this_recurrence=False)
        [(method, body)] = sent
        assert method == "PUT"
        put = icalendar.Calendar.from_ical(body)
        assert [str(c["UID"]) for c in put.walk("VEVENT")] == ["a,b" + self.UID]


class TestMkcalendarMultistatus:
    """A ``207 Multi-Status`` where every status is a success means the
    calendar was created.

    RFC 4791 section 5.3.1 has MKCALENDAR answer ``201 Created`` on success and
    reserves the multistatus for the case where the collection could not be
    created or a property could not be set.  Bedework 5 answers 207
    unconditionally as soon as the request carries properties -- every propstat
    ``200 ok``, the collection created, the display name set.  Insisting on 201
    turned that into a ``MkcalendarError`` for a calendar that was in fact
    there.  A multistatus that reports a real failure must still raise.
    """

    URL = "http://cal.example.com/dav/user/mycal/"

    def _multistatus(self, status: str) -> str:
        return (
            '<multistatus xmlns="DAV:">\n'
            "  <response>\n"
            "    <href>/dav/user/mycal</href>\n"
            "    <propstat>\n"
            "      <prop><displayname/></prop>\n"
            f"      <status>{status}</status>\n"
            "    </propstat>\n"
            "  </response>\n"
            "</multistatus>\n"
        )

    def _save_calendar(self, mocked, status_code: int, content: str) -> Calendar:
        mocked().status_code = status_code
        mocked().reason = "Multi-Status"
        mocked().headers = {"Content-Type": "text/xml"}
        mocked().content = content
        client = DAVClient(url="http://cal.example.com/dav/")
        calendar_set = CalendarSet(client, url="http://cal.example.com/dav/user/")
        calendar = Calendar(client, parent=calendar_set, name="My Calendar", id="mycal")
        return calendar.save()

    @mock.patch("caldav.davclient.requests.Session.request")
    def test_all_ok_multistatus_is_a_created_calendar(self, mocked) -> None:
        calendar = self._save_calendar(mocked, 207, self._multistatus("HTTP/1.1 200 ok"))
        assert str(calendar.url) == self.URL

    @mock.patch("caldav.davclient.requests.Session.request")
    def test_201_is_still_accepted(self, mocked) -> None:
        calendar = self._save_calendar(mocked, 201, "")
        assert str(calendar.url) == self.URL

    @mock.patch("caldav.davclient.requests.Session.request")
    def test_failing_propstat_still_raises(self, mocked) -> None:
        with pytest.raises(error.MkcalendarError):
            self._save_calendar(mocked, 207, self._multistatus("HTTP/1.1 403 Forbidden"))

    @mock.patch("caldav.davclient.requests.Session.request")
    def test_unexpected_status_still_raises(self, mocked) -> None:
        """Only 201 and an all-success 207 mean "created"; the 200 some
        servers might answer with is not a status we have ever accepted."""
        with pytest.raises(error.MkcalendarError):
            self._save_calendar(mocked, 200, "")

    def _statusless_multistatus(self) -> str:
        """Bedework 5's answer to a MKCALENDAR that sets no properties.

        RFC 4918 section 13 requires a ``DAV:response`` to carry either a
        ``DAV:status`` or at least one ``DAV:propstat``; this one carries
        neither, just the href of the collection it created.
        """
        return (
            '<multistatus xmlns="DAV:">\n'
            "  <response>\n"
            "    <href>/dav/user/mycal</href>\n"
            "  </response>\n"
            "</multistatus>\n"
        )

    @mock.patch("caldav.davclient.requests.Session.request")
    def test_statusless_response_is_a_created_calendar(self, mocked) -> None:
        """Nothing in the body says the creation failed, and the collection is
        there afterwards - verified against Bedework 5.0.0, where the same
        request through raw HTTP answers 201."""
        calendar = self._save_calendar(mocked, 207, self._statusless_multistatus())
        assert str(calendar.url) == self.URL

    @mock.patch("caldav.davclient.requests.Session.request")
    def test_empty_multistatus_still_raises(self, mocked) -> None:
        """A multistatus with no response at all reports nothing about any
        collection, so it cannot be read as a success."""
        with pytest.raises(error.MkcalendarError):
            self._save_calendar(mocked, 207, '<multistatus xmlns="DAV:"></multistatus>\n')

    @mock.patch("caldav.davclient.requests.Session.request")
    def test_statusless_response_beside_a_failing_one_still_raises(self, mocked) -> None:
        content = (
            '<multistatus xmlns="DAV:">\n'
            "  <response>\n"
            "    <href>/dav/user/mycal</href>\n"
            "  </response>\n"
            "  <response>\n"
            "    <href>/dav/user/mycal</href>\n"
            "    <propstat>\n"
            "      <prop><displayname/></prop>\n"
            "      <status>HTTP/1.1 403 Forbidden</status>\n"
            "    </propstat>\n"
            "  </response>\n"
            "</multistatus>\n"
        )
        with pytest.raises(error.MkcalendarError):
            self._save_calendar(mocked, 207, content)


def _scripted_response(status: int, davclient=None) -> DAVResponse:
    resp = mock.MagicMock()
    resp.status_code = status
    resp.reason = {
        201: "Created",
        204: "No Content",
        207: "Multi-Status",
        404: "Not Found",
        500: "Internal Server Error",
    }[status]
    resp.headers = {"Content-Type": "text/xml"}
    resp.content = (
        '<multistatus xmlns="DAV:"><response><href>/dav/user/mycal/</href>'
        "<propstat><prop><resourcetype><collection/></resourcetype></prop>"
        "<status>HTTP/1.1 200 OK</status></propstat></response></multistatus>"
        if status == 207
        else ""
    )
    return DAVResponse(resp, davclient)


class TestDelayedCalendarCreation:
    """``synchronous-write.create-calendar`` declared unsupported with a ``delay``: MKCALENDAR
    answers 201 before the collection exists (Infomaniak), so a PUT issued
    right after it 404s.  The library polls the new calendar for up to
    ``delay`` seconds before handing it back."""

    URL = "http://cal.example.com/dav/user/"
    FEATURES = {"synchronous-write.create-calendar": {"support": "unsupported", "delay": 10}}

    def _client(self, propfind_404s: int, features=None, base=DAVClient, missing_status=404):
        methods = []

        def request(url, method="GET", body="", headers=None):
            methods.append(method.upper())
            if method.upper() == "MKCALENDAR":
                return _scripted_response(201)
            if methods.count("PROPFIND") <= propfind_404s:
                return _scripted_response(missing_status)
            return _scripted_response(207)

        from caldav.compatibility_hints import FeatureSet

        client = base(url="http://cal.example.com/dav/")
        client.features = FeatureSet(self.FEATURES if features is None else features)
        return client, request, methods

    def _calendar(self, client) -> Calendar:
        calendar_set = CalendarSet(client, url=self.URL)
        return Calendar(client, parent=calendar_set, id="mycal")

    def test_polls_until_the_calendar_exists(self) -> None:
        client, request, methods = self._client(propfind_404s=2)
        client.request = request
        with mock.patch("caldav.davobject.sleep") as slept:
            self._calendar(client).save()
        assert methods == ["MKCALENDAR", "PROPFIND", "PROPFIND", "PROPFIND"]
        assert slept.call_count == 2

    def test_gives_up_after_the_delay(self) -> None:
        """A calendar that never shows up is not an error here: the next
        request reports the 404 as it always did."""
        client, request, methods = self._client(propfind_404s=1000)
        client.request = request
        with (
            mock.patch("caldav.davobject.sleep"),
            mock.patch("caldav.davobject.monotonic", side_effect=[0, 0, 5, 11]),
        ):
            self._calendar(client).save()
        assert methods == ["MKCALENDAR", "PROPFIND", "PROPFIND", "PROPFIND"]

    def test_inherits_the_synchronous_write_delay(self) -> None:
        client, request, methods = self._client(
            propfind_404s=1, features={"synchronous-write": {"support": "unsupported", "delay": 10}}
        )
        client.request = request
        with mock.patch("caldav.davobject.sleep"):
            self._calendar(client).save()
        assert methods == ["MKCALENDAR", "PROPFIND", "PROPFIND"]

    def test_a_create_calendar_quirk_says_nothing_about_timing(self) -> None:
        """The delay lives under synchronous-write; create-calendar's own
        grade (e.g. mkcol-required) is a different question."""
        client, request, methods = self._client(
            propfind_404s=1000, features={"create-calendar": {"support": "quirk", "delay": 10}}
        )
        client.request = request
        self._calendar(client).save()
        assert methods == ["MKCALENDAR"]

    def test_a_failing_poll_is_logged_not_raised(self, caplog) -> None:
        """The MKCALENDAR succeeded; a read-back answering 500 ends the wait,
        visibly, and does not make the creation look failed."""
        client, request, methods = self._client(propfind_404s=1000, missing_status=500)
        client.request = request
        with caplog.at_level("WARNING", logger="caldav"):
            self._calendar(client).save()
        assert methods == ["MKCALENDAR", "PROPFIND"]
        assert "gave up waiting" in caplog.text

    def test_async_inherits_the_synchronous_write_delay(self) -> None:
        import asyncio

        from caldav.async_davclient import AsyncDAVClient

        client, sync_request, methods = self._client(
            propfind_404s=1,
            features={"synchronous-write": {"support": "unsupported", "delay": 10}},
            base=AsyncDAVClient,
        )

        async def request(*args, **kwargs):
            return sync_request(*args, **kwargs)

        client.request = request

        async def no_sleep(_):
            pass

        with mock.patch("asyncio.sleep", no_sleep):
            asyncio.run(self._calendar(client).save())
        assert methods == ["MKCALENDAR", "PROPFIND", "PROPFIND"]

    def test_quirk_without_behaviour_does_not_raise(self) -> None:
        """A create-calendar quirk without a behaviour once raised KeyError."""
        client, request, methods = self._client(
            propfind_404s=0, features={"create-calendar": {"support": "quirk"}}
        )
        client.request = request
        self._calendar(client).save()
        assert methods == ["MKCALENDAR"]

    def test_async_polls_until_the_calendar_exists(self) -> None:
        import asyncio

        from caldav.async_davclient import AsyncDAVClient

        client, sync_request, methods = self._client(propfind_404s=2, base=AsyncDAVClient)

        async def request(*args, **kwargs):
            return sync_request(*args, **kwargs)

        client.request = request

        async def no_sleep(_):
            pass

        with mock.patch("asyncio.sleep", no_sleep):
            asyncio.run(self._calendar(client).save())
        assert methods == ["MKCALENDAR", "PROPFIND", "PROPFIND", "PROPFIND"]

    def test_async_gives_up_after_the_delay(self) -> None:
        import asyncio

        from caldav.async_davclient import AsyncDAVClient

        client, sync_request, methods = self._client(propfind_404s=1000, base=AsyncDAVClient)

        async def request(*args, **kwargs):
            return sync_request(*args, **kwargs)

        client.request = request

        async def no_sleep(_):
            pass

        with (
            mock.patch("asyncio.sleep", no_sleep),
            mock.patch("caldav.davobject.monotonic", side_effect=[0, 0, 5, 11]),
        ):
            asyncio.run(self._calendar(client).save())
        assert methods == ["MKCALENDAR", "PROPFIND", "PROPFIND", "PROPFIND"]


class TestDelayedCalendarDeletion:
    """``synchronous-write.delete-calendar`` declared unsupported with a ``delay``: DELETE answers
    before the collection is gone (Infomaniak), so a calendar re-created
    under the same id right after it may clash with the old one.  The
    library polls the deleted calendar for up to ``delay`` seconds."""

    URL = "http://cal.example.com/dav/user/"
    FEATURES = {"synchronous-write.delete-calendar": {"support": "unsupported", "delay": 10}}

    def _client(self, propfind_207s: int, features=None, base=DAVClient):
        methods = []

        def request(url, method="GET", body="", headers=None):
            methods.append(method.upper())
            if method.upper() == "DELETE":
                return _scripted_response(204)
            if methods.count("PROPFIND") <= propfind_207s:
                return _scripted_response(207)
            return _scripted_response(404)

        from caldav.compatibility_hints import FeatureSet

        client = base(url="http://cal.example.com/dav/")
        client.features = FeatureSet(self.FEATURES if features is None else features)
        return client, request, methods

    def _calendar(self, client) -> Calendar:
        calendar_set = CalendarSet(client, url=self.URL)
        return Calendar(client, parent=calendar_set, id="mycal", url=self.URL + "mycal/")

    def test_polls_until_the_calendar_is_gone(self) -> None:
        client, request, methods = self._client(propfind_207s=2)
        client.request = request
        with mock.patch("caldav.davobject.sleep") as slept:
            self._calendar(client).delete()
        assert methods == ["DELETE", "PROPFIND", "PROPFIND", "PROPFIND"]
        assert slept.call_count == 2

    def test_gives_up_after_the_delay(self) -> None:
        client, request, methods = self._client(propfind_207s=1000)
        client.request = request
        with (
            mock.patch("caldav.davobject.sleep"),
            mock.patch("caldav.davobject.monotonic", side_effect=[0, 0, 5, 11]),
        ):
            self._calendar(client).delete()
        assert methods == ["DELETE", "PROPFIND", "PROPFIND", "PROPFIND"]

    def test_inherits_the_synchronous_write_delay(self) -> None:
        client, request, methods = self._client(
            propfind_207s=1, features={"synchronous-write": {"support": "unsupported", "delay": 10}}
        )
        client.request = request
        with mock.patch("caldav.davobject.sleep"):
            self._calendar(client).delete()
        assert methods == ["DELETE", "PROPFIND", "PROPFIND"]

    def test_a_delete_calendar_quirk_says_nothing_about_timing(self) -> None:
        client, request, methods = self._client(
            propfind_207s=1000, features={"delete-calendar": {"support": "quirk", "delay": 10}}
        )
        client.request = request
        self._calendar(client).delete()
        assert methods == ["DELETE"]

    def test_async_inherits_the_synchronous_write_delay(self) -> None:
        import asyncio

        from caldav.async_davclient import AsyncDAVClient

        client, sync_request, methods = self._client(
            propfind_207s=1,
            features={"synchronous-write": {"support": "unsupported", "delay": 10}},
            base=AsyncDAVClient,
        )

        async def request(*args, **kwargs):
            return sync_request(*args, **kwargs)

        client.request = request

        async def no_sleep(_):
            pass

        with mock.patch("asyncio.sleep", no_sleep):
            asyncio.run(self._calendar(client).delete())
        assert methods == ["DELETE", "PROPFIND", "PROPFIND"]

    def test_async_polls_until_the_calendar_is_gone(self) -> None:
        import asyncio

        from caldav.async_davclient import AsyncDAVClient

        client, sync_request, methods = self._client(propfind_207s=2, base=AsyncDAVClient)

        async def request(*args, **kwargs):
            return sync_request(*args, **kwargs)

        client.request = request

        async def no_sleep(_):
            pass

        with mock.patch("asyncio.sleep", no_sleep):
            asyncio.run(self._calendar(client).delete())
        assert methods == ["DELETE", "PROPFIND", "PROPFIND", "PROPFIND"]

    def test_async_gives_up_after_the_delay(self) -> None:
        import asyncio

        from caldav.async_davclient import AsyncDAVClient

        client, sync_request, methods = self._client(propfind_207s=1000, base=AsyncDAVClient)

        async def request(*args, **kwargs):
            return sync_request(*args, **kwargs)

        client.request = request

        async def no_sleep(_):
            pass

        with (
            mock.patch("asyncio.sleep", no_sleep),
            mock.patch("caldav.davobject.monotonic", side_effect=[0, 0, 5, 11]),
        ):
            asyncio.run(self._calendar(client).delete())
        assert methods == ["DELETE", "PROPFIND", "PROPFIND", "PROPFIND"]


class TestConditionalWrite:
    """``delete(if_match=...)`` and ``save()`` send a precondition, so a
    resource changed by someone else since it was last seen is not silently
    deleted or overwritten.
    https://github.com/python-caldav/caldav/issues/740
    https://github.com/python-caldav/caldav/issues/762"""

    URL = "http://cal.example.com/dav/user/mycal/"

    @pytest.fixture(params=["sync", "async"])
    def base(self, request):
        if request.param == "sync":
            return DAVClient
        from caldav.async_davclient import AsyncDAVClient

        return AsyncDAVClient

    def _event(self, base, etag='"etag-a"', schedule_tag=None, status=204, data=ev1):
        """``status`` may be a list, answered in turn (the last one repeats)."""
        sent = []
        client = base(url="http://cal.example.com/dav/")
        statuses = list(status) if isinstance(status, list) else [status]

        def request(url, method="GET", body="", headers=None):
            sent.append((method.upper(), {k.lower(): v for k, v in (headers or {}).items()}))
            resp = mock.MagicMock()
            resp.status_code = statuses.pop(0) if len(statuses) > 1 else statuses[0]
            resp.reason = "whatever"
            resp.headers = {}
            resp.content = b""
            return DAVResponse(resp, client)

        if base is DAVClient:
            client.request = request
        else:

            async def async_request(*args, **kwargs):
                return request(*args, **kwargs)

            client.request = async_request
        cal = Calendar(client, url=self.URL)
        event = Event(client, url=self.URL + "ev1.ics", data=data, parent=cal)
        if etag:
            event.props[dav.GetEtag.tag] = etag
        if schedule_tag:
            event.props[cdav.ScheduleTag.tag] = schedule_tag
        return event, sent

    @staticmethod
    def _run(event, **kwargs) -> None:
        import asyncio

        result = event.delete(**kwargs)
        if asyncio.iscoroutine(result):
            asyncio.run(result)

    def test_plain_delete_sends_no_precondition(self, base) -> None:
        event, sent = self._event(base)
        self._run(event)
        assert sent == [("DELETE", {})]

    def test_plain_delete_works_with_one_argument_client_delete(self, base) -> None:
        """Subclasses or wrappers of ``client.delete(url)`` with the old
        signature keep working for a plain delete()."""
        event, sent = self._event(base)
        real_delete = event.client.delete

        if base is DAVClient:

            def delete(url):
                return real_delete(url)

        else:

            async def delete(url):
                return await real_delete(url)

        event.client.delete = delete
        self._run(event)
        assert sent == [("DELETE", {})]

    @pytest.mark.parametrize("value", ["", None])
    def test_empty_if_match_is_refused_or_plain(self, base, value) -> None:
        """An empty string must not silently turn into an unconditional
        delete; None means "no precondition", like False."""
        event, sent = self._event(base)
        if value == "":
            with pytest.raises(ValueError):
                self._run(event, if_match=value)
            assert sent == []
        else:
            self._run(event, if_match=value)
            assert sent == [("DELETE", {})]

    def test_plain_delete_still_accepts_404(self, base) -> None:
        event, sent = self._event(base, status=404)
        self._run(event)
        assert sent == [("DELETE", {})]

    def test_if_match_true_sends_cached_etag(self, base) -> None:
        event, sent = self._event(base)
        self._run(event, if_match=True)
        assert sent == [("DELETE", {"if-match": '"etag-a"'})]

    def test_if_match_true_prefers_schedule_tag_like_save(self, base) -> None:
        event, sent = self._event(base, schedule_tag='"stag-1"')
        self._run(event, if_match=True)
        assert sent == [("DELETE", {"if-schedule-tag-match": '"stag-1"'})]

    def test_if_match_string_sends_that_etag(self, base) -> None:
        event, sent = self._event(base, schedule_tag='"stag-1"')
        self._run(event, if_match='"etag-b"')
        assert sent == [("DELETE", {"if-match": '"etag-b"'})]

    def test_if_match_true_without_known_tag_refuses(self, base) -> None:
        event, sent = self._event(base, etag=None)
        with pytest.raises(ValueError):
            self._run(event, if_match=True)
        assert sent == []

    def test_if_match_true_with_only_weak_etag_refuses(self, base) -> None:
        """A weak etag can never match If-Match (RFC 9110 section 13.1.1)."""
        event, sent = self._event(base, etag='W/"etag-a"')
        with pytest.raises(ValueError, match="weak"):
            self._run(event, if_match=True)
        assert sent == []

    def test_412_raises_etag_mismatch(self, base) -> None:
        event, _ = self._event(base, status=412)
        with pytest.raises(error.ETagMismatchError):
            self._run(event, if_match=True)

    def test_412_with_schedule_tag_raises_schedule_tag_mismatch(self, base) -> None:
        event, _ = self._event(base, schedule_tag='"stag-1"', status=412)
        with pytest.raises(error.ScheduleTagMismatchError):
            self._run(event, if_match=True)

    def test_404_with_precondition_raises_not_found(self, base) -> None:
        event, _ = self._event(base, status=404)
        with pytest.raises(error.NotFoundError):
            self._run(event, if_match=True)

    ## precondition="etag": a sync client wants any change, also an
    ## attendee's reply that keeps the Schedule-Tag (RFC 6638 section
    ## 3.2.10), to fail the write.
    ## https://github.com/python-caldav/caldav/issues/762

    @staticmethod
    def _save(event, **kwargs) -> None:
        import asyncio

        result = event.save(increase_seqno=False, **kwargs)
        if asyncio.iscoroutine(result):
            asyncio.run(result)

    def test_delete_precondition_etag_ignores_schedule_tag(self, base) -> None:
        event, sent = self._event(base, schedule_tag='"stag-1"')
        self._run(event, if_match=True, precondition="etag")
        assert sent == [("DELETE", {"if-match": '"etag-a"'})]

    def test_delete_precondition_etag_412_raises_etag_mismatch(self, base) -> None:
        event, _ = self._event(base, schedule_tag='"stag-1"', status=412)
        with pytest.raises(error.ETagMismatchError):
            self._run(event, if_match=True, precondition="etag")

    def test_delete_precondition_etag_without_etag_falls_back(self, base) -> None:
        """A Schedule-Tag still beats no precondition at all."""
        event, sent = self._event(base, etag=None, schedule_tag='"stag-1"')
        self._run(event, if_match=True, precondition="etag")
        assert sent == [("DELETE", {"if-schedule-tag-match": '"stag-1"'})]

    def test_save_precondition_etag_without_etag_falls_back(self, base) -> None:
        """A PUT answered without an ETag (RFC 4791 section 5.3.4) leaves only
        the Schedule-Tag cached; the next save must not go out unconditionally."""
        event, sent = self._event(base, etag=None, schedule_tag='"stag-1"')
        self._save(event, precondition="etag")
        assert sent[-1][1]["if-schedule-tag-match"] == '"stag-1"'
        assert "if-match" not in sent[-1][1]

    @pytest.mark.parametrize("first_status", [500, 502, 503, 504])
    @pytest.mark.parametrize("second_status", [204, 403, 412])
    def test_save_does_not_retry_server_error(self, base, first_status, second_status):
        event, sent = self._event(base, status=[first_status, second_status])
        with pytest.raises(error.PutError) as exc:
            self._save(event)
        assert exc.value.status == first_status
        assert [method for method, _ in sent] == ["PUT"]

    @pytest.mark.parametrize("first_status", [400, 403, 409])
    def test_save_does_not_retry_client_error(self, base, first_status):
        """The second PUT would send the same bytes, and only its answer
        would reach the caller, ref
        https://github.com/python-caldav/caldav/issues/847"""
        event, sent = self._event(base, status=[first_status, 204])
        with pytest.raises(error.PutError) as exc:
            self._save(event)
        assert exc.value.status == first_status
        assert [method for method, _ in sent] == ["PUT"]

    def test_save_precondition_etag_on_refused_save(self, base) -> None:
        event, sent = self._event(base, schedule_tag='"stag-1"', status=[400, 204])
        with pytest.raises(error.PutError):
            self._save(event, precondition="etag")
        puts = [headers for method, headers in sent if method == "PUT"]
        assert len(puts) == 1
        assert puts[0]["if-match"] == '"etag-a"'
        assert "if-schedule-tag-match" not in puts[0]

    def test_save_precondition_etag_kept_on_recurrence_merge(self, base) -> None:
        """Saving one recurrence PUTs the master, which carries its own tags."""
        override = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Example Corp.//CalDAV Client//EN
BEGIN:VEVENT
UID:20010712T182145Z-123401@example.com
DTSTAMP:20060712T182145Z
RECURRENCE-ID:20060714T170000Z
DTSTART:20060714T180000Z
DTEND:20060715T040000Z
SUMMARY:Moved
END:VEVENT
END:VCALENDAR
"""
        master_data = ev1.replace("SUMMARY:", "RRULE:FREQ=DAILY;COUNT=3\nSUMMARY:")
        event, sent = self._event(base, etag=None, data=override)
        master = Event(
            event.client,
            url=self.URL + "ev1.ics",
            data=master_data,
            parent=event.parent,
            props={dav.GetEtag.tag: '"etag-m"', cdav.ScheduleTag.tag: '"stag-m"'},
        )
        if base is DAVClient:
            event.parent.get_event_by_uid = lambda uid: master
        else:

            async def get_event_by_uid(uid):
                return master

            event.parent.get_event_by_uid = get_event_by_uid
        self._save(event, precondition="etag")
        assert sent[-1][0] == "PUT"
        assert sent[-1][1]["if-match"] == '"etag-m"'
        assert "if-schedule-tag-match" not in sent[-1][1]

    def test_save_prefers_schedule_tag_by_default(self, base) -> None:
        event, sent = self._event(base, schedule_tag='"stag-1"')
        self._save(event)
        assert sent[-1][1]["if-schedule-tag-match"] == '"stag-1"'
        assert "if-match" not in sent[-1][1]

    def test_save_precondition_etag_ignores_schedule_tag(self, base) -> None:
        event, sent = self._event(base, schedule_tag='"stag-1"')
        self._save(event, precondition="etag")
        assert sent[-1][0] == "PUT"
        assert sent[-1][1]["if-match"] == '"etag-a"'
        assert "if-schedule-tag-match" not in sent[-1][1]

    def test_save_precondition_etag_412_raises_etag_mismatch(self, base) -> None:
        event, _ = self._event(base, schedule_tag='"stag-1"', status=412)
        with pytest.raises(error.ETagMismatchError):
            self._save(event, precondition="etag")

    @pytest.mark.parametrize("value", ["schedule-tag", "ETag", None])
    def test_unknown_precondition_is_refused(self, base, value) -> None:
        event, sent = self._event(base, schedule_tag='"stag-1"')
        with pytest.raises(ValueError):
            self._save(event, precondition=value)
        with pytest.raises(ValueError):
            self._run(event, if_match=True, precondition=value)
        assert sent == []


class TestDeleteIfMatchIgnored:
    """Where ``delete.if-match`` is broken, the server deletes on a stale
    If-Match (SOGo, Zimbra, Bedework, Posteo).  delete(if_match=...) then
    reads the current ETag first and refuses a stale one itself, as save()
    stands in for the wildcard preconditions a server gets wrong."""

    URL = "http://cal.example.com/dav/user/mycal/ev1.ics"

    @pytest.fixture(params=["sync", "async"])
    def base(self, request):
        if request.param == "sync":
            return DAVClient
        from caldav.async_davclient import AsyncDAVClient

        return AsyncDAVClient

    @staticmethod
    def _etag_multistatus(etag):
        return (
            '<?xml version="1.0" encoding="utf-8"?>\n<D:multistatus xmlns:D="DAV:">'
            "<D:response><D:href>/dav/user/mycal/ev1.ics</D:href><D:propstat><D:prop>"
            f"<D:getetag>{etag}</D:getetag></D:prop>"
            "<D:status>HTTP/1.1 200 OK</D:status></D:propstat></D:response></D:multistatus>"
        ).encode()

    def _event(self, base, stored_etag, support="broken", propfind_status=207):
        sent = []
        features = {"delete.if-match": {"support": support}}
        client = base(url="http://cal.example.com/dav/", features=features)

        def request(url, method="GET", body="", headers=None):
            method = method.upper()
            sent.append((method, {k.lower(): v for k, v in (headers or {}).items()}))
            resp = mock.MagicMock()
            resp.reason = "whatever"
            if method == "PROPFIND":
                resp.status_code = propfind_status
                resp.content = (
                    self._etag_multistatus(stored_etag) if propfind_status == 207 else b""
                )
            else:
                resp.status_code = 204
                resp.content = b""
            resp.headers = {"Content-Type": "application/xml"} if resp.content else {}
            resp.text = resp.content.decode()
            return DAVResponse(resp, client)

        if base is DAVClient:
            client.request = request
        else:

            async def async_request(*args, **kwargs):
                return request(*args, **kwargs)

            client.request = async_request
        cal = Calendar(client, url="http://cal.example.com/dav/user/mycal/")
        event = Event(client, url=self.URL, data=ev1, parent=cal)
        event.props[dav.GetEtag.tag] = '"etag-a"'
        return event, sent

    _run = staticmethod(TestConditionalWrite._run)

    def test_stale_etag_is_refused_before_the_delete(self, base) -> None:
        event, sent = self._event(base, stored_etag='"etag-b"')
        with pytest.raises(error.ETagMismatchError):
            self._run(event, if_match=True)
        assert [m for m, _ in sent] == ["PROPFIND"]

    def test_refusal_keeps_the_etag_the_object_was_read_with(self, base) -> None:
        """The newer ETag from the check must not let a retry, or a save(), pass."""
        event, sent = self._event(base, stored_etag='"etag-b"')
        with pytest.raises(error.ETagMismatchError):
            self._run(event, if_match=True)
        assert event.etag == '"etag-a"'
        with pytest.raises(error.ETagMismatchError):
            self._run(event, if_match=True)
        assert [m for m, _ in sent] == ["PROPFIND", "PROPFIND"]

    def test_current_etag_deletes(self, base) -> None:
        event, sent = self._event(base, stored_etag='"etag-a"')
        self._run(event, if_match='"etag-a"')
        assert [m for m, _ in sent] == ["PROPFIND", "DELETE"]
        assert sent[-1][1]["if-match"] == '"etag-a"'

    def test_a_bare_etag_given_by_hand_deletes(self, base) -> None:
        """The server's getetag is read as a quoted entity-tag; a bare tag
        the caller passes is the same tag, not a changed object."""
        event, sent = self._event(base, stored_etag='"etag-a"')
        self._run(event, if_match="etag-a")
        assert [m for m, _ in sent] == ["PROPFIND", "DELETE"]
        ## Only the comparison is normalised: the header goes out as given
        assert sent[-1][1]["if-match"] == "etag-a"

    def test_weak_form_of_the_same_etag_deletes(self, base) -> None:
        event, sent = self._event(base, stored_etag='W/"etag-a"')
        self._run(event, if_match=True)
        assert [m for m, _ in sent] == ["PROPFIND", "DELETE"]

    def test_missing_object_raises_not_found(self, base) -> None:
        event, sent = self._event(base, stored_etag=None, propfind_status=404)
        with pytest.raises(error.NotFoundError):
            self._run(event, if_match=True)
        assert [m for m, _ in sent] == ["PROPFIND"]

    def test_wildcard_needs_no_check(self, base) -> None:
        event, sent = self._event(base, stored_etag='"etag-b"')
        self._run(event, if_match="*")
        assert [m for m, _ in sent] == ["DELETE"]

    @pytest.mark.parametrize("support", ["full", "unsupported"])
    def test_server_honouring_if_match_is_not_asked_first(self, base, support) -> None:
        """'unsupported' refuses the current etag too: a check first would not help."""
        event, sent = self._event(base, stored_etag='"etag-b"', support=support)
        self._run(event, if_match=True)
        assert [m for m, _ in sent] == ["DELETE"]

    @pytest.mark.parametrize(
        "server", ["sogo", "zimbra_8_8", "bedework_3_10_3", "bedework_5_0_0", "posteo"]
    )
    def test_hints_of_servers_ignoring_if_match_on_delete(self, server) -> None:
        from caldav import compatibility_hints
        from caldav.compatibility_hints import FeatureSet

        fs = FeatureSet(getattr(compatibility_hints, server))
        assert fs.is_supported("delete.if-match", str) == "broken"


class TestDelayedPropertyWrite:
    """``synchronous-write.proppatch`` declared unsupported with a ``delay``:
    a PROPPATCH is answered at once but a PROPFIND keeps returning the old
    value for a while (~10s on Infomaniak).  set_properties() polls until the
    change shows, for up to ``delay`` seconds."""

    URL = "http://cal.example.com/dav/user/mycal/"
    FEATURES = {"synchronous-write.proppatch": {"support": "unsupported", "delay": 10}}

    def _client(
        self, stale_reads: int, features=None, stored=lambda v: v, base=DAVClient, failing_polls=0
    ):
        """A server answering the first ``stale_reads`` PROPFINDs after a
        PROPPATCH with the old display name, and storing ``stored(value)``."""
        from caldav.compatibility_hints import FeatureSet

        methods = []
        bodies = []
        failing_reads = [None] * failing_polls
        state = {"visible": "old", "pending": None, "stale": 0}

        def multistatus(prop):
            resp = mock.MagicMock()
            resp.status_code = 207
            resp.reason = "Multi-Status"
            resp.headers = {"Content-Type": "text/xml"}
            resp.content = (
                f'<multistatus xmlns="DAV:"><response><href>{self.URL}</href>'
                f"<propstat><prop>{prop}</prop>"
                "<status>HTTP/1.1 200 OK</status></propstat></response></multistatus>"
            )
            return DAVResponse(resp, client)

        def request(url, method="GET", body="", headers=None):
            method = method.upper()
            methods.append(method)
            bodies.append(to_normal_str(to_wire(body)) if body else "")
            if method == "PROPFIND" and failing_reads and len(methods) > 2:
                failing_reads.pop()
                raise error.DAVError("transient")
            if method == "PROPPATCH":
                state["pending"] = stored(
                    lxml.etree.fromstring(to_wire(body)).findtext(".//{DAV:}displayname")
                )
                state["stale"] = stale_reads
                return multistatus("<displayname/>")
            if state["pending"] is not None:
                if state["stale"]:
                    state["stale"] -= 1
                else:
                    state["visible"], state["pending"] = state["pending"], None
            return multistatus(f"<displayname>{state['visible']}</displayname>")

        client = base(url="http://cal.example.com/dav/")
        client.features = FeatureSet(self.FEATURES if features is None else features)
        client.request = request
        client.bodies = bodies
        return client, methods

    def _calendar(self, client) -> Calendar:
        return Calendar(client, url=self.URL)

    def test_polls_until_the_change_shows(self) -> None:
        client, methods = self._client(stale_reads=2)
        cal = self._calendar(client)
        with mock.patch("caldav.davobject.sleep") as slept:
            cal.set_properties([dav.DisplayName("new")])
        assert methods == ["PROPFIND", "PROPPATCH", "PROPFIND", "PROPFIND", "PROPFIND"]
        assert slept.call_count == 2
        assert cal.get_display_name() == "new"

    def test_a_normalised_value_counts_as_the_change(self) -> None:
        """The server may store something else than what was sent (the hex
        colour '#FF0000FF' comes back as '#ff0000' on Infomaniak): the poll
        waits for the old value to go away, not for the new one verbatim."""
        client, methods = self._client(stale_reads=1, stored=str.upper)
        with mock.patch("caldav.davobject.sleep"):
            self._calendar(client).set_properties([dav.DisplayName("new")])
        assert methods == ["PROPFIND", "PROPPATCH", "PROPFIND", "PROPFIND"]

    def test_setting_the_current_value_does_not_poll(self) -> None:
        client, methods = self._client(stale_reads=1000)
        self._calendar(client).set_properties([dav.DisplayName("old")])
        assert methods == ["PROPFIND", "PROPPATCH"]

    def test_gives_up_after_the_delay(self) -> None:
        client, methods = self._client(stale_reads=1000)
        with (
            mock.patch("caldav.davobject.sleep"),
            mock.patch("caldav.davobject.monotonic", side_effect=[0, 0, 5, 11]),
        ):
            self._calendar(client).set_properties([dav.DisplayName("new")])
        assert methods == ["PROPFIND", "PROPPATCH", "PROPFIND", "PROPFIND", "PROPFIND"]

    def test_a_failing_poll_does_not_fail_the_write(self) -> None:
        """The PROPPATCH went through; a PROPFIND failing afterwards only
        ends the wait."""
        client, methods = self._client(stale_reads=1000, failing_polls=1)
        with mock.patch("caldav.davobject.sleep"):
            self._calendar(client).set_properties([dav.DisplayName("new")])
        assert methods == ["PROPFIND", "PROPPATCH", "PROPFIND"]

    def test_a_failing_poll_is_logged(self, caplog) -> None:
        """Ending the wait on an error must not hide it."""
        client, methods = self._client(stale_reads=1000, failing_polls=1)
        with mock.patch("caldav.davobject.sleep"), caplog.at_level("WARNING", logger="caldav"):
            self._calendar(client).set_properties([dav.DisplayName("new")])
        assert "transient" in caplog.text

    def test_the_first_propfind_asks_for_empty_properties(self) -> None:
        """RFC 4918 PROPFIND names the properties; it does not carry values."""
        client, methods = self._client(stale_reads=0)
        self._calendar(client).set_properties([dav.DisplayName("new")])
        assert methods[0] == "PROPFIND"
        assert "new" not in client.bodies[0]

    def test_giving_up_is_logged(self, caplog) -> None:
        client, methods = self._client(stale_reads=1000)
        with (
            mock.patch("caldav.davobject.sleep"),
            mock.patch("caldav.davobject.monotonic", side_effect=[0, 0, 11]),
            caplog.at_level("WARNING", logger="caldav"),
        ):
            self._calendar(client).set_properties([dav.DisplayName("new")])
        assert "gave up waiting" in caplog.text

    def test_synchronous_server_sends_only_the_proppatch(self) -> None:
        client, methods = self._client(stale_reads=0, features={})
        self._calendar(client).set_properties([dav.DisplayName("new")])
        assert methods == ["PROPPATCH"]

    def test_inherits_the_synchronous_write_delay(self) -> None:
        """A profile from before the split declares every write asynchronous;
        a PROPPATCH is one of them."""
        client, methods = self._client(
            stale_reads=1, features={"synchronous-write": {"support": "unsupported", "delay": 10}}
        )
        with mock.patch("caldav.davobject.sleep"):
            self._calendar(client).set_properties([dav.DisplayName("new")])
        assert methods == ["PROPFIND", "PROPPATCH", "PROPFIND", "PROPFIND"]

    def test_async_failing_poll_is_logged_not_raised(self, caplog) -> None:
        import asyncio

        from caldav.async_davclient import AsyncDAVClient

        client, methods = self._client(stale_reads=1000, failing_polls=1, base=AsyncDAVClient)
        sync_request = client.request

        async def request(*args, **kwargs):
            return sync_request(*args, **kwargs)

        client.request = request
        with caplog.at_level("WARNING", logger="caldav"):
            asyncio.run(self._calendar(client).set_properties([dav.DisplayName("new")]))
        assert methods == ["PROPFIND", "PROPPATCH", "PROPFIND"]
        assert "transient" in caplog.text

    def test_async_polls_until_the_change_shows(self) -> None:
        import asyncio

        from caldav.async_davclient import AsyncDAVClient

        client, methods = self._client(stale_reads=2, base=AsyncDAVClient)
        sync_request = client.request

        async def request(*args, **kwargs):
            return sync_request(*args, **kwargs)

        client.request = request

        async def no_sleep(_):
            pass

        with mock.patch("asyncio.sleep", no_sleep):
            asyncio.run(self._calendar(client).set_properties([dav.DisplayName("new")]))
        assert methods == ["PROPFIND", "PROPPATCH", "PROPFIND", "PROPFIND", "PROPFIND"]


class TestCompTypeFilterIgnored:
    """``search.comp-type`` graded ``unsupported`` means the server silently
    ignores the comp-filter and returns the whole calendar.  The library must
    then post-filter by component type, while still sending the comp-filter:
    some such servers (Yahoo) reject a comp-filter-less query."""

    whole_calendar_response = """<d:multistatus xmlns:d="DAV:" xmlns:cal="urn:ietf:params:xml:ns:caldav">
  <d:response>
    <d:href>/cal/event1.ics</d:href>
    <d:propstat>
      <d:prop>
        <cal:calendar-data>BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//test//test//EN\r\nBEGIN:VEVENT\r\nUID:event1\r\nDTSTAMP:20250101T000000Z\r\nDTSTART:20250102T100000Z\r\nDTEND:20250102T110000Z\r\nSUMMARY:Event\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n</cal:calendar-data>
      </d:prop>
      <d:status>HTTP/1.1 200 OK</d:status>
    </d:propstat>
  </d:response>
  <d:response>
    <d:href>/cal/todo1.ics</d:href>
    <d:propstat>
      <d:prop>
        <cal:calendar-data>BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//test//test//EN\r\nBEGIN:VTODO\r\nUID:todo1\r\nDTSTAMP:20250101T000000Z\r\nSUMMARY:Todo\r\nEND:VTODO\r\nEND:VCALENDAR\r\n</cal:calendar-data>
      </d:prop>
      <d:status>HTTP/1.1 200 OK</d:status>
    </d:propstat>
  </d:response>
</d:multistatus>"""

    completed_todo_response = whole_calendar_response.replace(
        "SUMMARY:Todo\r\n", "SUMMARY:Todo\r\nSTATUS:COMPLETED\r\n"
    )

    def _client(self, support, response=None):
        from caldav.compatibility_hints import FeatureSet

        class CapturingClient(MockedDAVClient):
            def __init__(self, xml):
                super().__init__(xml)
                self.report_bodies = []

            def request(self, url=None, method="GET", body=None, headers=None, *args, **kwargs):
                if method == "REPORT" and body:
                    self.report_bodies.append(to_normal_str(body))
                return super().request(url, method, body, headers, *args, **kwargs)

        client = CapturingClient(response or self.whole_calendar_response)
        client.features = FeatureSet({"search.comp-type": {"support": support}})
        return client

    def test_unsupported_post_filters_by_component_type(self):
        client = self._client("unsupported")
        events = Calendar(client, url="/cal/").search(event=True)
        assert [e.component.name for e in events] == ["VEVENT"]

    def test_unsupported_keeps_the_comp_filter(self):
        client = self._client("unsupported")
        Calendar(client, url="/cal/").search(event=True)
        assert client.report_bodies
        assert all('name="VEVENT"' in body for body in client.report_bodies)

    def test_unsupported_comp_class_todo_keeps_completed_tasks(self):
        ## comp_class=Todo means "all tasks", completed ones included
        client = self._client("unsupported", self.completed_todo_response)
        todos = Calendar(client, url="/cal/").search(comp_class=Todo)
        assert [t.component.name for t in todos] == ["VTODO"]

    def test_unsupported_comp_class_event_post_filters(self):
        client = self._client("unsupported")
        events = Calendar(client, url="/cal/").search(comp_class=Event)
        assert [e.component.name for e in events] == ["VEVENT"]

    def test_unsupported_raw_xml_with_comp_class_post_filters(self):
        ## A caller-supplied calendar-query skips build_search_xml_query, so
        ## the type has to come from comp_class alone
        xml = (
            '<c:calendar-query xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">'
            "<d:prop><c:calendar-data/></d:prop>"
            '<c:filter><c:comp-filter name="VCALENDAR"><c:comp-filter name="VEVENT"/>'
            "</c:comp-filter></c:filter></c:calendar-query>"
        )
        client = self._client("unsupported")
        events = Calendar(client, url="/cal/").search(xml=xml, comp_class=Event)
        assert [e.component.name for e in events] == ["VEVENT"]

    def test_unsupported_explicit_post_filter_false_is_honoured(self):
        client = self._client("unsupported")
        objs = Calendar(client, url="/cal/").search(event=True, post_filter=False)
        assert len(objs) == 2

    def test_unsupported_without_workarounds_returns_raw_result(self):
        client = self._client("unsupported")
        objs = Calendar(client, url="/cal/").search(event=True, compatibility_workarounds=False)
        assert len(objs) == 2


class TestGetCalendarsPropfindErrors:
    """A failing PROPFIND in ``get_calendars()`` must raise, not return ``[]``.

    The principal-URL fallback is for servers that do not advertise a
    calendar-home-set, not for failed requests, ref
    https://github.com/python-caldav/caldav/issues/741
    """

    HOME_SET_XML = """
<d:multistatus xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">
  <d:response>
    <d:href>/principals/user/</d:href>
    <d:propstat>
      <d:prop><c:calendar-home-set><d:href>/calendars/user/</d:href></c:calendar-home-set></d:prop>
      <d:status>HTTP/1.1 200 OK</d:status>
    </d:propstat>
  </d:response>
</d:multistatus>
"""

    @staticmethod
    def _response(status: int, text: str = "") -> DAVResponse:
        resp = mock.MagicMock()
        resp.status_code = status
        resp.reason = "whatever"
        resp.headers = {}
        resp.content = text
        return DAVResponse(resp)

    def _get_calendars(self, *responses):
        client = DAVClient(url="https://cal.example.com/")
        principal = Principal(client=client, url="https://cal.example.com/principals/user/")
        with mock.patch.object(client, "propfind", side_effect=list(responses)):
            return client.get_calendars(principal)

    @pytest.mark.parametrize(
        ("status", "exc"),
        [
            (503, error.PropfindError),
            (500, error.PropfindError),
            (405, error.PropfindError),
            (404, error.NotFoundError),
        ],
    )
    def test_home_set_propfind_failure_raises(self, status, exc):
        with pytest.raises(exc):
            self._get_calendars(self._response(status), self._response(207, "<multistatus/>"))

    @pytest.mark.parametrize(
        ("status", "exc"),
        [
            (503, error.PropfindError),
            (500, error.PropfindError),
            (405, error.PropfindError),
            (404, error.NotFoundError),
        ],
    )
    def test_calendar_list_propfind_failure_raises(self, status, exc):
        with pytest.raises(exc):
            self._get_calendars(self._response(207, self.HOME_SET_XML), self._response(status))

    @pytest.mark.parametrize(
        ("status", "exc"), [(503, error.PropfindError), (404, error.NotFoundError)]
    )
    def test_calendar_set_propfind_failure_raises(self, status, exc):
        client = DAVClient(url="https://cal.example.com/")
        calendar_set = CalendarSet(client, url="https://cal.example.com/calendars/user/")
        with mock.patch.object(client, "propfind", return_value=self._response(status)):
            with pytest.raises(exc):
                calendar_set.get_calendars()

    NO_HOME_SET_XML = "<d:multistatus xmlns:d='DAV:'/>"

    @pytest.mark.parametrize("status", [403, 404, 405, 500])
    def test_client_url_fallback_failure_returns_empty(self, status):
        """Without a home-set, the client URL is only a guess (Nextcloud
        public share); a refusal there means no calendars, not an error."""
        assert (
            self._get_calendars(
                self._response(207, self.NO_HOME_SET_XML),
                self._response(207, self.NO_HOME_SET_XML),
                self._response(status),
            )
            == []
        )

    def test_principal_propfind_failure_without_home_set_raises(self):
        with pytest.raises(error.PropfindError):
            self._get_calendars(
                self._response(207, self.NO_HOME_SET_XML),
                self._response(503),
                self._response(207, self.NO_HOME_SET_XML),
            )

    def test_client_url_fallback_refused_by_auth_returns_empty(self):
        """The request layer raises AuthorizationError on 401/403 before
        the response reaches get_calendars(); on the guessed client URL
        that still means no calendars."""
        refused = error.AuthorizationError(url="https://cal.example.com/", reason="Forbidden")
        assert (
            self._get_calendars(
                self._response(207, self.NO_HOME_SET_XML),
                self._response(207, self.NO_HOME_SET_XML),
                refused,
            )
            == []
        )

    def test_principal_refused_by_auth_without_home_set_raises(self):
        refused = error.AuthorizationError(url="https://cal.example.com/", reason="Forbidden")
        with pytest.raises(error.AuthorizationError):
            self._get_calendars(self._response(207, self.NO_HOME_SET_XML), refused)

    def test_client_url_fallback_refusal_keeps_unprompted_basic_auth(self):
        """A 401 on the guessed client URL must not drop an unprompted-Basic
        guess (issue #713) that already worked for the principal URL."""
        client = DAVClient(url="https://cal.example.com/")
        principal = Principal(client=client, url="https://cal.example.com/principals/user/")
        client._unprompted_basic_tried = True
        client.auth_type = "basic"
        client.auth = auth = object()
        responses = iter([self._response(207, self.NO_HOME_SET_XML)] * 2)

        def propfind(*largs, **kwargs):
            try:
                return next(responses)
            except StopIteration:
                ## what _raise_authorization_error() does on a 401
                client._unwind_unprompted_basic()
                raise error.AuthorizationError(
                    url="https://cal.example.com/", reason="no"
                ) from None

        with mock.patch.object(client, "propfind", side_effect=propfind):
            assert client.get_calendars(principal) == []
        assert (client.auth, client.auth_type) == (auth, "basic")

    @pytest.mark.parametrize(
        "client_url",
        [
            "https://cal.example.com/principals/user/",
            "https://cal.example.com/principals/user",
            "https://cal.example.com:443/principals/user/",
            "https://user:pw@cal.example.com/principals/user/",
        ],
    )
    def test_client_url_equal_to_principal_is_not_queried_twice(self, client_url):
        client = DAVClient(url=client_url)
        principal = Principal(client=client, url="https://cal.example.com/principals/user/")
        responses = [self._response(207, self.NO_HOME_SET_XML)] * 2
        with mock.patch.object(client, "propfind", side_effect=responses) as propfind:
            assert client.get_calendars(principal) == []
        assert propfind.call_count == 2


def sync_page(
    members: dict[str, str | None],
    token: str | None,
    truncated: bool,
    base: str = "/dav/cal/",
    status_507: str = "HTTP/1.1 507 Insufficient Storage",
) -> bytes:
    """A sync-collection reply for the calendar at ``base``.

    ``members`` maps a member name to its etag, or to None for a deleted
    member.  ``truncated`` adds the RFC 6578 section 3.6 507 response for
    the collection itself.  Shared with the async twin in
    test_async_davclient.py.
    """
    parts = ['<?xml version="1.0"?><D:multistatus xmlns:D="DAV:">']
    for name, etag in members.items():
        if etag is None:
            parts.append(
                f"<D:response><D:href>{base}{name}</D:href>"
                "<D:status>HTTP/1.1 404 Not Found</D:status></D:response>"
            )
        else:
            parts.append(
                f"<D:response><D:href>{base}{name}</D:href><D:propstat>"
                f"<D:prop><D:getetag>{etag}</D:getetag></D:prop>"
                "<D:status>HTTP/1.1 200 OK</D:status></D:propstat></D:response>"
            )
    if truncated:
        parts.append(
            f"<D:response><D:href>{base}</D:href>"
            f"<D:status>{status_507}</D:status>"
            "<D:error><D:number-of-matches-within-limits/></D:error></D:response>"
        )
    if token is not None:
        parts.append(f"<D:sync-token>{token}</D:sync-token>")
    parts.append("</D:multistatus>")
    return "".join(parts).encode()


class TestSyncCollectionTruncated:
    """A truncated sync-collection reply (RFC 6578 section 3.6).

    https://github.com/python-caldav/caldav/issues/737 - the members and
    the token of a truncated page used to be thrown away in favour of a
    full fetch.  The async twin is TestAsyncSyncCollectionTruncated in
    test_async_davclient.py.
    """

    def _calendar(self, *pages: bytes, path: str = "/dav/cal/"):
        client = DAVClient(url="https://caldav.example.com/dav/")
        client.report = mock.Mock(side_effect=[DAVResponse.from_bytes(p) for p in pages])
        calendar = Calendar(client=client, url="https://caldav.example.com" + path)
        calendar.search = mock.Mock(side_effect=AssertionError("fell back to a full fetch"))
        return client, calendar

    def test_follows_the_token_until_complete(self):
        client, calendar = self._calendar(
            sync_page({"a.ics": '"a1"', "b.ics": '"b1"'}, "tok-2", truncated=True),
            sync_page({"c.ics": '"c1"', "a.ics": None}, "tok-3", truncated=False),
        )
        result = calendar.get_objects_by_sync_token("tok-1")

        assert client.report.call_count == 2
        bodies = [to_normal_str(c.args[1]) for c in client.report.call_args_list]
        assert "tok-1" in bodies[0]
        assert "tok-2" in bodies[1]
        assert result.sync_token == "tok-3"
        assert result.truncated is False
        assert sorted(str(o.url.path) for o in result) == [
            "/dav/cal/a.ics",
            "/dav/cal/b.ics",
            "/dav/cal/c.ics",
        ]
        ## the later page wins: a.ics was deleted after the first page
        by_name = {str(o.url.path).rsplit("/", 1)[1]: o for o in result}
        assert by_name["a.ics"].props.get(dav.GetEtag.tag) is None
        assert by_name["c.ics"].props[dav.GetEtag.tag] == '"c1"'
        assert [u.path for u in result.deleted_urls] == ["/dav/cal/a.ics"]

    def test_a_member_removed_then_recreated_is_not_deleted(self):
        client, calendar = self._calendar(
            sync_page({"a.ics": None}, "tok-2", truncated=True),
            sync_page({"a.ics": '"a2"'}, "tok-3", truncated=False),
        )
        result = calendar.get_objects_by_sync_token("tok-1")
        assert result.deleted_urls == set()

    def test_untruncated_reply_is_a_single_request(self):
        client, calendar = self._calendar(sync_page({"a.ics": '"a1"'}, "tok-2", truncated=False))
        result = calendar.get_objects_by_sync_token("tok-1")
        assert client.report.call_count == 1
        ## RFC 6578 section 3.2: sync-collection is only defined for Depth: 0
        assert client.report.call_args.args[2] == 0
        assert result.truncated is False
        assert result.sync_token == "tok-2"
        assert len(result) == 1

    def test_stops_when_the_token_does_not_move(self):
        client, calendar = self._calendar(
            sync_page({"a.ics": '"a1"'}, "tok-1", truncated=True),
        )
        result = calendar.get_objects_by_sync_token("tok-1")
        assert client.report.call_count == 1
        assert result.truncated is True
        assert result.sync_token == "tok-1"
        assert len(result) == 1

    def test_iteration_cap(self):
        pages = [
            sync_page({f"{i}.ics": f'"e{i}"'}, f"tok-{i + 2}", truncated=True)
            for i in range(Calendar.sync_max_pages + 5)
        ]
        client, calendar = self._calendar(*pages)
        result = calendar.get_objects_by_sync_token("tok-1")
        assert client.report.call_count == Calendar.sync_max_pages
        assert result.truncated is True
        assert result.sync_token == f"tok-{Calendar.sync_max_pages + 1}"
        assert len(result) == Calendar.sync_max_pages

    def test_at_sign_in_calendar_path(self):
        """Nextcloud-style paths keep a literal @ in the calendar URL."""
        base = "/dav/u@example.com/cal/"
        client, calendar = self._calendar(
            sync_page({"a.ics": '"a1"'}, "tok-2", truncated=True, base=base),
            sync_page({"b.ics": '"b1"'}, "tok-3", truncated=False, base=base),
            path=base,
        )
        result = calendar.get_objects_by_sync_token("tok-1", disable_fallback=True)
        assert client.report.call_count == 2
        assert result.sync_token == "tok-3"
        assert len(result) == 2

    def test_507_without_reason_phrase(self):
        client, calendar = self._calendar(
            sync_page({"a.ics": '"a1"'}, "tok-2", truncated=True, status_507="HTTP/1.1 507"),
            sync_page({"b.ics": '"b1"'}, "tok-3", truncated=False),
        )
        result = calendar.get_objects_by_sync_token("tok-1", disable_fallback=True)
        assert client.report.call_count == 2
        assert result.sync_token == "tok-3"

    def test_sync_max_pages_below_one_still_makes_one_request(self):
        client, calendar = self._calendar(sync_page({"a.ics": '"a1"'}, "tok-2", truncated=True))
        calendar.sync_max_pages = 0
        result = calendar.get_objects_by_sync_token("tok-1")
        assert client.report.call_count == 1
        assert result.truncated is True
        assert result.sync_token == "tok-2"

    def test_507_for_another_href_is_not_a_truncation(self):
        """Only a 507 for the request URL marks the page truncated."""
        page = sync_page({"a.ics": '"a1"'}, "tok-2", truncated=True).replace(
            b"<D:href>/dav/cal/</D:href>", b"<D:href>/dav/othercal/</D:href>"
        )
        _, calendar = self._calendar(page)
        with pytest.raises(error.DAVError) as excinfo:
            calendar.get_objects_by_sync_token("tok-1", disable_fallback=True)
        assert excinfo.value.status == 507

    def test_truncated_initial_sync_on_stalwart_stops_short(self):
        """Stalwart's checkpoint of a truncated initial sync skips members.

        Stalwart lists a.ics, then answers its checkpoint (its newest
        token) with nothing, so b.ics and c.ics would be lost for good.  The
        page is returned flagged truncated, with the caller's own empty
        token, so the next sync starts over instead of skipping them.  No
        listing helps: Stalwart caps a PROPFIND at maxResults as well.
        https://github.com/pycalendar/calendaring-sync/pull/19
        """
        from caldav.compatibility_hints import FeatureSet

        client, calendar = self._calendar(
            sync_page({"a.ics": '"a1"'}, "tok-9", truncated=True),
            sync_page({}, "tok-9", truncated=False),
        )
        client.features = FeatureSet({"sync-token.limit.initial-sync": {"support": "broken"}})
        client.propfind = mock.Mock(side_effect=AssertionError("listed by PROPFIND"))
        result = calendar.get_objects_by_sync_token(disable_fallback=True)
        assert client.report.call_count == 1
        assert [str(o.url.path) for o in result] == ["/dav/cal/a.ics"]
        assert result.truncated is True
        assert result.sync_token is None

    def test_stalwart_pages_from_an_issued_token(self):
        """From an issued token Stalwart's checkpoints work."""
        from caldav.compatibility_hints import FeatureSet

        client, calendar = self._calendar(
            sync_page({"a.ics": '"a1"'}, "tok-2", truncated=True),
            sync_page({"b.ics": '"b1"'}, "tok-3", truncated=False),
        )
        client.features = FeatureSet({"sync-token.limit.initial-sync": {"support": "broken"}})
        result = calendar.get_objects_by_sync_token("tok-1", disable_fallback=True)
        assert client.report.call_count == 2
        assert result.truncated is False
        assert result.sync_token == "tok-3"
        assert len(result) == 2

    def test_truncated_initial_sync_elsewhere_follows_the_checkpoint(self):
        """Without the hint, a truncated initial sync is paged as usual."""
        client, calendar = self._calendar(
            sync_page({"a.ics": '"a1"'}, "tok-2", truncated=True),
            sync_page({"b.ics": '"b1"'}, "tok-3", truncated=False),
        )
        result = calendar.get_objects_by_sync_token(disable_fallback=True)
        assert client.report.call_count == 2
        assert result.sync_token == "tok-3"
        assert result.truncated is False
        assert len(result) == 2


NO_UID_CONFLICT_BODY = (
    b'<?xml version="1.0" encoding="utf-8"?>\n'
    b'<D:error xmlns:D="DAV:" xmlns:C="urn:ietf:params:xml:ns:caldav">'
    b"<C:no-uid-conflict><D:href>/dav/user/mycal/other.ics</D:href></C:no-uid-conflict>"
    b"</D:error>"
)
UNIQUE_SCHEDULING_BODY = (
    b'<?xml version="1.0" encoding="utf-8"?>\n'
    b'<D:error xmlns:D="DAV:" xmlns:C="urn:ietf:params:xml:ns:caldav">'
    b"<C:unique-scheduling-object-resource/></D:error>"
)


LOCK_TOKEN_BODY = (
    b'<?xml version="1.0" encoding="utf-8"?>\n'
    b'<D:error xmlns:D="DAV:"><D:lock-token-submitted>'
    b"<D:href>/dav/user/mycal/ev1.ics</D:href></D:lock-token-submitted></D:error>"
)
MKCALENDAR_TAG = "{urn:ietf:params:xml:ns:caldav}calendar-collection-location-ok"
MKCALENDAR_BODY = (
    b'<?xml version="1.0" encoding="utf-8"?>\n'
    b'<D:error xmlns:D="DAV:" xmlns:C="urn:ietf:params:xml:ns:caldav">'
    b"<C:calendar-collection-location-ok/></D:error>"
)


class TestPreconditionsOnOtherStatuses:
    """Issue https://github.com/python-caldav/caldav/issues/756: a server may
    explain any failure with a DAV:error body (RFC 4918 section 16), not
    only a 401/403.  Xandikos refuses an expired sync token with 412
    DAV:valid-sync-token; Radicale (409), Xandikos and Stalwart (412) refuse
    a create whose UID is taken with CALDAV:no-uid-conflict, and Cyrus (403)
    with CALDAV:unique-scheduling-object-resource."""

    URL = "http://cal.example.com/dav/user/mycal/"

    @pytest.fixture(params=["sync", "async"])
    def base(self, request):
        if request.param == "sync":
            return DAVClient
        from caldav.async_davclient import AsyncDAVClient

        return AsyncDAVClient

    def _client(self, base, status, body=b"", exc=None):
        sent = []
        client = base(url="http://cal.example.com/dav/")

        def request(url, method="GET", body_=None, headers=None, **kwargs):
            sent.append((method.upper(), {k.lower(): v for k, v in (headers or {}).items()}))
            if exc is not None:
                raise exc
            resp = mock.MagicMock()
            resp.status_code = status
            resp.reason = "whatever"
            resp.headers = {"Content-Type": "application/xml"} if body else {}
            resp.content = body
            resp.text = body.decode()
            return DAVResponse(resp, client)

        if base is DAVClient:
            client.request = lambda url, method="GET", body="", headers=None: request(
                url, method, body, headers
            )
        else:

            async def async_request(url, method="GET", body="", headers=None):
                return request(url, method, body, headers)

            client.request = async_request
        return client, sent

    @staticmethod
    def _run(result):
        import asyncio

        if asyncio.iscoroutine(result):
            return asyncio.run(result)
        return result

    def test_davError_defaults(self) -> None:
        e = error.PutError("/x.ics")
        assert e.preconditions == []
        assert e.body is None

    def test_report_412_keeps_valid_sync_token(self, base) -> None:
        client, _ = self._client(base, 412, VALID_SYNC_TOKEN_BODY)
        calendar = Calendar(client, url=self.URL)
        with pytest.raises(error.ReportError) as exc_info:
            self._run(calendar.get_objects_by_sync_token("tok-1", disable_fallback=True))
        assert exc_info.value.preconditions == [dav.ValidSyncToken.tag]
        assert exc_info.value.body

    def _event(self, client, etag=None):
        cal = Calendar(client, url=self.URL)
        event = Event(client, url=self.URL + "ev1.ics", data=ev1, parent=cal)
        if etag:
            event.props[dav.GetEtag.tag] = etag
        return event

    @pytest.mark.parametrize("status", [409, 412])
    @pytest.mark.parametrize("etag", [None, '"etag-a"'])
    def test_put_no_uid_conflict(self, base, status, etag) -> None:
        """Not a reason to retry the PUT.  Where 3.4 raised
        ETagMismatchError (a 412 on a save carrying If-Match), the error
        is that as well, so existing handlers keep catching it."""
        client, sent = self._client(base, status, NO_UID_CONFLICT_BODY)
        event = self._event(client, etag)
        with pytest.raises(error.UidConflictError) as exc_info:
            self._run(event.save())
        assert isinstance(exc_info.value, error.ETagMismatchError) == (
            status == 412 and etag is not None
        )
        assert isinstance(exc_info.value, error.PutError)
        assert exc_info.value.preconditions == ["{urn:ietf:params:xml:ns:caldav}no-uid-conflict"]
        assert exc_info.value.body
        assert exc_info.value.href == "/dav/user/mycal/other.ics"
        assert [m for m, _ in sent] == ["PUT"]

    def test_uid_conflict_href_is_optional(self) -> None:
        """The holder's href is only a "may": none is not an error."""
        for body in (None, b"", b"<<<", b"<html/>", UNIQUE_SCHEDULING_BODY, LOCK_TOKEN_BODY):
            assert error.UidConflictError("/x", body=body).href is None

    def test_uid_conflict_href_variants(self) -> None:
        """str bodies, unique-scheduling-object-resource (RFC 6638), blank
        hrefs and surrounding whitespace."""
        ns = b'<D:error xmlns:D="DAV:" xmlns:C="urn:ietf:params:xml:ns:caldav">'
        for tag in (b"no-uid-conflict", b"unique-scheduling-object-resource"):
            body = ns + b"<C:" + tag + b"><D:href> </D:href><D:href> /b.ics </D:href></C:" + tag
            body += b"></D:error>"
            assert error.UidConflictError("/x", body=body).href == "/b.ics"
        assert error.UidConflictError("/x", body=NO_UID_CONFLICT_BODY.decode()).href == (
            "/dav/user/mycal/other.ics"
        )

    def test_put_412_uid_conflict_with_schedule_tag(self, base) -> None:
        client, _ = self._client(base, 412, NO_UID_CONFLICT_BODY)
        event = self._event(client)
        event.props[cdav.ScheduleTag.tag] = '"stag-1"'
        with pytest.raises(error.UidConflictError) as exc_info:
            self._run(event.save())
        assert isinstance(exc_info.value, error.ScheduleTagMismatchError)

    def test_put_409_without_precondition_is_not_retried(self, base) -> None:
        client, sent = self._client(base, 409)
        event = self._event(client)
        with pytest.raises(error.PutError) as exc_info:
            self._run(event.save())
        assert not isinstance(exc_info.value, error.UidConflictError)
        assert [m for m, _ in sent] == ["PUT"]

    @mock.patch("caldav.davclient.requests.Session.request")
    def test_put_403_body_reaches_uid_conflict(self, mocked) -> None:
        """End to end: a real 403 body goes through the client's
        AuthorizationError into a UidConflictError that still is one."""
        r = mock.MagicMock()
        r.status_code = 403
        r.headers = {"Content-Type": "application/xml"}
        r.reason = "Forbidden"
        r.content = UNIQUE_SCHEDULING_BODY
        r.text = UNIQUE_SCHEDULING_BODY.decode()
        mocked.return_value = r
        client = DAVClient(url="http://cal.example.com/dav/", username="u", password="p")
        event = self._event(client)
        with pytest.raises(error.UidConflictError) as exc_info:
            event.save()
        assert isinstance(exc_info.value, error.AuthorizationError)
        assert exc_info.value.body == UNIQUE_SCHEDULING_BODY
        assert exc_info.value.preconditions == [
            "{urn:ietf:params:xml:ns:caldav}unique-scheduling-object-resource"
        ]

    def test_put_403_unique_scheduling_object_resource(self, base) -> None:
        """A 403 is raised by the client as AuthorizationError; save() turns
        it into a UidConflictError when it names a UID precondition."""
        tag = "{urn:ietf:params:xml:ns:caldav}unique-scheduling-object-resource"
        exc = error.AuthorizationError(
            url=self.URL + "ev1.ics",
            reason="Forbidden",
            preconditions=[tag],
            body=UNIQUE_SCHEDULING_BODY,
        )
        client, sent = self._client(base, 403, exc=exc)
        event = self._event(client)
        with pytest.raises(error.UidConflictError) as exc_info:
            self._run(event.save())
        assert isinstance(exc_info.value, error.AuthorizationError)
        assert exc_info.value.preconditions == [tag]
        assert exc_info.value.body == UNIQUE_SCHEDULING_BODY
        assert [m for m, _ in sent] == ["PUT"]

    def test_put_403_without_uid_precondition_stays_authorization_error(self, base) -> None:
        exc = error.AuthorizationError(url=self.URL + "ev1.ics", reason="Forbidden")
        client, _ = self._client(base, 403, exc=exc)
        event = self._event(client)
        with pytest.raises(error.AuthorizationError):
            self._run(event.save())

    def test_put_412_plain_is_still_etag_mismatch(self, base) -> None:
        client, _ = self._client(base, 412)
        event = self._event(client, '"etag-a"')
        with pytest.raises(error.ETagMismatchError) as exc_info:
            self._run(event.save())
        assert exc_info.value.preconditions == []

    def test_delete_412_keeps_preconditions(self, base) -> None:
        client, _ = self._client(base, 412, LOCK_TOKEN_BODY)
        event = self._event(client, '"etag-a"')
        with pytest.raises(error.ETagMismatchError) as exc_info:
            self._run(event.delete(if_match=True))
        assert exc_info.value.preconditions == ["{DAV:}lock-token-submitted"]

    def test_report_412_falls_back_without_disable_fallback(self, base) -> None:
        """Not an AuthorizationError, so the fallback still runs."""
        client, _ = self._client(base, 412, VALID_SYNC_TOKEN_BODY)
        calendar = Calendar(client, url=self.URL)
        if base is DAVClient:
            search = mock.patch.object(Calendar, "search", return_value=[])
        else:

            async def no_objects(*args, **kwargs):
                return []

            search = mock.patch.object(Calendar, "search", side_effect=no_objects)
        with search as mocked_search:
            result = self._run(calendar.get_objects_by_sync_token("tok-1"))
        mocked_search.assert_called_once()
        assert result.sync_token.startswith("fake-")

    def _response(self, client, status, body=MKCALENDAR_BODY):
        resp = mock.MagicMock()
        resp.status_code = status
        resp.reason = "whatever"
        resp.headers = {"Content-Type": "application/xml"}
        resp.content = body
        resp.text = body.decode()
        return DAVResponse(resp, client)

    @pytest.mark.parametrize("method", ["mkcalendar", "mkcol"])
    def test_mkcalendar_failure_keeps_preconditions(self, method) -> None:
        from caldav.collection import _assert_created

        response = self._response(DAVClient(url=self.URL), 403)
        with pytest.raises(error.exception_by_method[method]) as exc_info:
            _assert_created(response, method)
        assert exc_info.value.preconditions == [MKCALENDAR_TAG]
        assert exc_info.value.body

    @pytest.mark.parametrize("status", ["200 OK", "403 Forbidden"])
    def test_proppatch_checks_each_property(self, base, status) -> None:
        body = (
            '<multistatus xmlns="DAV:"><response><href>/cal/</href>'
            "<propstat><prop><displayname/></prop><status>HTTP/1.1 200 OK</status></propstat>"
            f"<propstat><prop><calendar-description xmlns='urn:ietf:params:xml:ns:caldav'/></prop><status>HTTP/1.1 {status}</status>"
            "</propstat></response></multistatus>"
        ).encode()
        client, sent = self._client(base, 207, body)
        cal = Calendar(client, url=self.URL)
        props = [dav.DisplayName("new"), cdav.CalendarDescription("overview")]
        if status.startswith("200"):
            assert self._run(cal.set_properties(props)) is cal
        else:
            with pytest.raises(error.PropsetError):
                self._run(cal.set_properties(props))
        assert [method for method, _ in sent] == ["PROPPATCH"]

    def test_proppatch_failure_keeps_preconditions(self) -> None:
        client = DAVClient(url=self.URL)
        with pytest.raises(error.PropsetError) as exc_info:
            Calendar(client, url=self.URL)._post_set_properties(self._response(client, 409))
        assert exc_info.value.preconditions == [MKCALENDAR_TAG]

    @pytest.mark.parametrize("status,cls", [(404, error.NotFoundError), (409, error.PropfindError)])
    def test_propfind_failure_keeps_preconditions(self, status, cls) -> None:
        from caldav.base_client import _raise_unless_propfind_ok

        with pytest.raises(cls) as exc_info:
            _raise_unless_propfind_ok(self._response(DAVClient(url=self.URL), status))
        assert exc_info.value.preconditions == [MKCALENDAR_TAG]

    def test_principal_search_failure_keeps_preconditions(self, base) -> None:
        client, _ = self._client(base, 403, MKCALENDAR_BODY)
        with pytest.raises(error.ReportError) as exc_info:
            self._run(client.search_principals())
        assert exc_info.value.preconditions == [MKCALENDAR_TAG]
        ## the message format of earlier versions is kept
        assert " - <?xml" in str(exc_info.value)


EMPTY_MULTISTATUS = b'<?xml version="1.0" encoding="utf-8"?>\n<D:multistatus xmlns:D="DAV:"/>'


class _SaveRequests:
    """Records the requests of a save() against a mocked server, sync
    and async."""

    URL = "http://cal.example.com/dav/user/mycal/"

    @pytest.fixture(params=["sync", "async"])
    def base(self, request):
        if request.param == "sync":
            return DAVClient
        from caldav.async_davclient import AsyncDAVClient

        return AsyncDAVClient

    def _client(
        self,
        base,
        put_status=201,
        put_body=b"",
        features=None,
        exc=None,
        report=EMPTY_MULTISTATUS,
        get_status=None,
    ):
        sent = []
        client = base(url="http://cal.example.com/dav/", features=features)

        def request(url, method="GET", body_=None, headers=None):
            method = method.upper()
            sent.append((method, {k.lower(): v for k, v in (headers or {}).items()}))
            if method == "PUT":
                if exc is not None:
                    raise exc
                status, body = put_status, put_body
            elif method == "GET" and get_status is not None:
                status, body = get_status, b""
            else:
                status, body = 207, report
            resp = mock.MagicMock()
            resp.status_code = status
            resp.reason = "whatever"
            resp.headers = {"Content-Type": "application/xml"} if body else {}
            resp.content = body
            resp.text = body.decode()
            return DAVResponse(resp, client)

        if base is DAVClient:
            client.request = lambda url, method="GET", body="", headers=None: request(
                url, method, body, headers
            )
        else:

            async def async_request(url, method="GET", body="", headers=None):
                return request(url, method, body, headers)

            client.request = async_request
        return client, sent

    def _event(self, client, data=ev1, etag=None):
        cal = Calendar(client, url=self.URL)
        event = Event(client, data=data, parent=cal)
        if etag:
            event.url = URL(self.URL + "ev1.ics")
            event.props[dav.GetEtag.tag] = etag
        return event

    _run = staticmethod(TestPreconditionsOnOtherStatuses._run)


SERIES = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Example Corp.//CalDAV Client//EN
BEGIN:VEVENT
UID:daily
DTSTAMP:20260101T000000Z
DTSTART:20260105T080000Z
DTEND:20260105T090000Z
SEQUENCE:2
RRULE:FREQ=DAILY
SUMMARY:daily
END:VEVENT
BEGIN:VEVENT
UID:daily
DTSTAMP:20260101T000000Z
RECURRENCE-ID:20260107T080000Z
DTSTART:20260107T100000Z
DTEND:20260107T110000Z
SUMMARY:moved
END:VEVENT
END:VCALENDAR
"""


def _occurrence(series: str, rid: str) -> str:
    """An occurrence as search(expand=True) returns it."""
    return (
        series.split("BEGIN:VEVENT")[0]
        + "BEGIN:VEVENT\nUID:daily\nDTSTAMP:20260101T000000Z\n"
        + f"RECURRENCE-ID:{rid}\nDTSTART:{rid}\nSUMMARY:daily\nEND:VEVENT\nEND:VCALENDAR\n"
    )


def _multistatus(data: str) -> bytes:
    """A REPORT answer holding ``data`` at daily.ics."""
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<D:multistatus xmlns:D="DAV:" xmlns:C="urn:ietf:params:xml:ns:caldav">'
        "<D:response><D:href>/dav/user/mycal/daily.ics</D:href><D:propstat><D:prop>"
        f'<D:getetag>"e1"</D:getetag><C:calendar-data>{data}</C:calendar-data></D:prop>'
        "<D:status>HTTP/1.1 200 OK</D:status></D:propstat></D:response>"
        "</D:multistatus>"
    ).encode()


class TestCancel(_SaveRequests):
    """cancel() sets STATUS:CANCELLED and saves; on an occurrence, only
    that occurrence is cancelled (issue
    https://github.com/python-caldav/caldav/issues/598)."""

    def _series_client(self, base, series=SERIES):
        sent = []
        client = base(url="http://cal.example.com/dav/")
        statuses = {"GET": 200, "REPORT": 207, "PUT": 204}

        def request(url, method="GET", body="", headers=None):
            method = method.upper()
            sent.append((method, body))
            resp = mock.MagicMock()
            resp.status_code = statuses[method]
            resp.reason = "whatever"
            ## save() of an occurrence finds the series by its UID
            content = {"GET": series.encode(), "REPORT": _multistatus(series)}.get(method, b"")
            content_type = "text/calendar" if method == "GET" else "application/xml"
            ## a plain dict: the key is spelled as the client looks it up
            resp.headers = {"Content-Type": content_type, "Etag": '"e1"'} if content else {}
            resp.content = content
            resp.text = content.decode()
            return DAVResponse(resp, client)

        if base is DAVClient:
            client.request = lambda url, method="GET", body="", headers=None: request(
                url, method, body, headers
            )
        else:

            async def async_request(url, method="GET", body="", headers=None):
                return request(url, method, body, headers)

            client.request = async_request
        return client, sent

    def _instance(self, client, data):
        cal = Calendar(client, url=self.URL)
        return Event(client, data=data, parent=cal, url=self.URL + "daily.ics")

    def _put(self, sent):
        [body] = [body for method, body in sent if method == "PUT"]
        return icalendar.Calendar.from_ical(to_normal_str(body))

    def test_cancel_occurrence(self, base) -> None:
        client, sent = self._series_client(base)
        occurrence = self._instance(client, _occurrence(SERIES, "20260106T080000Z"))
        self._run(occurrence.cancel())
        master, override, cancelled = self._put(sent).walk("VEVENT")
        assert "EXDATE" not in master and "STATUS" not in master
        assert str(override["SUMMARY"]) == "moved"
        assert str(cancelled["STATUS"]) == "CANCELLED"
        assert cancelled["RECURRENCE-ID"].dt == datetime(2026, 1, 6, 8, tzinfo=timezone.utc)

    def test_cancel_series_cancels_overrides(self, base) -> None:
        """An override replaces its occurrence, so it is cancelled too."""
        client, sent = self._series_client(base)
        self._run(self._instance(client, SERIES).cancel())
        assert [str(x["STATUS"]) for x in self._put(sent).walk("VEVENT")] == [
            "CANCELLED",
            "CANCELLED",
        ]

    def test_cancel_replaces_status(self, base) -> None:
        client, sent = self._series_client(base)
        single = (
            SERIES.split("RRULE:FREQ=DAILY\n")[0] + "STATUS:CONFIRMED\nEND:VEVENT\nEND:VCALENDAR\n"
        )
        self._run(self._instance(client, single).cancel())
        [event] = self._put(sent).walk("VEVENT")
        assert event.to_ical().count(b"STATUS") == 1
        assert str(event["STATUS"]) == "CANCELLED"


class TestNoOverwriteIfNoneMatch(_SaveRequests):
    """save(no_overwrite=True) sends If-None-Match: * (RFC 9110 section
    13.1.2), so the server refuses an overwrite of the same URL in the
    same request.  The UID search before the PUT is only skipped where
    the server is known to refuse the UID under another URL as well
    (CALDAV:no-uid-conflict, RFC 4791 section 5.3.2.1)."""

    NO_UID_CONFLICT = {"save.no-uid-conflict": {"support": "full"}}

    def test_search_kept_by_default(self, base) -> None:
        """Whether the server refuses the UID under another URL is not
        known, so the search stays; the PUT is guarded all the same."""
        client, sent = self._client(base)
        self._run(self._event(client).save(no_overwrite=True))
        assert [m for m, _ in sent] == ["REPORT", "PUT"]
        assert sent[-1][1]["if-none-match"] == "*"

    def test_search_skipped_where_no_uid_conflict_holds(self, base) -> None:
        client, sent = self._client(base, features=self.NO_UID_CONFLICT)
        self._run(self._event(client).save(no_overwrite=True))
        assert [m for m, _ in sent] == ["PUT"]
        assert sent[-1][1]["if-none-match"] == "*"

    @pytest.mark.parametrize("support", ["unsupported", "broken", "ungraceful"])
    def test_uid_lookup_kept_where_uid_search_fails(self, base, support) -> None:
        """If-None-Match only guards the URL: without no-uid-conflict a
        UID under another filename must still be looked for, by GET and
        a scan where the UID search itself fails."""
        client, sent = self._client(base, features={"search.text.uid": {"support": support}})
        self._run(self._event(client).save(no_overwrite=True))
        assert [m for m, _ in sent] == ["GET", "REPORT", "PUT"]
        assert sent[-1][1]["if-none-match"] == "*"

    def test_plain_save_sends_no_if_none_match(self, base) -> None:
        client, sent = self._client(base, features=self.NO_UID_CONFLICT)
        self._run(self._event(client).save())
        assert "if-none-match" not in sent[-1][1]

    def test_412_raises_consistency_error(self, base) -> None:
        client, sent = self._client(base, put_status=412, features=self.NO_UID_CONFLICT)
        with pytest.raises(error.ConsistencyError):
            self._run(self._event(client).save(no_overwrite=True))
        assert [m for m, _ in sent] == ["PUT"]

    def test_loaded_object_sends_only_if_none_match(self, base) -> None:
        """If-Match with the cached ETag would contradict If-None-Match: *."""
        client, sent = self._client(base, put_status=412, features=self.NO_UID_CONFLICT)
        event = self._event(client, etag='"etag-a"')
        with pytest.raises(error.ConsistencyError):
            self._run(event.save(no_overwrite=True))
        assert sent[-1][1]["if-none-match"] == "*"
        assert "if-match" not in sent[-1][1]
        assert "if-schedule-tag-match" not in sent[-1][1]

    @pytest.mark.parametrize("status", [409, 412])
    def test_uid_conflict_is_also_consistency_error(self, base, status) -> None:
        """The same UID under another URL: before, the search found it and
        ConsistencyError was raised, so handlers for that keep working."""
        client, sent = self._client(
            base, put_status=status, put_body=NO_UID_CONFLICT_BODY, features=self.NO_UID_CONFLICT
        )
        with pytest.raises(error.UidConflictError) as exc_info:
            self._run(self._event(client).save(no_overwrite=True))
        assert isinstance(exc_info.value, error.ConsistencyError)
        assert exc_info.value.preconditions == ["{urn:ietf:params:xml:ns:caldav}no-uid-conflict"]
        assert exc_info.value.status == status
        assert [m for m, _ in sent] == ["PUT"]

    def test_403_uid_conflict_is_also_consistency_error(self, base) -> None:
        tag = "{urn:ietf:params:xml:ns:caldav}unique-scheduling-object-resource"
        exc = error.AuthorizationError(
            url=self.URL + "ev1.ics",
            reason="Forbidden",
            preconditions=[tag],
            body=UNIQUE_SCHEDULING_BODY,
            status=403,
        )
        client, _ = self._client(base, features=self.NO_UID_CONFLICT, exc=exc)
        with pytest.raises(error.UidConflictError) as exc_info:
            self._run(self._event(client).save(no_overwrite=True))
        assert isinstance(exc_info.value, error.ConsistencyError)
        ## ... and still what earlier versions raised (issue #756)
        assert isinstance(exc_info.value, error.AuthorizationError)
        assert exc_info.value.status == 403

    def test_uid_found_elsewhere_by_search_is_uid_conflict(self, base) -> None:
        """Issue https://github.com/python-caldav/caldav/issues/806: where
        caldav searches for the UID itself, a hit under another URL is the
        same UidConflictConsistencyError the server's precondition gives."""
        client, sent = self._client(base, report=EV1_MULTISTATUS)
        with pytest.raises(error.UidConflictConsistencyError):
            self._run(self._event(client).save(no_overwrite=True))
        assert [m for m, _ in sent] == ["REPORT"]

    def test_uid_found_at_own_url_by_search_is_plain_consistency_error(self, base) -> None:
        """The object found is the one at the URL to save to: the name is
        taken, as with a 412 to If-None-Match: *, not a UID conflict."""
        client, sent = self._client(base, report=EV1_MULTISTATUS)
        event = self._event(client)
        event.url = URL(self.URL + "ev1.ics")
        with pytest.raises(error.ConsistencyError) as exc_info:
            self._run(event.save(no_overwrite=True))
        assert not isinstance(exc_info.value, error.UidConflictError)

    def test_server_ignoring_if_none_match_keeps_search(self, base) -> None:
        """Where If-None-Match: * is known to overwrite (Zimbra, SOGo) the
        header is not sent.  Where the server may also take a duplicate
        UID, the old search-then-PUT is kept."""
        features = {
            "save.if-none-match": {"support": "unsupported"},
            "save.no-uid-conflict": {"support": "unsupported"},
        }
        client, sent = self._client(base, features=features)
        self._run(self._event(client).save(no_overwrite=True))
        assert [m for m, _ in sent] == ["REPORT", "PUT"]
        assert "if-none-match" not in sent[-1][1]

    IGNORES_IF_NONE_MATCH = {"save.if-none-match": {"support": "unsupported"}}

    @pytest.mark.parametrize("support", ["full", "quirk", "ungraceful"])
    def test_server_ignoring_if_none_match_gets_url(self, base, support) -> None:
        """Where the server refuses a duplicate UID, only the URL needs
        guarding, and a GET of it does that instead of the search."""
        features = self.IGNORES_IF_NONE_MATCH | {"save.no-uid-conflict": {"support": support}}
        client, sent = self._client(base, features=features, get_status=404)
        self._run(self._event(client).save(no_overwrite=True))
        assert [m for m, _ in sent] == ["GET", "PUT"]
        assert "if-none-match" not in sent[-1][1]

    def test_server_ignoring_if_none_match_url_taken(self, base) -> None:
        features = self.IGNORES_IF_NONE_MATCH | self.NO_UID_CONFLICT
        client, sent = self._client(base, features=features, get_status=200)
        with pytest.raises(error.ConsistencyError) as exc_info:
            self._run(self._event(client).save(no_overwrite=True))
        assert not isinstance(exc_info.value, error.UidConflictError)
        assert [m for m, _ in sent] == ["GET"]

    def test_server_ignoring_if_none_match_unstable_url_keeps_search(self, base) -> None:
        """Zimbra: a GET of a constructed URL may 404 on an existing object."""
        features = (
            self.IGNORES_IF_NONE_MATCH
            | self.NO_UID_CONFLICT
            | {"save-load.stable-url": {"support": "unsupported"}}
        )
        client, sent = self._client(base, features=features)
        self._run(self._event(client).save(no_overwrite=True))
        assert [m for m, _ in sent] == ["REPORT", "PUT"]

    @pytest.mark.parametrize("get_status", [403, 500])
    def test_server_ignoring_if_none_match_get_fails(self, base, get_status) -> None:
        """A GET that does not find the object does not stop the save."""
        features = self.IGNORES_IF_NONE_MATCH | self.NO_UID_CONFLICT
        client, sent = self._client(base, features=features, get_status=get_status)
        self._run(self._event(client).save(no_overwrite=True))
        assert [m for m, _ in sent] == ["GET", "PUT"]

    def test_server_ignoring_if_none_match_recurrence_instance_searches(self, base) -> None:
        features = self.IGNORES_IF_NONE_MATCH | self.NO_UID_CONFLICT
        client, sent = self._client(base, features=features, get_status=404)
        instance = ev1.replace("DTSTART", "RECURRENCE-ID:20060714T170000Z\nDTSTART", 1)
        self._run(
            self._event(client, data=instance).save(no_overwrite=True, only_this_recurrence=None)
        )
        assert [m for m, _ in sent][0] == "REPORT"
        assert "GET" not in [m for m, _ in sent]

    def test_no_create_etag_uid_conflict_stays_etag_mismatch(self, base) -> None:
        """Issue https://github.com/python-caldav/caldav/issues/756: a 412
        no-uid-conflict to If-Match is still an ETagMismatchError."""
        client, sent = self._client(
            base,
            put_status=412,
            put_body=NO_UID_CONFLICT_BODY,
            features=self.NO_UID_CONFLICT,
            report=EV1_MULTISTATUS,
        )
        event = self._event(client, etag='"etag-a"')
        with pytest.raises(error.UidConflictError) as exc_info:
            self._run(event.save(no_create=True))
        assert isinstance(exc_info.value, error.ETagMismatchError)

    def test_search_missing_a_duplicate_server_refusal_is_consistency_error(self, base) -> None:
        """Zimbra: no wildcard and an unstable URL, so the search runs.
        A duplicate it misses (a race, a lazy index) is refused by the
        server, and that is still the ConsistencyError no_overwrite gives."""
        features = (
            self.IGNORES_IF_NONE_MATCH
            | self.NO_UID_CONFLICT
            | {"save-load.stable-url": {"support": "unsupported"}}
        )
        client, sent = self._client(
            base, put_status=409, put_body=NO_UID_CONFLICT_BODY, features=features
        )
        with pytest.raises(error.UidConflictConsistencyError):
            self._run(self._event(client).save(no_overwrite=True))
        assert [m for m, _ in sent] == ["REPORT", "PUT"]

    def test_no_create_search_path_uid_conflict_is_consistency_error(self, base) -> None:
        """save(no_create=True) where If-Match: * cannot be used searches;
        the server's refusal of the UID is a ConsistencyError there too."""
        features = {"save-load.mutable.if-match-wildcard": {"support": "unsupported"}}
        client, sent = self._client(
            base,
            put_status=409,
            put_body=NO_UID_CONFLICT_BODY,
            features=features,
            report=EV1_MULTISTATUS,
        )
        with pytest.raises(error.UidConflictConsistencyError):
            self._run(self._event(client).save(no_create=True))
        assert [m for m, _ in sent] == ["REPORT", "PUT"]

    def test_server_ignoring_if_none_match_uid_conflict_is_consistency_error(self, base) -> None:
        """No wildcard goes out, but no_overwrite was asked for: the
        server's refusal is still the ConsistencyError the search gave."""
        features = self.IGNORES_IF_NONE_MATCH | self.NO_UID_CONFLICT
        client, sent = self._client(
            base, put_status=409, put_body=NO_UID_CONFLICT_BODY, features=features, get_status=404
        )
        with pytest.raises(error.UidConflictConsistencyError):
            self._run(self._event(client).save(no_overwrite=True))

    def test_recurrence_instance_keeps_search(self, base) -> None:
        """A recurrence instance is merged into its master, which the PUT
        then overwrites - only the search can refuse that."""
        client, sent = self._client(base, features=self.NO_UID_CONFLICT)
        instance = ev1.replace("DTSTART", "RECURRENCE-ID:20060714T170000Z\nDTSTART", 1)
        self._run(
            self._event(client, data=instance).save(no_overwrite=True, only_this_recurrence=None)
        )
        assert [m for m, _ in sent][0] == "REPORT"
        assert sent[-1][1]["if-none-match"] == "*"

    @pytest.mark.parametrize("server", ["zimbra_8_8", "zimbra_10_1", "sogo"])
    def test_hints_of_servers_overwriting(self, server) -> None:
        from caldav import compatibility_hints
        from caldav.compatibility_hints import FeatureSet

        fs = FeatureSet(getattr(compatibility_hints, server))
        assert not fs.is_supported("save.if-none-match")

    def test_if_none_match_default_full_no_uid_conflict_default_unknown(self) -> None:
        from caldav.compatibility_hints import FeatureSet

        fs = FeatureSet()
        assert fs.is_supported("save.if-none-match")
        assert not fs.is_supported("save.no-uid-conflict")

    def test_200_is_success_without_retry(self, base) -> None:
        """A 200 is a successful PUT (RFC 9110 section 9.3.4).  Retrying it
        would resend If-None-Match: *, which the object the first PUT
        stored then refuses: the caller's own save would read as a
        conflict."""
        client, sent = self._client(base, put_status=200, features=self.NO_UID_CONFLICT)
        self._run(self._event(client).save(no_overwrite=True))
        assert [m for m, _ in sent] == ["PUT"]

    def test_plain_save_200_is_success_without_retry(self, base) -> None:
        client, sent = self._client(base, put_status=200, features=self.NO_UID_CONFLICT)
        self._run(self._event(client).save())
        assert [m for m, _ in sent] == ["PUT"]

    def test_failure_not_retried_with_wildcard(self, base) -> None:
        """A 5xx may come after the object was written, so a retry with
        If-None-Match: * could be refused by the caller's own object."""
        client, sent = self._client(base, put_status=500, features=self.NO_UID_CONFLICT)
        with pytest.raises(error.PutError):
            self._run(self._event(client).save(no_overwrite=True))
        assert [m for m, _ in sent] == ["PUT"]

    def test_plain_save_bad_request_not_retried(self, base) -> None:
        client, sent = self._client(base, put_status=400, features=self.NO_UID_CONFLICT)
        with pytest.raises(error.PutError):
            self._run(self._event(client).save())
        assert [m for m, _ in sent] == ["PUT"]


EV1_MULTISTATUS = (
    '<?xml version="1.0" encoding="utf-8"?>\n'
    '<D:multistatus xmlns:D="DAV:" xmlns:C="urn:ietf:params:xml:ns:caldav">'
    "<D:response><D:href>/dav/user/mycal/ev1.ics</D:href><D:propstat><D:prop>"
    '<D:getetag>"etag-a"</D:getetag><C:calendar-data>'
    + ev1
    + "</C:calendar-data></D:prop><D:status>HTTP/1.1 200 OK</D:status>"
    "</D:propstat></D:response></D:multistatus>"
).encode()


class TestUidConflictBareStatus(_SaveRequests):
    """A server refusing a duplicate UID without the CALDAV:no-uid-conflict
    precondition (RFC 4791 section 5.3.2.1), but with a status the tester
    has confirmed (save.no-uid-conflict 'quirk', extra keys 'status' and
    'precondition').  Such a status alone is no proof, so the library
    reads it as a UID conflict only when a GET finds nothing at the URL."""

    ## Bedework: 403 CALDAV:no-uid-conflict to a plain PUT, a bare 412
    ## when it carries If-None-Match: *
    BEDEWORK = {
        "save.no-uid-conflict": {"support": "full"},
        "save.no-uid-conflict.if-none-match": {
            "support": "quirk",
            "status": 412,
            "precondition": False,
        },
    }
    BARE_409 = {"save.no-uid-conflict": {"support": "quirk", "status": 409, "precondition": False}}

    def test_search_skipped(self, base) -> None:
        client, sent = self._client(base, features=self.BEDEWORK)
        self._run(self._event(client).save(no_overwrite=True))
        assert [m for m, _ in sent] == ["PUT"]
        assert sent[-1][1]["if-none-match"] == "*"

    def test_search_skipped_where_ungraceful(self, base) -> None:
        """The server refuses the duplicate, if not recognisably: no
        duplicate can be stored, so the search adds nothing."""
        features = {"save.no-uid-conflict": {"support": "ungraceful"}}
        client, sent = self._client(base, features=features)
        self._run(self._event(client).save(no_overwrite=True))
        assert [m for m, _ in sent] == ["PUT"]

    def test_bare_412_and_no_object_at_url_is_uid_conflict(self, base) -> None:
        client, sent = self._client(base, put_status=412, features=self.BEDEWORK, get_status=404)
        with pytest.raises(error.UidConflictConsistencyError) as exc_info:
            self._run(self._event(client).save(no_overwrite=True))
        assert exc_info.value.status == 412
        assert [m for m, _ in sent] == ["PUT", "GET"]

    def test_bare_412_and_object_at_url_is_url_taken(self, base) -> None:
        client, sent = self._client(base, put_status=412, features=self.BEDEWORK, get_status=200)
        with pytest.raises(error.ConsistencyError) as exc_info:
            self._run(self._event(client).save(no_overwrite=True))
        assert not isinstance(exc_info.value, error.UidConflictError)

    def test_plain_save_bare_409_is_uid_conflict(self, base) -> None:
        client, sent = self._client(base, put_status=409, features=self.BARE_409, get_status=404)
        with pytest.raises(error.UidConflictError) as exc_info:
            self._run(self._event(client).save())
        assert not isinstance(exc_info.value, error.ConsistencyError)
        assert exc_info.value.status == 409
        ## No retry with cleaned-up data: that cannot free the UID
        assert [m for m, _ in sent] == ["PUT", "GET"]

    def test_plain_save_bare_409_and_object_at_url_one_get(self, base) -> None:
        client, sent = self._client(base, put_status=409, features=self.BARE_409, get_status=200)
        with pytest.raises(error.PutError):
            self._run(self._event(client).save())
        assert [m for m, _ in sent] == ["PUT", "GET"]

    def test_raw_data_bare_409_is_uid_conflict(self, base) -> None:
        client, sent = self._client(base, put_status=409, features=self.BARE_409, get_status=404)
        event = self._event(client)
        with pytest.raises(error.UidConflictError):
            self._run(event.save(raw_data=ev1.encode()))
        assert [m for m, _ in sent] == ["PUT", "GET"]

    def test_icloud_profile_skips_search(self, base) -> None:
        """Only the .if-none-match child is known for iCloud."""
        from caldav import compatibility_hints

        client, sent = self._client(base, features=compatibility_hints.icloud)
        self._run(self._event(client).save(no_overwrite=True))
        assert [m for m, _ in sent] == ["PUT"]

    def test_icloud_profile_plain_save_bare_412_is_uid_conflict(self, base) -> None:
        """iCloud refuses a plain PUT of a taken UID with a bare 412 too
        (measured by caldav-server-tester, PR 826)."""
        from caldav import compatibility_hints

        client, sent = self._client(
            base, put_status=412, features=compatibility_hints.icloud, get_status=404
        )
        with pytest.raises(error.UidConflictError) as exc_info:
            self._run(self._event(client).save())
        assert not isinstance(exc_info.value, error.ConsistencyError)
        assert [m for m, _ in sent] == ["PUT", "GET"]

    def test_bare_412_message_does_not_claim_the_url(self, base) -> None:
        """Where the server refuses duplicates unrecognisably, a 412 to
        If-None-Match: * may be about the UID: the message says either."""
        features = {"save.no-uid-conflict": {"support": "ungraceful"}}
        client, sent = self._client(base, put_status=412, features=features)
        with pytest.raises(error.ConsistencyError) as exc_info:
            self._run(self._event(client).save(no_overwrite=True))
        assert "UID" in str(exc_info.value)

    def test_plain_save_bare_409_and_object_at_url_is_put_error(self, base) -> None:
        client, sent = self._client(base, put_status=409, features=self.BARE_409, get_status=200)
        with pytest.raises(error.PutError) as exc_info:
            self._run(self._event(client).save())
        assert not isinstance(exc_info.value, error.UidConflictError)

    def test_no_uid_conflict_where_a_missing_object_is_no_404(self, base) -> None:
        """The GET proves nothing where the server does not answer 404 for
        a missing object (non-existing-raises-not-found.object)."""
        features = self.BARE_409 | {
            "non-existing-raises-not-found.object": {"support": "unsupported"}
        }
        client, sent = self._client(base, put_status=409, features=features, get_status=404)
        with pytest.raises(error.PutError) as exc_info:
            self._run(self._event(client).save())
        assert not isinstance(exc_info.value, error.UidConflictError)
        assert "GET" not in [m for m, _ in sent]

    def test_conditional_save_is_not_read_as_uid_conflict(self, base) -> None:
        """A refused If-Match is about the object at the URL: one deleted
        meanwhile also leaves nothing there for the GET to find."""
        client, sent = self._client(base, put_status=409, features=self.BARE_409, get_status=404)
        with pytest.raises(error.PutError) as exc_info:
            self._run(self._event(client, etag='"etag-a"').save())
        assert not isinstance(exc_info.value, error.UidConflictError)
        assert "GET" not in [m for m, _ in sent]

    def test_other_status_is_not_read_as_uid_conflict(self, base) -> None:
        client, sent = self._client(base, put_status=412, features=self.BARE_409, get_status=404)
        with pytest.raises(error.PutError) as exc_info:
            self._run(self._event(client).save())
        assert not isinstance(exc_info.value, error.UidConflictError)
        assert "GET" not in [m for m, _ in sent]

    @pytest.mark.parametrize(
        "node",
        [
            {"support": "ungraceful"},
            {"support": "quirk", "status": 403, "precondition": False},
        ],
    )
    def test_bare_403_is_not_read_as_uid_conflict(self, base, node) -> None:
        """403 is also what a read-only calendar answers: it may be anything."""
        exc = error.AuthorizationError(
            url=self.URL + "ev1.ics", reason="Forbidden", status=403, body=b""
        )
        client, sent = self._client(
            base, features={"save.no-uid-conflict": node}, exc=exc, get_status=404
        )
        with pytest.raises(error.AuthorizationError) as exc_info:
            self._run(self._event(client).save())
        assert not isinstance(exc_info.value, error.UidConflictError)
        assert "GET" not in [m for m, _ in sent]

    def test_if_none_match_variant_inherits_parent(self) -> None:
        from caldav.compatibility_hints import FeatureSet

        fs = FeatureSet(self.BARE_409)
        node = fs.is_supported("save.no-uid-conflict.if-none-match", return_type=dict)
        assert node["status"] == 409

    @pytest.mark.parametrize("server", ["sogo", "purelymail"])
    def test_href_given_not_inherited_where_unprobed(self, server) -> None:
        """A refusal without the precondition has no href to read: the
        child must not take the parent's level."""
        from caldav import compatibility_hints
        from caldav.compatibility_hints import FeatureSet

        fs = FeatureSet(getattr(compatibility_hints, server))
        assert fs.is_supported("save.no-uid-conflict.href-given", return_type=str) == "unknown"

    @pytest.mark.parametrize("server", ["bedework_3_10_3", "bedework_5_0_0"])
    def test_hints_of_bedework(self, server) -> None:
        from caldav import compatibility_hints
        from caldav.compatibility_hints import FeatureSet

        fs = FeatureSet(getattr(compatibility_hints, server))
        assert fs.is_supported("save.no-uid-conflict", return_type=str) == "full"
        node = fs.is_supported("save.no-uid-conflict.if-none-match", return_type=dict)
        assert (node["support"], node["status"], node["precondition"]) == ("quirk", 412, False)


class TestNoCreateIfMatch(_SaveRequests):
    """save(no_create=True) sends If-Match: * (RFC 9110 section 13.1.1),
    so the server refuses to create a missing object in the same request,
    where save-load.mutable.if-match-wildcard is full.  Elsewhere, and
    when a cached ETag or Schedule-Tag already makes the PUT
    conditional, the UID search before the PUT is kept."""

    def test_if_match_star_replaces_search(self, base) -> None:
        client, sent = self._client(base, put_status=204)
        self._run(self._event(client).save(no_create=True))
        assert [m for m, _ in sent] == ["PUT"]
        assert sent[-1][1]["if-match"] == "*"
        assert "if-none-match" not in sent[-1][1]

    def test_412_raises_consistency_error(self, base) -> None:
        """As the search did when the object was missing."""
        client, sent = self._client(base, put_status=412)
        with pytest.raises(error.ConsistencyError) as exc_info:
            self._run(self._event(client).save(no_create=True))
        assert not isinstance(exc_info.value, error.ETagMismatchError)
        assert "there is no object at" in str(exc_info.value)
        assert [m for m, _ in sent] == ["PUT"]

    @pytest.mark.parametrize("status", [409, 412])
    def test_uid_conflict_is_also_consistency_error(self, base, status) -> None:
        client, sent = self._client(base, put_status=status, put_body=NO_UID_CONFLICT_BODY)
        with pytest.raises(error.UidConflictError) as exc_info:
            self._run(self._event(client).save(no_create=True))
        assert isinstance(exc_info.value, error.ConsistencyError)
        assert [m for m, _ in sent] == ["PUT"]

    def test_failure_not_retried_with_wildcard(self, base) -> None:
        client, sent = self._client(base, put_status=500)
        with pytest.raises(error.PutError):
            self._run(self._event(client).save(no_create=True))
        assert [m for m, _ in sent] == ["PUT"]

    def test_plain_save_sends_no_if_match_star(self, base) -> None:
        client, sent = self._client(base)
        self._run(self._event(client).save())
        assert "if-match" not in sent[-1][1]

    def test_cached_etag_wins_and_search_kept(self, base) -> None:
        """The cached ETag is stricter than '*' and is sent alone; a 412
        to it cannot tell a deleted object from a changed one, so the
        search still decides 'does not exist'."""
        client, sent = self._client(base, put_status=204, report=EV1_MULTISTATUS)
        self._run(self._event(client, etag='"etag-a"').save(no_create=True))
        assert [m for m, _ in sent] == ["REPORT", "PUT"]
        assert sent[-1][1]["if-match"] == '"etag-a"'

    def test_cached_schedule_tag_wins_and_search_kept(self, base) -> None:
        """As with an ETag: If-Schedule-Tag-Match is sent, not '*'."""
        client, sent = self._client(base, put_status=204, report=EV1_MULTISTATUS)
        event = self._event(client)
        event.props[cdav.ScheduleTag.tag] = '"stag-a"'
        self._run(event.save(no_create=True))
        assert [m for m, _ in sent] == ["REPORT", "PUT"]
        assert sent[-1][1]["if-schedule-tag-match"] == '"stag-a"'
        assert "if-match" not in sent[-1][1]

    def test_cached_etag_missing_object_found_by_search(self, base) -> None:
        client, sent = self._client(base)
        with pytest.raises(error.ConsistencyError):
            self._run(self._event(client, etag='"etag-a"').save(no_create=True))
        assert "PUT" not in [m for m, _ in sent]

    def test_weak_etag_gets_if_match_star(self, base) -> None:
        """A weak ETag is never sent (If-Match compares strongly)."""
        client, sent = self._client(base, put_status=204)
        self._run(self._event(client, etag='W/"etag-a"').save(no_create=True))
        assert [m for m, _ in sent] == ["PUT"]
        assert sent[-1][1]["if-match"] == "*"

    @pytest.mark.parametrize("support", ["unsupported", "broken"])
    def test_server_mishandling_if_match_star_keeps_search(self, base, support) -> None:
        """Radicale and Zimbra refuse '*' on an existing object, Bedework
        and SOGo create a missing one: the search-then-PUT stays."""
        features = {"save-load.mutable.if-match-wildcard": {"support": support}}
        client, sent = self._client(base, put_status=204, features=features, report=EV1_MULTISTATUS)
        self._run(self._event(client).save(no_create=True))
        assert [m for m, _ in sent] == ["REPORT", "PUT"]
        assert "if-match" not in sent[-1][1]

    def test_no_uid_raises_before_sending(self, base) -> None:
        client, sent = self._client(base)
        event = self._event(
            client, data=ev1.replace("UID:20010712T182145Z-123401@example.com\n", "")
        )
        with pytest.raises(error.ConsistencyError):
            self._run(event.save(no_create=True))
        assert sent == []

    def test_no_create_and_no_overwrite_never_send_both(self, base) -> None:
        client, sent = self._client(base, features={"save.no-uid-conflict": {"support": "full"}})
        with pytest.raises(error.ConsistencyError):
            self._run(self._event(client).save(no_create=True, no_overwrite=True))
        assert "PUT" not in [m for m, _ in sent]

    def test_recurrence_instance_keeps_search(self, base) -> None:
        """A recurrence instance is merged into its master, which is PUT
        by another save() - only the search can refuse a missing one."""
        client, sent = self._client(base)
        instance = ev1.replace("DTSTART", "RECURRENCE-ID:20060714T170000Z\nDTSTART", 1)
        with pytest.raises(error.ConsistencyError):
            self._run(
                self._event(client, data=instance).save(no_create=True, only_this_recurrence=None)
            )
        assert [m for m, _ in sent] == ["REPORT"]

    @pytest.mark.parametrize("server", ["zimbra_8_8", "zimbra_10_1", "bedework_5_0_0", "sogo"])
    def test_hints_of_servers_mishandling_if_match_star(self, server) -> None:
        from caldav import compatibility_hints
        from caldav.compatibility_hints import FeatureSet

        fs = FeatureSet(getattr(compatibility_hints, server))
        assert not fs.is_supported("save-load.mutable.if-match-wildcard")


class TestRawData:
    """``raw_data`` keeps the calendar data as the server sent it, and
    ``save(raw_data=...)`` sends given bytes unchanged.
    https://github.com/python-caldav/caldav/issues/763"""

    URL = "http://cal.example.com/dav/user/mycal/"
    ## An unusual but valid layout: X- property first, a folded line,
    ## SEQUENCE (no bump expected), a trailing blank that vcal.fix()
    ## strips, a duplicated DTSTAMP that vcal.fix() drops, and CRLF.
    BODY = (
        b"BEGIN:VCALENDAR\r\n"
        b"X-WR-ODD:first\r\n"
        b"PRODID:-//Example//EN\r\n"
        b"VERSION:2.0\r\n"
        b"BEGIN:VEVENT\r\n"
        b"SUMMARY:A folded summary that goes on and on and on and on and o\r\n"
        b" n until it is folded\r\n"
        b"UID:raw-1\r\n"
        b"SEQUENCE:3\r\n"
        b"DTSTAMP:20260101T000000Z\r\n"
        b"DTSTAMP:20260101T000001Z\r\n"
        b"DTSTART:20260102T100000Z\r\n"
        b"X-TRAILING:blank \r\n"
        b"END:VEVENT\r\n"
        b"END:VCALENDAR\r\n"
    )

    @pytest.fixture(params=["sync", "async"])
    def base(self, request):
        if request.param == "sync":
            return DAVClient
        from caldav.async_davclient import AsyncDAVClient

        return AsyncDAVClient

    @staticmethod
    def _run(result):
        import asyncio

        if asyncio.iscoroutine(result):
            return asyncio.run(result)
        return result

    def _calendar(self, base, body=BODY, put_status=204, features=None, get_status=200):
        """A fake server with one object, ``ev1.ics``.  Returns the
        calendar and the (method, headers, body) triples sent."""
        sent = []
        ## &#13; keeps the CR through XML end-of-line normalisation, and
        ## &amp; is an entity the XML parser decodes
        text = body.decode().replace("\r", "&#13;").replace("&", "&amp;")
        text = text.replace("&amp;#13;", "&#13;")
        multistatus = (
            '<d:multistatus xmlns:d="DAV:" xmlns:cal="urn:ietf:params:xml:ns:caldav">'
            "<d:response><d:href>/dav/user/mycal/ev1.ics</d:href><d:propstat><d:prop>"
            '<d:getetag>"etag-r"</d:getetag>'
            f"<cal:calendar-data>{text}</cal:calendar-data>"
            "</d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>"
            "</d:multistatus>"
        ).encode()
        client = base(url="http://cal.example.com/dav/", features=features)

        def request(url, method="GET", body="", headers=None):
            sent.append((method, {k.lower(): v for k, v in (headers or {}).items()}, body))
            resp = mock.MagicMock()
            resp.headers = {}
            if method == "GET" and get_status == 404:
                resp.status_code, resp.reason = 404, "Not Found"
                resp.content = b""
            elif method == "GET":
                resp.status_code, resp.reason = 200, "OK"
                resp.headers = {"Content-Type": "text/calendar", "Etag": '"etag-g"'}
                resp.content = body_get
            elif method == "REPORT":
                resp.status_code, resp.reason = 207, "Multi-Status"
                resp.content = multistatus
            else:
                resp.status_code, resp.reason = put_status, "whatever"
                resp.headers = {"Etag": '"etag-p"'}
                resp.content = b""
            return DAVResponse(resp, client)

        body_get = body
        if base is DAVClient:
            client.request = request
        else:

            async def async_request(*args, **kwargs):
                return request(*args, **kwargs)

            client.request = async_request
        return Calendar(client, url=self.URL), sent

    def _loaded(self, base, **kwargs):
        calendar, sent = self._calendar(base, **kwargs)
        event = self._run(Event(url=self.URL + "ev1.ics", parent=calendar).load())
        sent.clear()
        return event, sent

    def test_load_keeps_the_body(self, base) -> None:
        event, _ = self._loaded(base)
        assert event.raw_data == self.BODY
        assert isinstance(event.raw_data, bytes)
        ## the parsed view is still caldav's normalised copy
        assert event.wire_data != self.BODY
        assert event.etag == '"etag-g"'

    def test_load_keeps_bare_lf_and_odd_bytes(self, base) -> None:
        body = self.BODY.replace(b"\r\n", b"\n").replace(b"blank", b"bl\xc3\xa5nk")
        event, _ = self._loaded(base, body=body)
        assert event.raw_data == body

    def test_raw_data_is_a_snapshot(self, base) -> None:
        event, _ = self._loaded(base)
        event.icalendar_component["SUMMARY"] = "changed"
        event.data = event.data.replace("X-WR-ODD", "X-WR-EVEN")
        with event.edit_icalendar_instance() as cal:
            cal.subcomponents[0]["SUMMARY"] = "changed again"
        assert event.raw_data == self.BODY

    def test_local_object_has_no_raw_data(self) -> None:
        assert Event(data=self.BODY.decode()).raw_data is None
        assert Event(data=self.BODY).raw_data is None

    def test_raw_data_is_read_only(self) -> None:
        with pytest.raises(AttributeError):
            Event(data=self.BODY).raw_data = self.BODY

    def test_search_keeps_calendar_data(self, base) -> None:
        calendar, _ = self._calendar(base)
        (event,) = self._run(calendar.search(event=True))
        ## the text of the calendar-data element, entities decoded
        assert event.raw_data == self.BODY
        assert event.etag == '"etag-r"'

    def test_entities_are_decoded(self, base) -> None:
        body = self.BODY.replace(b"X-WR-ODD:first", b"X-WR-ODD:fish & chips")
        calendar, _ = self._calendar(base, body=body)
        (event,) = self._run(calendar.search(event=True))
        assert event.raw_data == body

    def test_multiget_keeps_calendar_data(self, base) -> None:
        calendar, _ = self._calendar(base)
        (event,) = self._run(calendar.multiget([URL(self.URL + "ev1.ics")]))
        assert event.raw_data == self.BODY

    def test_load_by_multiget_keeps_calendar_data(self, base) -> None:
        calendar, _ = self._calendar(base)
        event = Event(url=self.URL + "ev1.ics", parent=calendar)
        self._run(event.load_by_multiget())
        assert event.raw_data == self.BODY

    def test_batch_load_keeps_calendar_data(self, base) -> None:
        """search() loads objects the server listed without calendar-data
        in one multiget"""
        calendar, _ = self._calendar(base)
        event = Event(url=self.URL + "ev1.ics", parent=calendar)
        if base is DAVClient:
            calendar._batch_load_objects([event])
        else:
            self._run(calendar._async_batch_load_objects([event]))
        assert event.raw_data == self.BODY

    def test_copy_has_no_raw_data(self, base) -> None:
        """A copy is not read from the server; like the ETag, raw_data
        stays with the original"""
        event, _ = self._loaded(base)
        assert event.copy(keep_uid=True).raw_data is None
        assert event.copy().raw_data is None

    def test_xml_body_is_not_kept_twice(self) -> None:
        response = DAVResponse.from_bytes(b'<d:multistatus xmlns:d="DAV:"/>')
        assert response._raw_body == b""
        response = DAVResponse.from_bytes(self.BODY)
        assert response._raw_body == self.BODY

    def test_save_raw_data_sends_the_bytes(self, base) -> None:
        event, sent = self._loaded(base)
        ## bare LF and CRLF mixed: neither is to be touched
        body = self.BODY.replace(b"VERSION:2.0\r\n", b"VERSION:2.0\n")
        self._run(event.save(raw_data=body))
        assert [(m, b) for m, _, b in sent] == [("PUT", body)]
        assert sent[0][1]["if-match"] == '"etag-g"'
        ## the parsed view follows the bytes sent; no SEQUENCE bump
        assert event.icalendar_component["SEQUENCE"] == 3
        assert event.etag == '"etag-p"'

    def test_save_raw_data_wins_over_edits(self, base) -> None:
        event, sent = self._loaded(base)
        event.icalendar_component["SUMMARY"] = "an edit that is discarded"
        self._run(event.save(raw_data=self.BODY))
        assert sent[0][2] == self.BODY
        assert "discarded" not in event.data

    def test_save_clears_raw_data(self, base) -> None:
        event, _ = self._loaded(base)
        self._run(event.save(raw_data=self.BODY))
        assert event.raw_data is None
        event, _ = self._loaded(base)
        self._run(event.save())
        assert event.raw_data is None

    def test_save_raw_data_of_a_new_object(self, base) -> None:
        calendar, sent = self._calendar(base)
        event = Event(parent=calendar)
        self._run(event.save(raw_data=self.BODY))
        assert [(m, b) for m, _, b in sent] == [("PUT", self.BODY)]
        assert str(event.url) == self.URL + "raw-1.ics"
        assert "if-match" not in sent[0][1]

    def test_save_raw_data_does_not_merge_a_recurrence(self, base) -> None:
        calendar, sent = self._calendar(base)
        body = self.BODY.replace(b"SEQUENCE:3\r\n", b"RECURRENCE-ID:20260102T100000Z\r\n")
        event = Event(url=self.URL + "ev1.ics", parent=calendar)
        self._run(event.save(raw_data=body))
        assert [(m, b) for m, _, b in sent] == [("PUT", body)]

    def test_save_raw_data_no_overwrite_sends_if_none_match(self, base) -> None:
        features = {"save.no-uid-conflict": {"support": "full"}}
        calendar, sent = self._calendar(base, put_status=201, features=features)
        event = Event(parent=calendar)
        self._run(event.save(raw_data=self.BODY, no_overwrite=True))
        assert [(m, b) for m, _, b in sent] == [("PUT", self.BODY)]
        assert sent[0][1]["if-none-match"] == "*"

    def test_save_raw_data_no_create_sends_if_match_star(self, base) -> None:
        calendar, sent = self._calendar(base)
        event = Event(url=self.URL + "ev1.ics", parent=calendar)
        self._run(event.save(raw_data=self.BODY, no_create=True))
        assert [(m, b) for m, _, b in sent] == [("PUT", self.BODY)]
        assert sent[0][1]["if-match"] == "*"

    def test_save_raw_data_no_create_412_is_consistency_error(self, base) -> None:
        calendar, sent = self._calendar(base, put_status=412)
        event = Event(url=self.URL + "ev1.ics", parent=calendar)
        with pytest.raises(error.ConsistencyError):
            self._run(event.save(raw_data=self.BODY, no_create=True))
        assert [m for m, _, _ in sent] == ["PUT"]

    def test_save_raw_data_recurrence_no_create_skips_search(self, base) -> None:
        """No merge into a master, so nothing to search for."""
        calendar, sent = self._calendar(base)
        body = self.BODY.replace(b"SEQUENCE:3\r\n", b"RECURRENCE-ID:20260102T100000Z\r\n")
        event = Event(url=self.URL + "ev1.ics", parent=calendar)
        self._run(event.save(raw_data=body, no_create=True))
        assert [(m, b) for m, _, b in sent] == [("PUT", body)]
        assert sent[0][1]["if-match"] == "*"

    def test_save_raw_data_none_is_refused(self, base) -> None:
        """save(raw_data=source.raw_data) with nothing read must not
        turn into a plain save()"""
        event, sent = self._loaded(base)
        with pytest.raises(ValueError):
            self._run(event.save(raw_data=None))
        assert sent == []

    def test_save_raw_data_empty_is_refused(self, base) -> None:
        event, sent = self._loaded(base)
        data = event.data
        with pytest.raises(ValueError):
            self._run(event.save(raw_data=b""))
        assert sent == []
        assert event.data == data

    def test_save_raw_data_not_utf8_is_refused(self, base) -> None:
        event, sent = self._loaded(base)
        with pytest.raises(ValueError, match="UTF-8"):
            self._run(event.save(raw_data=self.BODY.replace(b"on and on", b"\xe6\xf8\xe5")))
        assert sent == []

    def test_save_raw_data_sends_cached_schedule_tag(self, base) -> None:
        event, sent = self._loaded(base)
        event.props[cdav.ScheduleTag.tag] = '"stag-r"'
        self._run(event.save(raw_data=self.BODY))
        assert sent[0][1]["if-schedule-tag-match"] == '"stag-r"'
        assert "if-match" not in sent[0][1]

    def test_save_raw_data_precondition_etag(self, base) -> None:
        event, sent = self._loaded(base)
        event.props[cdav.ScheduleTag.tag] = '"stag-r"'
        self._run(event.save(raw_data=self.BODY, precondition="etag"))
        assert sent[0][1]["if-match"] == '"etag-g"'
        assert "if-schedule-tag-match" not in sent[0][1]

    def test_report_text_is_not_kept_twice(self, base) -> None:
        """The calendar-data text is kept as parsed and encoded on read."""
        calendar, _ = self._calendar(base)
        (event,) = self._run(calendar.multiget([URL(self.URL + "ev1.ics")]))
        assert isinstance(event._raw_data, str)
        assert isinstance(event.raw_data, bytes)

    def test_load_by_uid_fallback_keeps_raw_data(self) -> None:
        calendar, _ = self._calendar(DAVClient, get_status=404)
        found = Event(url=self.URL + "moved.ics", parent=calendar)._keep_raw_data(self.BODY)
        found.data = self.BODY
        calendar.get_object_by_uid = lambda uid: found
        event = Event(url=self.URL + "ev1.ics", parent=calendar, data=self.BODY)
        event.load(only_if_unloaded=False, multiget_fallback=False)
        assert event.raw_data == self.BODY
        assert str(event.url) == self.URL + "moved.ics"

    def test_save_raw_data_must_be_bytes(self, base) -> None:
        calendar, sent = self._calendar(base)
        event = Event(url=self.URL + "ev1.ics", parent=calendar)
        with pytest.raises(TypeError):
            self._run(event.save(raw_data=self.BODY.decode()))
        assert sent == []

    def test_save_raw_data_without_uid_or_url(self, base) -> None:
        calendar, sent = self._calendar(base)
        event = Event(parent=calendar)
        with pytest.raises(ValueError):
            self._run(event.save(raw_data=self.BODY.replace(b"UID:raw-1\r\n", b"")))
        assert sent == []

    def test_save_raw_data_is_not_retried_altered(self, base) -> None:
        calendar, sent = self._calendar(base, put_status=500)
        event = Event(url=self.URL + "ev1.ics", parent=calendar)
        with pytest.raises(error.PutError):
            self._run(event.save(raw_data=self.BODY))
        assert [(m, b) for m, _, b in sent] == [("PUT", self.BODY)]

    def test_save_raw_data_reaches_the_http_session_unchanged(self, base) -> None:
        """The client's own line ending normalisation is skipped too"""
        body = self.BODY.replace(b"VERSION:2.0\r\n", b"VERSION:2.0\n")
        client = base(url="http://cal.example.com/dav/")
        resp = mock.MagicMock()
        resp.status_code, resp.reason = 201, "Created"
        resp.headers = {}
        resp.content = b""
        if base is DAVClient:
            client.session.request = mock.MagicMock(return_value=resp)
        else:
            client.session.request = mock.AsyncMock(return_value=resp)
        event = Event(url=self.URL + "ev1.ics", parent=Calendar(client, url=self.URL))
        self._run(event.save(raw_data=body))
        kwargs = client.session.request.call_args.kwargs
        assert (kwargs.get("data") or kwargs.get("content")) == body


class TestUnquotedGetetag:
    """Ox reports a getetag without its quotes in a multistatus (1-6058-17941),
    while a GET answers with the quoted entity-tag (RFC 9110 section 8.8.3).
    The value is quoted, so an object read either way has the same ETag."""

    XML = """
<multistatus xmlns="DAV:">
  <response>
    <href>/caldav/Mjk1MA/ev1.ics</href>
    <propstat>
      <prop><getetag>{}</getetag></prop>
      <status>HTTP/1.1 200 OK</status>
    </propstat>
  </response>
</multistatus>
"""

    @pytest.mark.parametrize(
        ("sent", "read"),
        [
            ("1-6058-1794140565545", '"1-6058-1794140565545"'),
            ('"abc"', '"abc"'),
            ('W/"abc"', 'W/"abc"'),
            ## Pretty-printed XML: whitespace around a quoted tag is not part of it
            ('\n  "abc"\n', '"abc"'),
            ("\n  abc\n", '"abc"'),
            ## A weak tag left bare stays weak
            ("W/abc", 'W/"abc"'),
        ],
    )
    def test_a_getetag_is_an_entity_tag(self, sent, read) -> None:
        response = MockedDAVResponse(self.XML.format(sent))
        [found] = response.expand_simple_props(props=[dav.GetEtag()]).values()
        assert found[dav.GetEtag.tag] == read
        [result] = MockedDAVResponse(self.XML.format(sent)).parse_propfind()
        assert result.properties[dav.GetEtag.tag] == read
        [result] = MockedDAVResponse(self.XML.format(sent)).parse_calendar_query()
        assert result.etag == read

    @pytest.mark.parametrize("text", ["", "  ", "\n  "])
    def test_an_empty_etag_is_no_etag(self, text) -> None:
        """A pretty-printed empty getetag is read as no ETag at all."""
        from caldav.lib.python_utilities import entity_tag

        assert entity_tag(text) is None
        response = MockedDAVResponse(self.XML.format(text))
        [found] = response.expand_simple_props(props=[dav.GetEtag()]).values()
        assert found.get(dav.GetEtag.tag) is None
        response = MockedDAVResponse(self.XML.format(text))
        [found] = response.expand_simple_props(multi_value_props=[dav.GetEtag()]).values()
        assert found[dav.GetEtag.tag] == []


class TestSearchDropsExceptions:
    """Where ``search.recurrences.exception.in-calendar-data`` is unsupported, a calendar-query
    returns a recurring object without its exceptions, the VEVENTs with a
    RECURRENCE-ID (Bedework 3.10 and 5), while a GET or a multiget has them.
    search() then loads the recurring objects it found again, so the moved
    occurrence is not expanded as a plain one."""

    URL = "http://cal.example.com/dav/user/mycal/"
    MASTER = (
        "BEGIN:VEVENT\r\nUID:series-1\r\nDTSTAMP:20260101T000000Z\r\n"
        "DTSTART:20261101T090000Z\r\nDTEND:20261101T100000Z\r\n"
        "RRULE:FREQ=DAILY;COUNT=5\r\nSUMMARY:R: daily\r\nEND:VEVENT\r\n"
    )
    MOVED = (
        "BEGIN:VEVENT\r\nUID:series-1\r\nDTSTAMP:20260101T000000Z\r\n"
        "RECURRENCE-ID:20261103T090000Z\r\n"
        "DTSTART:20261103T140000Z\r\nDTEND:20261103T150000Z\r\n"
        "SUMMARY:R: moved\r\nEND:VEVENT\r\n"
    )
    ## A one-off event in a zone with summer time: its VTIMEZONE has RRULEs
    ONE_OFF = (
        "BEGIN:VTIMEZONE\r\nTZID:Europe/Berlin\r\nBEGIN:STANDARD\r\n"
        "DTSTART:19701025T030000\r\nRRULE:FREQ=YEARLY;BYMONTH=10;BYDAY=-1SU\r\n"
        "TZOFFSETFROM:+0200\r\nTZOFFSETTO:+0100\r\nEND:STANDARD\r\nBEGIN:DAYLIGHT\r\n"
        "DTSTART:19700329T020000\r\nRRULE:FREQ=YEARLY;BYMONTH=3;BYDAY=-1SU\r\n"
        "TZOFFSETFROM:+0100\r\nTZOFFSETTO:+0200\r\nEND:DAYLIGHT\r\nEND:VTIMEZONE\r\n"
        "BEGIN:VEVENT\r\nUID:one-off\r\nDTSTAMP:20260101T000000Z\r\n"
        "DTSTART;TZID=Europe/Berlin:20261102T100000\r\n"
        "DTEND;TZID=Europe/Berlin:20261102T110000\r\nSUMMARY:once\r\nEND:VEVENT\r\n"
    )
    HEAD = "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//Example//EN\r\n"
    TAIL = "END:VCALENDAR\r\n"
    FEATURES = {
        "search.recurrences.expanded": {"support": "unsupported"},
        "search.recurrences.exception.in-calendar-data": {"support": "unsupported"},
    }

    @pytest.fixture(params=["sync", "async"])
    def base(self, request):
        if request.param == "sync":
            return DAVClient
        from caldav.async_davclient import AsyncDAVClient

        return AsyncDAVClient

    @staticmethod
    def _run(result):
        import asyncio

        if asyncio.iscoroutine(result):
            return asyncio.run(result)
        return result

    @staticmethod
    def _multistatus(data: str | None) -> bytes:
        calendar_data = (
            ""
            if data is None
            else f"<cal:calendar-data>{data.replace(chr(13), '&#13;')}</cal:calendar-data>"
        )
        return (
            '<d:multistatus xmlns:d="DAV:" xmlns:cal="urn:ietf:params:xml:ns:caldav">'
            "<d:response><d:href>/dav/user/mycal/series-1.ics</d:href><d:propstat><d:prop>"
            f'<d:getetag>"etag-1"</d:getetag>{calendar_data}'
            "</d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>"
            "</d:multistatus>"
        ).encode()

    def _calendar(
        self, base, features, query=None, full=None, multiget_fails=False, query_has_data=True
    ):
        """A fake Bedework: the calendar-query answers ``query``, a multiget or GET ``full``."""
        query = self.HEAD + self.MASTER + self.TAIL if query is None else query
        full = self.HEAD + self.MASTER + self.MOVED + self.TAIL if full is None else full
        requests = []
        client = base(url="http://cal.example.com/dav/", features=features)

        def request(url, method="GET", body="", headers=None):
            text = body.decode() if isinstance(body, bytes) else (body or "")
            resp = mock.MagicMock()
            if method == "GET":
                requests.append("get")
                resp.status_code, resp.reason = 200, "OK"
                resp.headers = {"Content-Type": "text/calendar", "Etag": '"etag-g"'}
                resp.content = full.encode()
                return DAVResponse(resp, client)
            assert method == "REPORT", method
            multiget = "calendar-multiget" in text
            requests.append("multiget" if multiget else "query")
            if multiget and multiget_fails:
                resp.status_code, resp.reason = 500, "Internal Server Error"
                resp.headers = {}
                resp.content = b""
                return DAVResponse(resp, client)
            resp.status_code, resp.reason = 207, "Multi-Status"
            resp.headers = {"Content-Type": "text/xml"}
            resp.content = self._multistatus(
                full if multiget else (query if query_has_data else None)
            )
            return DAVResponse(resp, client)

        if base is DAVClient:
            client.request = request
        else:

            async def async_request(*args, **kwargs):
                return request(*args, **kwargs)

            client.request = async_request
        return Calendar(client, url=self.URL), requests

    def _search(self, base, features=None, expand=True, **kwargs):
        search_kwargs = kwargs.pop("search_kwargs", {})
        calendar, requests = self._calendar(
            base, self.FEATURES if features is None else features, **kwargs
        )
        found = self._run(
            calendar.search(
                event=True,
                start=datetime(2026, 11, 1, tzinfo=timezone.utc),
                end=datetime(2026, 11, 8, tzinfo=timezone.utc),
                expand=expand,
                **search_kwargs,
            )
        )
        summaries = sorted(
            (str(c.get("RECURRENCE-ID") and c["RECURRENCE-ID"].dt), str(c["SUMMARY"]))
            for obj in found
            for c in obj.icalendar_instance.walk("VEVENT")
        )
        return summaries, requests

    def test_the_moved_occurrence_is_found(self, base) -> None:
        summaries, requests = self._search(base)
        assert requests == ["query", "multiget"]
        assert ("2026-11-03 09:00:00+00:00", "R: moved") in summaries
        assert ("2026-11-03 09:00:00+00:00", "R: daily") not in summaries
        assert len(summaries) == 5

    def test_no_second_request_elsewhere(self, base) -> None:
        _, requests = self._search(
            base, {"search.recurrences.expanded": {"support": "unsupported"}}
        )
        assert requests == ["query"]

    def test_a_server_expansion_is_not_loaded_again(self, base) -> None:
        """Expanded on the server, each instance carries a RECURRENCE-ID: a
        multiget would swap them for the unexpanded master and exception."""
        instances = "".join(
            "BEGIN:VEVENT\r\nUID:series-1\r\nDTSTAMP:20260101T000000Z\r\n"
            f"RECURRENCE-ID:202611{day:02d}T090000Z\r\n"
            f"DTSTART:202611{day:02d}T{hour}0000Z\r\nDTEND:202611{day:02d}T{hour + 1}0000Z\r\n"
            f"SUMMARY:R: {'moved' if day == 3 else 'daily'}\r\nEND:VEVENT\r\n"
            for day, hour in ((1, 9), (2, 9), (3, 14), (4, 9), (5, 9))
        )
        features = {
            "search.recurrences.expanded": {"support": "full"},
            "search.recurrences.exception.in-calendar-data": {"support": "unsupported"},
        }
        summaries, requests = self._search(
            base,
            features,
            expand=False,
            query=self.HEAD + instances + self.TAIL,
            search_kwargs={"server_expand": True},
        )
        assert requests == ["query"]
        assert ("2026-11-03 09:00:00+00:00", "R: moved") in summaries
        assert len(summaries) == 5

    def test_a_one_off_event_in_a_zone_is_not_loaded_again(self, base) -> None:
        one_off = self.HEAD + self.ONE_OFF + self.TAIL
        summaries, requests = self._search(base, query=one_off, full=one_off)
        assert requests == ["query"]
        assert summaries == [("None", "once")]

    def test_lower_case_names_count(self, base) -> None:
        query = self.HEAD + self.MASTER.replace("RRULE:", "rrule:") + self.TAIL
        _, requests = self._search(base, query=query)
        assert requests == ["query", "multiget"]

    def test_an_object_of_overrides_only_is_loaded_again(self, base) -> None:
        moved_only = self.HEAD + self.MOVED + self.TAIL
        summaries, requests = self._search(base, expand=False, query=moved_only, full=moved_only)
        assert requests == ["query", "multiget"]

    def test_an_object_without_data_is_loaded_once(self, base) -> None:
        summaries, requests = self._search(base, query_has_data=False)
        assert requests == ["query", "multiget"]
        assert ("2026-11-03 09:00:00+00:00", "R: moved") in summaries

    def test_a_failed_multiget_falls_back_to_get(self, base) -> None:
        summaries, requests = self._search(base, multiget_fails=True)
        assert requests == ["query", "multiget", "get"]
        assert ("2026-11-03 09:00:00+00:00", "R: moved") in summaries

    def test_not_without_compatibility_workarounds(self, base) -> None:
        _, requests = self._search(base, search_kwargs={"compatibility_workarounds": False})
        assert requests == ["query"]

    def test_not_when_the_caller_wrote_the_query(self, base) -> None:
        query = (
            '<C:calendar-query xmlns:D="DAV:" xmlns:C="urn:ietf:params:xml:ns:caldav">'
            "<D:prop><C:calendar-data/></D:prop>"
            '<C:filter><C:comp-filter name="VCALENDAR"><C:comp-filter name="VEVENT"/></C:comp-filter></C:filter>'
            "</C:calendar-query>"
        )
        _, requests = self._search(base, expand=False, search_kwargs={"xml": query})
        assert requests == ["query"]


class TestTzidLinkRewritten:
    """Where ``save-load.icalendar.tzid-link`` is ungraceful, the server refuses
    a TZID that is a tz database link name (Bedework 5: Europe/Oslo, a link to
    Europe/Berlin since tzdata 2022b, is "unknownTimezone", VTIMEZONE or not).
    save() then sends the zone the link points to instead."""

    URL = "http://cal.example.com/dav/user/mycal/"

    @staticmethod
    def _vtimezone(tzid):
        return (
            "BEGIN:VTIMEZONE\r\n"
            f"TZID:{tzid}\r\n"
            "BEGIN:STANDARD\r\n"
            "DTSTART:19701025T030000\r\n"
            "RRULE:FREQ=YEARLY;BYMONTH=10;BYDAY=-1SU\r\n"
            "TZOFFSETFROM:+0200\r\n"
            "TZOFFSETTO:+0100\r\n"
            "END:STANDARD\r\n"
            "END:VTIMEZONE\r\n"
        )

    def _ical(self, *tzids, rid=None):
        events = "".join(
            "BEGIN:VEVENT\r\n"
            "UID:tzlink-1\r\n"
            "DTSTAMP:20261101T000000Z\r\n"
            f"DTSTART;TZID={tzid}:20261103T100000\r\n"
            f"DTEND;TZID={tzid}:20261103T110000\r\n"
            + (
                f"RECURRENCE-ID;TZID={tzid}:20261103T100000\r\n"
                if i
                else f"RRULE:FREQ=DAILY;COUNT=4\r\nEXDATE;TZID={tzid}:20261104T100000,20261105T100000\r\n"
            )
            + "SUMMARY:x\r\n"
            "END:VEVENT\r\n"
            for i, tzid in enumerate(tzids)
        )
        zones = "".join(self._vtimezone(t) for t in dict.fromkeys(tzids))
        return (
            f"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//EN\r\n{zones}{events}END:VCALENDAR\r\n"
        )

    def _save(self, data, support="ungraceful", raw=False):
        sent = []
        features = {"save-load.icalendar.tzid-link": {"support": support}}
        client = DAVClient(url="http://cal.example.com/dav/", features=features)

        def request(url, method="GET", body="", headers=None):
            if method.upper() == "PUT":
                sent.append(body.decode() if isinstance(body, bytes) else str(body))
            resp = mock.MagicMock()
            resp.reason = "whatever"
            resp.status_code = 201 if method.upper() == "PUT" else 404
            resp.content = b""
            resp.headers = {}
            resp.text = ""
            return DAVResponse(resp, client)

        client.request = request
        event = Event(
            client, url=self.URL + "tzlink-1.ics", data=data, parent=Calendar(client, url=self.URL)
        )
        if raw:
            event.save(raw_data=data.encode(), no_overwrite=False, no_create=False)
        else:
            event.save(increase_seqno=False)
        [body] = sent
        return event, icalendar.Calendar.from_ical(body), body

    @staticmethod
    def _tzids(cal):
        found = {str(c["TZID"]) for c in cal.walk("VTIMEZONE")}
        for component in cal.walk("VEVENT"):
            for name in ("DTSTART", "DTEND", "RECURRENCE-ID", "EXDATE"):
                if name in component:
                    found.add(component[name].params["TZID"])
        return found

    def test_a_link_is_sent_as_the_zone_it_points_to(self) -> None:
        event, sent, _ = self._save(self._ical("Europe/Oslo", "Europe/Oslo"))
        assert self._tzids(sent) == {"Europe/Berlin"}
        assert len(sent.walk("VTIMEZONE")) == 1
        assert "Europe/Oslo" in event.data, "the object as the caller holds it is not rewritten"

    def test_a_link_beside_its_target_leaves_one_vtimezone(self) -> None:
        _, sent, _ = self._save(self._ical("Europe/Berlin", "Europe/Oslo"))
        assert self._tzids(sent) == {"Europe/Berlin"}
        assert len(sent.walk("VTIMEZONE")) == 1

    def test_a_canonical_zone_is_sent_as_it_is(self) -> None:
        data = self._ical("Europe/Berlin")
        _, _, body = self._save(data)
        assert "TZID=Europe/Berlin" in body and "Europe/Oslo" not in body

    def test_nothing_is_rewritten_where_the_server_takes_links(self) -> None:
        for support in ("full", "unknown"):
            _, sent, _ = self._save(self._ical("Europe/Oslo"), support=support)
            assert self._tzids(sent) == {"Europe/Oslo"}

    def test_raw_data_is_sent_unchanged(self) -> None:
        data = self._ical("Europe/Oslo")
        _, _, body = self._save(data, raw=True)
        assert body == data

    @pytest.mark.parametrize("utc", ["UTC", "Zulu", "GMT"])
    def test_a_utc_alias_is_left_alone(self, utc) -> None:
        """Rewriting TZID=UTC would put a TZID on a UTC time, which RFC 5545 forbids."""
        from caldav.lib.vcal import canonical_tzids

        data = (
            "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//EN\r\nBEGIN:VEVENT\r\n"
            f"UID:tzlink-1\r\nDTSTAMP:20261101T000000Z\r\nDTSTART;TZID={utc}:20261103T100000\r\n"
            "END:VEVENT\r\nEND:VCALENDAR\r\n"
        )
        assert canonical_tzids(data) == data

    def test_a_vtimezone_without_tzid_is_skipped(self) -> None:
        from caldav.lib.vcal import canonical_tzids

        data = self._ical("Europe/Oslo")
        nameless = self._vtimezone("Europe/Oslo").replace("TZID:Europe/Oslo\r\n", "")
        data = data.replace("BEGIN:VEVENT", nameless + "BEGIN:VEVENT", 1)
        assert "TZID=Europe/Berlin" in canonical_tzids(data)

    def test_the_links_come_from_the_tz_database(self) -> None:
        from caldav.lib.vcal import tzdata_links

        links = tzdata_links()
        assert links["Europe/Oslo"] == "Europe/Berlin"
        assert links["Asia/Calcutta"] == "Asia/Kolkata"
        assert "Europe/Berlin" not in links

    def test_x_lic_location_follows_the_rename(self) -> None:
        data = self._ical("Europe/Oslo").replace(
            "TZID:Europe/Oslo\r\n", "TZID:Europe/Oslo\r\nX-LIC-LOCATION:Europe/Oslo\r\n"
        )
        _, sent, _ = self._save(data)
        [tz] = sent.walk("VTIMEZONE")
        assert str(tz["X-LIC-LOCATION"]) == "Europe/Berlin"

    def test_due_and_rdate_of_a_task_are_rewritten(self) -> None:
        from caldav.lib.vcal import canonical_tzids

        data = (
            "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//EN\r\n"
            + self._vtimezone("Europe/Oslo")
            + "BEGIN:VTODO\r\nUID:tzlink-2\r\nDTSTAMP:20261101T000000Z\r\n"
            "DTSTART;TZID=Europe/Oslo:20261103T100000\r\n"
            "DUE;TZID=Europe/Oslo:20261103T110000\r\n"
            "RDATE;TZID=Europe/Oslo:20261110T100000\r\n"
            "END:VTODO\r\nEND:VCALENDAR\r\n"
        )
        out = canonical_tzids(data)
        assert "Europe/Oslo" not in out
        [todo] = icalendar.Calendar.from_ical(out).walk("VTODO")
        assert todo["DUE"].params["TZID"] == "Europe/Berlin"
        assert todo["RDATE"].params["TZID"] == "Europe/Berlin"

    def test_a_link_to_a_link_points_on_to_the_zone(self) -> None:
        from caldav.lib.vcal import _parse_links

        links = _parse_links(
            "Z Europe/Berlin 1\nL Europe/Berlin Europe/Oslo\nL Europe/Oslo Arctic/Longyearbyen\n"
        )
        assert links == {"Europe/Oslo": "Europe/Berlin", "Arctic/Longyearbyen": "Europe/Berlin"}

    def test_without_a_tz_database_nothing_is_rewritten(self, monkeypatch) -> None:
        from caldav.lib import vcal

        def no_package(name):
            raise ModuleNotFoundError(name)

        monkeypatch.setattr(vcal.importlib.resources, "files", no_package)
        monkeypatch.setattr(vcal.zoneinfo, "TZPATH", ())
        vcal.tzdata_links.cache_clear()
        try:
            assert vcal.tzdata_links() == {}
            data = self._ical("Europe/Oslo")
            assert vcal.canonical_tzids(data) == data
        finally:
            vcal.tzdata_links.cache_clear()


class TestDurationSentAsDue:
    """Where ``save-load.todo.dtstart-without-due`` is unsupported, the server
    drops a task's DTSTART unless the task has a DUE (Zimbra, which keeps the
    DURATION, so the task comes back with a DURATION alone, which RFC 5545
    forbids).  save() then sends the DUE that DTSTART and DURATION give."""

    URL = "http://cal.example.com/dav/user/tasks/"

    @staticmethod
    def _ical(lines):
        return (
            "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//EN\r\n"
            "BEGIN:VTODO\r\nUID:duration-1\r\nDTSTAMP:20261101T000000Z\r\n"
            + "".join(f"{line}\r\n" for line in lines.split("\n"))
            + "SUMMARY:x\r\nEND:VTODO\r\nEND:VCALENDAR\r\n"
        )

    def _save(self, data, support="unsupported", raw=False, **more):
        sent = []
        features = {"save-load.todo.dtstart-without-due": {"support": support}, **more}
        client = DAVClient(url="http://cal.example.com/dav/", features=features)

        def request(url, method="GET", body="", headers=None):
            if method.upper() == "PUT":
                sent.append(body.decode() if isinstance(body, bytes) else str(body))
            resp = mock.MagicMock()
            resp.reason = "whatever"
            resp.status_code = 201 if method.upper() == "PUT" else 404
            resp.content = b""
            resp.headers = {}
            resp.text = ""
            return DAVResponse(resp, client)

        client.request = request
        todo = Todo(
            client,
            url=self.URL + "duration-1.ics",
            data=data,
            parent=Calendar(client, url=self.URL),
        )
        if raw:
            todo.save(raw_data=data.encode(), no_overwrite=False, no_create=False)
        else:
            todo.save(increase_seqno=False)
        [body] = sent
        [component] = icalendar.Calendar.from_ical(body).walk("VTODO")
        return todo, component, body

    @pytest.mark.parametrize(
        ("lines", "due"),
        [
            (
                "DTSTART;TZID=Europe/Berlin:20261120T100000\nDURATION:PT2H",
                datetime(2026, 11, 20, 12, tzinfo=ZoneInfo("Europe/Berlin")),
            ),
            (
                "DTSTART:20261120T100000Z\nDURATION:PT2H",
                datetime(2026, 11, 20, 12, tzinfo=timezone.utc),
            ),
            ("DTSTART;VALUE=DATE:20261120\nDURATION:P2D", date(2026, 11, 22)),
            ("DTSTART:20261120T100000\nDURATION:PT2H", datetime(2026, 11, 20, 12)),
        ],
    )
    def test_the_duration_is_sent_as_a_due(self, lines, due) -> None:
        todo, sent, _ = self._save(self._ical(lines))
        assert "DURATION" not in sent
        assert sent.decoded("DUE") == due
        assert type(sent.decoded("DUE")) is type(due)
        assert sent.decoded("DTSTART") == icalendar.Calendar.from_ical(self._ical(lines)).walk(
            "VTODO"
        )[0].decoded("DTSTART")
        assert "DURATION" in todo.data, "the object as the caller holds it is not rewritten"

    def test_a_duration_icalendar_has_no_due_for_is_sent_as_it_is(self) -> None:
        """A date start takes a duration of days or weeks only."""
        _, sent, _ = self._save(self._ical("DTSTART;VALUE=DATE:20261120\nDURATION:PT2H"))
        assert "DURATION" in sent and "DUE" not in sent

    def test_a_body_icalendar_cannot_read_is_sent_as_it_is(self) -> None:
        from caldav.lib.vcal import duration_as_due

        assert duration_as_due("not icalendar") == "not icalendar"

    def test_a_master_and_its_override_are_both_rewritten(self) -> None:
        from caldav.lib.vcal import duration_as_due

        data = self._ical("DTSTART:20261120T100000Z\nDURATION:PT2H\nRRULE:FREQ=DAILY;COUNT=3")
        override = (
            "BEGIN:VTODO\r\nUID:duration-1\r\nDTSTAMP:20261101T000000Z\r\n"
            "RECURRENCE-ID:20261121T100000Z\r\nDTSTART:20261121T110000Z\r\n"
            "DURATION:PT1H\r\nSUMMARY:x\r\nEND:VTODO\r\n"
        )
        data = data.replace("END:VCALENDAR", override + "END:VCALENDAR")
        tasks = icalendar.Calendar.from_ical(duration_as_due(data)).walk("VTODO")
        assert [t.decoded("DUE") for t in tasks] == [
            datetime(2026, 11, 20, 12, tzinfo=timezone.utc),
            datetime(2026, 11, 21, 12, tzinfo=timezone.utc),
        ]
        assert not any("DURATION" in t for t in tasks)

    def test_a_zone_defined_in_the_body_is_kept(self) -> None:
        zone = TestTzidLinkRewritten._vtimezone("My Zone")
        data = self._ical("DTSTART;TZID=My Zone:20261120T100000\nDURATION:PT2H")
        data = data.replace("BEGIN:VTODO", zone + "BEGIN:VTODO", 1)
        _, sent, _ = self._save(data)
        assert sent["DUE"].params["TZID"] == "My Zone"

    def test_it_stacks_with_the_tzid_link_rewrite(self) -> None:
        """Bedework 5 refuses a tz link; both hints at once rewrite both."""
        data = self._ical("DTSTART;TZID=Europe/Oslo:20261120T100000\nDURATION:PT2H")
        data = data.replace(
            "BEGIN:VTODO", TestTzidLinkRewritten._vtimezone("Europe/Oslo") + "BEGIN:VTODO", 1
        )
        _, task, _ = self._save(
            data, **{"save-load.icalendar.tzid-link": {"support": "ungraceful"}}
        )
        assert "DURATION" not in task
        assert task["DTSTART"].params["TZID"] == "Europe/Berlin"
        assert task["DUE"].params["TZID"] == "Europe/Berlin"

    def test_nothing_is_rewritten_where_the_server_keeps_the_start(self) -> None:
        data = self._ical("DTSTART:20261120T100000Z\nDURATION:PT2H")
        for support in ("full", "unknown"):
            _, sent, _ = self._save(data, support=support)
            assert "DURATION" in sent and "DUE" not in sent

    def test_raw_data_is_sent_unchanged(self) -> None:
        data = self._ical("DTSTART:20261120T100000Z\nDURATION:PT2H")
        _, _, body = self._save(data, raw=True)
        assert body == data

    def test_an_event_is_left_alone(self) -> None:
        from caldav.lib.vcal import duration_as_due

        data = self._ical("DTSTART:20261120T100000Z\nDURATION:PT2H").replace("VTODO", "VEVENT")
        assert duration_as_due(data) == data


class TestProxyDefaultPort:
    """Both clients normalise the proxy URL the same way: ``http://`` and port 8080 unless given."""

    def test_proxy_without_port_gets_default_port(self) -> None:
        client = DAVClient(url="https://cal.example.com/", proxy="proxy.example.com")
        assert client.proxy == "http://proxy.example.com:8080"

    def test_proxy_with_port_keeps_it(self) -> None:
        client = DAVClient(url="https://cal.example.com/", proxy="proxy.example.com:3128")
        assert client.proxy == "http://proxy.example.com:3128"

    def test_proxy_with_scheme_gets_default_port(self) -> None:
        client = DAVClient(url="https://cal.example.com/", proxy="http://proxy.example.com")
        assert client.proxy == "http://proxy.example.com:8080"

    def test_proxy_with_credentials_gets_default_port(self) -> None:
        client = DAVClient(
            url="https://cal.example.com/", proxy="http://user:secret@proxy.example.com"
        )
        assert client.proxy == "http://user:secret@proxy.example.com:8080"

    def test_sync_and_async_clients_agree(self) -> None:
        from caldav.async_davclient import AsyncDAVClient

        for proxy in ("proxy.example.com", "proxy.example.com:3128", "https://proxy.example.com"):
            sync_client = DAVClient(url="https://cal.example.com/", proxy=proxy)
            async_client = AsyncDAVClient(url="https://cal.example.com/", proxy=proxy)
            assert sync_client.proxy == async_client.proxy


class TestURLSameOrigin:
    """``URL._same_origin`` decides whether credentials may follow a redirect."""

    def test_same_host_scheme_and_port(self) -> None:
        assert URL("https://cal.example.com/a/")._same_origin(URL("https://cal.example.com/b/"))

    def test_other_host_is_refused(self) -> None:
        assert not URL("https://cal.example.com/")._same_origin(URL("https://other.example.com/"))

    def test_http_to_https_upgrade_is_allowed(self) -> None:
        assert URL("http://cal.example.com/")._same_origin(URL("https://cal.example.com/"))

    def test_https_to_http_downgrade_is_refused(self) -> None:
        assert not URL("https://cal.example.com/")._same_origin(URL("http://cal.example.com/"))

    def test_host_alias_is_allowed(self) -> None:
        url = URL("https://cal.example.com/", host_aliases={"alias.example.com"})
        assert url._same_origin(URL("https://alias.example.com/"))

    def test_other_port_is_refused(self) -> None:
        assert not URL("https://cal.example.com/")._same_origin(
            URL("https://cal.example.com:8443/")
        )


class TestProxyHandling:
    """``_proxies_for`` maps the request scheme to the configured proxy."""

    def test_proxies_for_without_proxy(self) -> None:
        client = DAVClient(url="https://cal.example.com/")
        assert client._proxies_for(URL("https://cal.example.com/")) is None

    def test_proxies_for_maps_request_scheme(self) -> None:
        client = DAVClient(url="https://cal.example.com/", proxy="http://proxy.example.com:3128")
        assert client._proxies_for(URL("https://cal.example.com/")) == {
            "https": "http://proxy.example.com:3128"
        }
