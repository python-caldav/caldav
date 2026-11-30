#!/usr/bin/env python
from datetime import date, datetime
from typing import ClassVar

from caldav.lib.namespace import ns
from caldav.lib.time_range import to_utc_datetime, utc_tz  # noqa: F401

from .base import BaseElement, NamedBaseElement, ValuedBaseElement


def _to_utc_date_string(ts: date | datetime) -> str:
    """coerce datetimes to UTC (assume localtime if nothing is given)"""
    ts = to_utc_datetime(ts)
    ## not strftime("%Y"): it does not zero-pad years before 1000 on Linux with Python < 3.14
    return f"{ts.year:04d}" + ts.strftime("%m%dT%H%M%SZ")


## TODO: add RFC references to every class, like it's done in the Response class


# Operations
class CalendarQuery(BaseElement):
    tag: ClassVar[str] = ns("C", "calendar-query")


class FreeBusyQuery(BaseElement):
    tag: ClassVar[str] = ns("C", "free-busy-query")


class Mkcalendar(BaseElement):
    tag: ClassVar[str] = ns("C", "mkcalendar")


class CalendarMultiGet(BaseElement):
    tag: ClassVar[str] = ns("C", "calendar-multiget")


# Filters
class Filter(BaseElement):
    tag: ClassVar[str] = ns("C", "filter")


class CompFilter(NamedBaseElement):
    tag: ClassVar[str] = ns("C", "comp-filter")


class PropFilter(NamedBaseElement):
    tag: ClassVar[str] = ns("C", "prop-filter")


class ParamFilter(NamedBaseElement):
    tag: ClassVar[str] = ns("C", "param-filter")


# Conditions
class TextMatch(ValuedBaseElement):
    tag: ClassVar[str] = ns("C", "text-match")

    def __init__(self, value, collation: str = "i;octet", negate: bool = False) -> None:
        super().__init__(value=value)

        if self.attributes is None:
            raise ValueError("Unexpected value None for self.attributes")

        self.attributes["collation"] = collation
        if negate:
            self.attributes["negate-condition"] = "yes"


class TimeRange(BaseElement):
    tag: ClassVar[str] = ns("C", "time-range")

    def __init__(self, start: datetime | None = None, end: datetime | None = None) -> None:
        ## start and end should be an icalendar "date with UTC time",
        ## ref https://datatracker.ietf.org/doc/html/rfc4791#section-9.9
        super().__init__()

        if self.attributes is None:
            raise ValueError("Unexpected value None for self.attributes")

        if start is not None:
            self.attributes["start"] = _to_utc_date_string(start)
        if end is not None:
            self.attributes["end"] = _to_utc_date_string(end)


class NotDefined(BaseElement):
    tag: ClassVar[str] = ns("C", "is-not-defined")


# Components / Data
class CalendarData(BaseElement):
    tag: ClassVar[str] = ns("C", "calendar-data")


class Expand(BaseElement):
    tag: ClassVar[str] = ns("C", "expand")

    def __init__(self, start: datetime | None, end: datetime | None = None) -> None:
        super().__init__()

        if self.attributes is None:
            raise ValueError("Unexpected value None for self.attributes")

        if start is not None:
            self.attributes["start"] = _to_utc_date_string(start)
        if end is not None:
            self.attributes["end"] = _to_utc_date_string(end)


class Comp(NamedBaseElement):
    tag: ClassVar[str] = ns("C", "comp")


# Properties
class CalendarUserAddressSet(BaseElement):
    tag: ClassVar[str] = ns("C", "calendar-user-address-set")


class CalendarUserType(BaseElement):
    tag: ClassVar[str] = ns("C", "calendar-user-type")


class CalendarHomeSet(BaseElement):
    tag: ClassVar[str] = ns("C", "calendar-home-set")


# calendar resource type, see rfc4791, sec. 4.2
class Calendar(BaseElement):
    tag: ClassVar[str] = ns("C", "calendar")


class CalendarDescription(ValuedBaseElement):
    tag: ClassVar[str] = ns("C", "calendar-description")


class CalendarTimeZone(ValuedBaseElement):
    tag: ClassVar[str] = ns("C", "calendar-timezone")


class SupportedCalendarComponentSet(ValuedBaseElement):
    tag: ClassVar[str] = ns("C", "supported-calendar-component-set")


class SupportedCalendarData(ValuedBaseElement):
    tag: ClassVar[str] = ns("C", "supported-calendar-data")


class MaxResourceSize(ValuedBaseElement):
    tag: ClassVar[str] = ns("C", "max-resource-size")


class MinDateTime(ValuedBaseElement):
    tag: ClassVar[str] = ns("C", "min-date-time")


class MaxDateTime(ValuedBaseElement):
    tag: ClassVar[str] = ns("C", "max-date-time")


class MaxInstances(ValuedBaseElement):
    tag: ClassVar[str] = ns("C", "max-instances")


class MaxAttendeesPerInstance(ValuedBaseElement):
    tag: ClassVar[str] = ns("C", "max-attendees-per-instance")


class Allprop(BaseElement):
    tag: ClassVar[str] = ns("C", "allprop")


# Scheduling


class ScheduleTag(BaseElement):
    tag: ClassVar[str] = ns("C", "schedule-tag")


class ScheduleInboxURL(BaseElement):
    tag: ClassVar[str] = ns("C", "schedule-inbox-URL")


class ScheduleOutboxURL(BaseElement):
    tag: ClassVar[str] = ns("C", "schedule-outbox-URL")


class ScheduleCalendarTransp(BaseElement):
    tag: ClassVar[str] = ns("C", "schedule-calendar-transp")


class Opaque(BaseElement):
    tag: ClassVar[str] = ns("C", "opaque")


class Transparent(BaseElement):
    tag: ClassVar[str] = ns("C", "transparent")


class ScheduleResponse(BaseElement):
    tag: ClassVar[str] = ns("C", "schedule-response")


class Response(BaseElement):
    """
    https://datatracker.ietf.org/doc/html/rfc6638#section-10.2
    Child of schedule-response
    """

    tag: ClassVar[str] = ns("C", "response")


class Recipient(BaseElement):
    """
    https://datatracker.ietf.org/doc/html/rfc6638#section-10.3
    Child of response
    """

    tag: ClassVar[str] = ns("C", "recipient")


class RequestStatus(BaseElement):
    """
    https://datatracker.ietf.org/doc/html/rfc6638#section-10.4
    Child of response
    """

    tag: ClassVar[str] = ns("C", "request-status")
