import datetime
import re
import zoneinfo

import pytest

from caldav import Event
from caldav.lib.vcal import _split_iana_vtimezones

STALE = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//EN
BEGIN:VTIMEZONE
TZID:America/Vancouver
BEGIN:STANDARD
DTSTART:19701101T020000
RRULE:FREQ=YEARLY;BYMONTH=11;BYDAY=1SU
TZOFFSETFROM:-0700
TZOFFSETTO:-0800
END:STANDARD
BEGIN:DAYLIGHT
DTSTART:19700308T020000
RRULE:FREQ=YEARLY;BYMONTH=3;BYDAY=2SU
TZOFFSETFROM:-0800
TZOFFSETTO:-0700
END:DAYLIGHT
END:VTIMEZONE
BEGIN:VEVENT
UID:1
DTSTAMP:20260101T000000Z
DTSTART;TZID=America/Vancouver:20261215T090000
END:VEVENT
END:VCALENDAR
"""


def test_vobject_uses_tz_database():
    pytest.importorskip("vobject")
    wrong = STALE.replace("TZOFFSETTO:-0800", "TZOFFSETTO:-0500")
    wrong = wrong.replace("TZOFFSETTO:-0700", "TZOFFSETTO:-0500")
    start = Event(data=wrong).vobject_instance.vevent.dtstart.value
    zone = zoneinfo.ZoneInfo("America/Vancouver")
    expected = datetime.datetime(2026, 12, 15, 9, tzinfo=zone).utcoffset()
    assert start.utcoffset() == expected


def test_custom_vtimezone_is_kept():
    data = STALE.replace("America/Vancouver", "My/Custom")
    assert _split_iana_vtimezones(data) == (data, [])


def test_raw_data_keeps_vtimezone():
    assert "BEGIN:VTIMEZONE" in Event(data=STALE).data


def test_tzid_match_ignores_case():
    data = STALE.replace("America/Vancouver", "america/vancouver")
    assert _split_iana_vtimezones(data)[1][0][1] == "America/Vancouver"


def _vtimezones(data):
    blocks = re.findall(r"BEGIN:VTIMEZONE.*?END:VTIMEZONE", data, re.DOTALL)
    return [block.splitlines() for block in blocks]


@pytest.mark.parametrize("tzid", ["America/Vancouver", "UTC", "Etc/UTC", "GMT"])
def test_reading_vobject_keeps_original_vtimezone(tzid):
    pytest.importorskip("vobject")
    data = STALE.replace("America/Vancouver", tzid)
    event = Event(data=data)
    _ = event.vobject_instance
    assert _vtimezones(event.data) == _vtimezones(data)


@pytest.mark.parametrize(
    "tzid",
    ["/America/Vancouver", "America/Van\n couver", "america/vancouver"],
    ids=["slash", "folded", "lowercase"],
)
def test_unusual_tzid_spelling(tzid):
    pytest.importorskip("vobject")
    data = STALE.replace("TZID:America/Vancouver", "TZID:" + tzid)
    data = data.replace("TZID=America/Vancouver", "TZID=" + tzid.replace("\n ", ""))
    start = Event(data=data).vobject_instance.vevent.dtstart.value
    zone = zoneinfo.ZoneInfo("America/Vancouver")
    assert start.utcoffset() == datetime.datetime(2026, 12, 15, 9, tzinfo=zone).utcoffset()
    assert event_data_tzids(data) == event_data_tzids(Event(data=data))


def event_data_tzids(source):
    """The TZID lines and parameters, before or after reading vobject"""
    if isinstance(source, Event):
        _ = source.vobject_instance
        source = source.data
    source = source.replace("\r", "").replace("\n ", "")
    return sorted(re.findall(r"TZID[:=][^:\n]+", source))


@pytest.mark.parametrize("tzid", ["UTC", "Etc/UTC", "GMT"])
def test_utc_vtimezone_is_left_to_vobject(tzid):
    data = STALE.replace("America/Vancouver", tzid)
    assert _split_iana_vtimezones(data) == (data, [])
