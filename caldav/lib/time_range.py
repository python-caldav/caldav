"""The time ranges sent to the server"""

import logging
from datetime import date, datetime, timedelta, timezone
from typing import Any

utc_tz = timezone.utc

## Dates and floating times have no time zone, and a CalDAV server
## compares them as if they were in UTC (RFC 4791 section 9.9).  In the
## time zone of the user they may be up to 14 hours off.  When the result
## is filtered client-side, the time range sent to the server is widened
## by this margin, and the client-side filter does the exact cut.
## https://github.com/python-caldav/caldav/issues/545
TIME_RANGE_MARGIN = timedelta(days=1)


def widen(start: Any, end: Any, margin: timedelta | None) -> tuple[Any, Any]:
    """Widen the range start-end by margin on each side (open ends stay open)."""
    if not margin:
        return (start, end)

    def _shift(value: Any, delta: timedelta) -> Any:
        try:
            return value and value + delta
        except OverflowError:  ## datetime.min / datetime.max
            return value

    return (_shift(start, -margin), _shift(end, margin))


def to_utc_datetime(ts: date | datetime) -> datetime:
    """coerce datetimes to UTC to the second (assume localtime if nothing
    is given), and a date to its start in UTC"""
    ## arrow.Arrow isn't a datetime, but converts to one
    if hasattr(ts, "astimezone"):
        try:
            ## for any python version, this should work for a non-native
            ## timestamp.
            ## in python 3.6 and higher, ts.astimezone() will assume a
            ## naive timestamp is localtime (and so do we)
            ts = ts.astimezone(utc_tz)
        except (OverflowError, OSError, ValueError):
            ## native time stamp and the current python version is
            ## not able to treat it as localtime.
            import tzlocal

            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=tzlocal.get_localzone())
            try:
                ts = ts.astimezone(utc_tz)
            except OverflowError:
                ## outside what UTC can hold, i.e. within a day of
                ## datetime.min or datetime.max
                if ts.year == datetime.min.year:
                    logging.error("Cannot coerce datetime %s to UTC. Changed to min-date.", ts)
                    ts = datetime.min.replace(tzinfo=utc_tz)
                else:
                    logging.error("Cannot coerce datetime %s to UTC. Changed to max-date.", ts)
                    ts = datetime.max.replace(tzinfo=utc_tz)
    ## a pandas.Timestamp stays one, which icalendar_searcher can't convert to UTC
    hour, minute, second = (getattr(ts, name, 0) for name in ("hour", "minute", "second"))
    return datetime(ts.year, ts.month, ts.day, hour, minute, second, tzinfo=utc_tz)
