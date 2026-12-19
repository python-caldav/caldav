"""
I'm trying to be consistent with the terminology in the RFCs:

CalendarSet is a collection of Calendars
Calendar is a collection of CalendarObjectResources
Principal is not a collection, but holds a CalendarSet.

There are also some Mailbox classes to deal with RFC6638.

A SynchronizableCalendarObjectCollection contains a local copy of objects from a calendar on the server.
"""

import inspect
import logging
import re
import struct
import uuid
import warnings
from collections.abc import Generator
from dataclasses import dataclass, field
from datetime import date as _date
from datetime import datetime, timezone
from time import sleep
from typing import TYPE_CHECKING, Any, Optional, TypeVar
from urllib.parse import ParseResult, SplitResult, quote, unquote, urlparse, urlunparse

import icalendar
from icalendar_searcher import cut_freebusy
from lxml.etree import XMLSyntaxError

if TYPE_CHECKING:
    from icalendar import vCalAddress

    from .davclient import DAVClient
    from .search import CalDAVSearcher

from collections.abc import Coroutine, Iterable, Iterator, Sequence
from typing import Literal

from .base_client import ICALH, _raise_unless_propfind_ok, _warn_unreadable_display_name
from .calendarobjectresource import (
    CalendarObjectResource,
    Event,
    FreeBusy,
    Journal,
    Todo,
    _quote_uid,
)
from .compatibility_hints import (
    at_literal_is_refused,
    at_spelling_for_report_href,
    at_spelling_is_significant,
)
from .davobject import DAVObject
from .elements import cdav, dav
from .lib import error, vcal
from .lib.error import errmsg
from .lib.namespace import ns
from .lib.python_utilities import to_wire
from .lib.time_range import TIME_RANGE_MARGIN, to_utc_datetime, widen
from .lib.url import URL, normalise_path, quote_href
from .response import _status_to_code

_CC = TypeVar("_CC", bound="CalendarObjectResource")
log = logging.getLogger("caldav")

## RFC 4791 §5.3.1 (MKCALENDAR) and RFC 5689 §3 (extended MKCOL) have the
## server answer 201 Created when the collection was made and every property
## set, and reserve the multistatus for reporting what went wrong.  Bedework 5
## nevertheless answers 207 as soon as the request carries properties, listing
## each of them as 200 ok.  Both are accepted here; _assert_created() then
## sorts a 207 that spells out a success from one reporting a failure.
_CREATED_STATUSES = (201, 207)


def _assert_created(response, method: str) -> None:
    """Raise unless the server really did create the collection.

    A 207 counts as success only when every status in it is a 2xx - a
    multistatus reporting that a property could not be set (or that the
    collection could not be made) is the failure the RFCs use it for, and must
    raise the same way any other unexpected answer does.
    """
    if response.status == 201 or response.all_statuses_ok():
        return
    raise error.error_from_response(error.exception_by_method[method], response)


# ---------------------------------------------------------------------------
# Helpers for extracting calendar / principal info from PROPFIND results.
# These were previously in caldav/operations/calendarset_ops.py and
# caldav/operations/principal_ops.py.
# ---------------------------------------------------------------------------


@dataclass
class CalendarInfo:
    """Data for a calendar extracted from a PROPFIND response."""

    url: str
    cal_id: str | None
    name: str | None
    resource_types: list[str]
    #: Every property the listing answered, as ``get_properties()`` parses them
    props: dict[str, Any] = field(default_factory=dict)


def _extract_calendar_id_from_url(url: str) -> str | None:
    try:
        parts = str(url).rstrip("/").split("/")
        if parts:
            cal_id = parts[-1]
            if cal_id:
                return cal_id
    except Exception:
        log.error(f"Calendar has unexpected url {url}")
    return None


def _safe_display_name(cal) -> str | None:
    """Return ``cal``'s DAV:displayname, or None if it can't be read.

    Used when discovering a relocated calendar's canonical URL after creation
    (see Calendar._adopt_canonical_url); a calendar that refuses to report its
    display name simply isn't a match.
    """
    try:
        return cal.get_display_name()
    except Exception:
        return None


def _quote_url_path(url: str, features: Any = None) -> str:
    """Percent-encode what the server left unencoded in the path of a URL.

    Servers do hand out hrefs containing raw spaces (Zimbra), and
    ``DAVObject.__init__`` refuses a URL with a space in it, so the path has to
    be run through ``quote`` before anything can be built from it - returning
    it untouched is not an option.  The href has been decoded by
    ``_normalize_href`` already, so this only quotes: decoding it again would
    turn the ``%2F`` of a name holding a ``/`` into a ``/``.

    ``_normalize_href`` also decoded ``%40`` to a literal ``@``, which is the
    historic behaviour and stays the default: where the two spellings name
    one resource it makes no difference which one is sent.  Only a server whose
    ``url.encode-at.identity`` says otherwise gets both spellings left alone.
    The netloc is never touched, so credentials embedded in the URL survive.
    """
    parsed = urlparse(url)
    path = quote_href(parsed.path, safe="/@", preserve_at=at_spelling_is_significant(features))
    return urlunparse(parsed._replace(path=path))


def _is_calendar_resource(properties: dict[str, Any]) -> bool:
    rt = properties.get("{DAV:}resourcetype", [])
    if not isinstance(rt, list):
        rt = [rt] if rt else []
    return "{urn:ietf:params:xml:ns:caldav}calendar" in rt


def _extract_calendars_from_propfind_results(
    results: list[Any] | None, features: Any = None
) -> list[CalendarInfo]:
    """Extract CalendarInfo objects from a list of PropfindResult objects."""
    calendars = []
    for result in results or []:
        if not _is_calendar_resource(result.properties):
            continue
        url = _quote_url_path(result.href, features)
        name = result.properties.get("{DAV:}displayname")
        cal_id = _extract_calendar_id_from_url(url)
        if not cal_id:
            continue
        calendars.append(
            CalendarInfo(
                url=url,
                cal_id=cal_id,
                name=name,
                resource_types=result.properties.get("{DAV:}resourcetype", []),
                props=dict(result.properties),
            )
        )
    return calendars


def _sanitize_calendar_home_set_url(url: str | None, features: Any = None) -> str | None:
    """Percent-encode an ``@`` in a relative calendar-home-set, as we always have.

    ownCloud reports a home-set containing a literal ``@``
    (``/remote.php/dav/calendars/tobixen@e.email/``) and this has quoted it
    since 2021.  Where the two spellings name one resource - the default -
    sending ``%40`` costs nothing whether or not the server needs it, so the
    hack stays on: undoing it would be a behaviour change for every ownCloud
    and Nextcloud user with an email-like account name, to no purpose.

    It is skipped for a server whose ``url.encode-at.identity`` makes the
    spelling significant, because there rewriting it addresses a different
    resource - unless ``url.encode-at.literal.principal`` says the literal
    spelling is the one the server will not serve, which is the case the hack
    was written for in the first place.  That is the *principal* axis
    specifically: a home-set is a username inside a path the server minted,
    and an object-name observation must not switch this on (Stalwart refuses a
    literal ``@`` in an object name and serves one in a principal path).
    """
    if url is None:
        return None
    if not at_spelling_is_significant(features):
        ## The spelling names nothing, so keep doing what we have always done.
        if "@" in url and "://" not in url and "%40" not in url:
            ## normalise_path() rather than a bare quote(): quoting an already
            ## quoted home-set turns "%20" into "%2520".  The "%40 not in url"
            ## guard above was only ever a partial fix for that.
            return normalise_path(url, safe="/")
        return url
    if not at_literal_is_refused(features):
        ## Conformant server that serves what it named: echo its bytes back.
        return url
    ## Conformant, and the literal spelling is the one it will not serve.  The
    ## relative-only limit of the historic hack goes here: a server that needs
    ## the encoding needs it in an absolute home-set too.
    parsed = urlparse(url)
    return urlunparse(parsed._replace(path=parsed.path.replace("@", "%40")))


def _first_calendar_home_set(value: str | list[str] | None) -> str | None:
    """The first href of a calendar-home-set property value.

    RFC 4791 section 6.2.1 allows several hrefs, and the parser then gives a
    list.  Stalwart lists the user's own home first, then one per account
    sharing calendars with them, so the first is the one to create calendars
    in, ref https://github.com/python-caldav/caldav/issues/888
    """
    if isinstance(value, list):
        return value[0] if value else None
    return value


def _extract_calendar_home_sets_from_results(
    results: list[Any] | None, features: Any = None
) -> list[str]:
    """Extract the calendar-home-set URLs from a list of PropfindResult objects.

    Usually one; RFC 4791 section 6.2.1 allows several, in the server's order.
    """
    for result in results or []:
        home_set = result.properties.get("{urn:ietf:params:xml:ns:caldav}calendar-home-set")
        if home_set:
            hrefs = home_set if isinstance(home_set, list) else [home_set]
            return [_sanitize_calendar_home_set_url(h, features=features) for h in hrefs]
    return []


def _freebusy_query(start: datetime | None, end: datetime | None) -> cdav.FreeBusyQuery:
    return cdav.FreeBusyQuery() + [cdav.TimeRange(start, end)]


## the conditions of RFC 4791 (sections 7.8 and 7.10) that another range may meet
_RANGE_PRECONDITIONS = {
    ns("D", "number-of-matches-within-limits"),
    ns("C", "min-date-time"),
    ns("C", "max-date-time"),
}

## the exceptions icalendar 6.2 to 7.3 raise for data they can't read or write, OSError
## on Python 3.10 to 3.12 for a TZID that is a directory, like Europe, and struct.error
## for a TZID whose file in the time zone database is broken
_ICALENDAR_ERRORS = (
    error.ResponseError,
    ValueError,
    TypeError,
    AttributeError,
    OverflowError,
    OSError,
    RecursionError,
    AssertionError,
    LookupError,
    struct.error,
)


def _repeats_parameters(parts: list[icalendar.Component], limit: int) -> bool:
    """True if the parameters of the FREEBUSY periods have more than limit
    characters.  icalendar writes those of a line again for each of its periods,
    so a small answer could become a huge one."""
    for part in parts:
        periods = part.get("FREEBUSY", [])
        for period in periods if isinstance(periods, list) else [periods]:
            limit -= len(str(getattr(period, "params", "")))
            if limit < 0:
                return True
    return False


def _may_depend_on_range(err: Exception) -> bool:
    """False for an error that a query for any other range would get too"""
    if isinstance(err, error.AuthorizationError):
        return not _RANGE_PRECONDITIONS.isdisjoint(err.preconditions)
    return not isinstance(err, (error.NotFoundError, error.RateLimitError))


class CalendarSet(DAVObject):
    """
    A CalendarSet is a set of calendars.
    """

    def _calendars_from_response(self, response) -> list["Calendar"]:
        """Convert a calendar-list PROPFIND response into Calendar objects."""
        _raise_unless_propfind_ok(response)
        features = self.client.features if self.client else None
        calendar_infos = _extract_calendars_from_propfind_results(
            response.results, features=features
        )
        return [
            Calendar(
                client=self.client, url=info.url, id=info.cal_id, parent=self, props=info.props
            )
            for info in calendar_infos
        ]

    def get_calendars(self) -> "list[Calendar] | Coroutine[Any, Any, list[Calendar]]":
        """
        List all calendar collections in this set.

        For sync clients, returns a list of Calendar objects directly.
        For async clients, returns a coroutine that must be awaited.

        Returns:
         * [Calendar(), ...]

        Example (sync):
            calendars = calendar_set.get_calendars()

        Example (async):
            calendars = await calendar_set.get_calendars()
        """
        if self.is_async_client:
            return self._async_get_calendars()

        response = self.client.propfind(
            str(self.url), props=self.client.CALENDAR_LIST_PROPS, depth=1
        )
        return self._calendars_from_response(response)

    async def _async_get_calendars(self) -> list["Calendar"]:
        """Async implementation of get_calendars()."""
        response = await self.client.propfind(
            str(self.url), props=self.client.CALENDAR_LIST_PROPS, depth=1
        )
        return self._calendars_from_response(response)

    def calendars(self) -> "list[Calendar] | Coroutine[Any, Any, list[Calendar]]":
        """
        Deprecated: Use :meth:`get_calendars` instead.

        This method is an alias kept for backwards compatibility.
        """
        return self.get_calendars()

    def _find_calendar_by_name(
        self, calendars: "list[tuple[Calendar, str | None]]", name: str
    ) -> "Calendar":
        """Pick the calendar whose display name is ``name``.

        The display names are supplied already resolved, so that the sync and
        async twins of :meth:`calendar` can share the matching and the error.
        """
        for calendar, display_name in calendars:
            if display_name == name:
                return calendar
        raise error.NotFoundError(f"No calendar with name {name} found under {self.url}")

    def _first_calendar(self, calendars: "list[Calendar]") -> "Calendar":
        """Return the first calendar, or raise if there are none."""
        if not calendars:
            raise error.NotFoundError("no calendars found")
        return calendars[0]

    async def _async_calendar(self, name: str | None = None) -> "Calendar":
        """Async twin of :meth:`calendar` for the lookups that need the server."""
        calendars = await self.get_calendars()
        if not name:
            return self._first_calendar(calendars)
        named = []
        for calendar in calendars:
            try:
                display_name = await calendar.get_display_name()
            except Exception as e:
                ## Skip calendars whose display name can't be read; warn only
                ## when the failure is unexpected (see helper).  Continuing
                ## ensures one unreadable calendar doesn't abort the lookup.
                _warn_unreadable_display_name(self.client, calendar, name, e)
                continue
            named.append((calendar, display_name))
        return self._find_calendar_by_name(named, name)

    def make_calendar(
        self,
        name: str | None = None,
        cal_id: str | None = None,
        supported_calendar_component_set: Any | None = None,
        method: str | None = None,
    ) -> "Calendar | Coroutine[Any, Any, Calendar]":
        """
        Utility method for creating a new calendar.

        Args:
          name: the display name of the new calendar
          cal_id: the uuid of the new calendar
          supported_calendar_component_set: what kind of objects
           (EVENT, VTODO, VFREEBUSY, VJOURNAL) the calendar should handle.
           Should be set to ['VTODO'] when creating a task list in Zimbra -
           in most other cases the default will be OK.
          method: 'mkcalendar' or 'mkcol' - usually auto-detected

        For async clients, returns a coroutine that must be awaited.

        Returns:
          Calendar(...)-object
        """
        if self.is_async_client:
            return self._async_make_calendar(name, cal_id, supported_calendar_component_set, method)

        return Calendar(
            self.client,
            name=name,
            parent=self,
            id=cal_id,
            supported_calendar_component_set=supported_calendar_component_set,
        ).save(method=method)

    async def _async_make_calendar(
        self,
        name: str | None = None,
        cal_id: str | None = None,
        supported_calendar_component_set: Any | None = None,
        method: str | None = None,
    ) -> "Calendar":
        """Async implementation of make_calendar."""
        calendar = Calendar(
            self.client,
            name=name,
            parent=self,
            id=cal_id,
            supported_calendar_component_set=supported_calendar_component_set,
        )
        return await calendar.save(method=method)

    def calendar(
        self, name: str | None = None, cal_id: str | None = None
    ) -> "Calendar | Coroutine[Any, Any, Calendar]":
        """
        The calendar method will return a calendar object.  If it gets a cal_id
        but no name, it will not initiate any communication with the server

        Args:
          name: return the calendar with this display name
          cal_id: return the calendar with this calendar id or URL

        Returns:
          Calendar(...)-object.  A lookup by ``name``, or with neither
          argument, has to list the calendars on the server, so on an async
          client it returns a coroutine that must be awaited.
        """
        ## A lookup by name (or with no arguments at all) lists the calendars
        ## and reads their display names - round-trips, so the async client
        ## needs its own path.  A cal_id is pure URL arithmetic and stays
        ## synchronous for both.
        if not cal_id and self.is_async_client:
            return self._async_calendar(name)
        if name and not cal_id:
            named = []
            for calendar in self.get_calendars():
                try:
                    display_name = calendar.get_display_name()
                except Exception as e:
                    ## Skip calendars whose display name can't be read; warn only
                    ## when the failure is unexpected (see helper).  Continuing
                    ## ensures one unreadable calendar doesn't abort the lookup.
                    _warn_unreadable_display_name(self.client, calendar, name, e)
                    continue
                named.append((calendar, display_name))
            return self._find_calendar_by_name(named, name)
        if not cal_id and not name:
            return self._first_calendar(self.get_calendars())

        if self.client is None:
            raise ValueError("Unexpected value None for self.client")

        if cal_id is None:
            raise ValueError("Unexpected value None for cal_id")

        if str(URL.objectify(cal_id).canonical()).startswith(str(self.client.url.canonical())):
            url = self.client.url.join(cal_id)
        elif isinstance(cal_id, URL) or (
            isinstance(cal_id, str)
            and (cal_id.startswith("https://") or cal_id.startswith("http://"))
        ):
            if self.url is None:
                raise ValueError("Unexpected value None for self.url")

            url = self.url.join(cal_id)
        else:
            if self.url is None:
                raise ValueError("Unexpected value None for self.url")

            if cal_id is None:
                raise ValueError("Unexpected value None for cal_id")

            ## a cal_id is minted, not preserved - the one other place the
            ## client picks an "@" spelling for itself
            safe = "/@" if self._at_spelling == "@" else "/"
            url = self.url.join(quote(cal_id, safe=safe) + "/")

        return Calendar(self.client, name=name, parent=self, url=url, id=cal_id)


class Principal(DAVObject):
    """
    This class represents a DAV Principal. It doesn't do much, except
    keep track of the URLs for the calendar-home-set, etc.

    A principal MUST have a non-empty DAV:displayname property
    (defined in Section 13.2 of [RFC2518]),
    and a DAV:resourcetype property (defined in Section 13.9 of [RFC2518]).
    Additionally, a principal MUST report the DAV:principal XML element
    in the value of the DAV:resourcetype property.

    (TODO: the resourcetype is actually never checked, and the DisplayName
    is not stored anywhere)
    """

    def __init__(
        self,
        client: Optional["DAVClient"] = None,
        url: str | ParseResult | SplitResult | URL | None = None,
        calendar_home_set: URL | None = None,
        **kwargs: Any,
    ) -> None:
        """
        Returns a Principal.

        End-users usually shouldn't need to construct Principal-objects directly.  Use davclient.principal() to get the principal object of the logged-in user  and davclient.principals() to get other principals.

        Args:
          client: a DAVClient() object
          url: The URL, if known.
          calendar_home_set: the calendar home set, if known

        If url is not given, deduct principal path as well as calendar home set
        path from doing propfinds.
        """
        self._calendar_home_set = calendar_home_set

        super().__init__(client=client, url=url, **kwargs)
        if url is None:
            if self.client is None:
                raise ValueError("Unexpected value None for self.client")

            self.url = self.client.url
            cup = self.get_property(dav.CurrentUserPrincipal())

            if cup is None:
                log.warning("calendar server lacking a feature:")
                log.warning("current-user-principal property not found")
                log.warning("assuming %s is the principal URL" % self.client.url)

            self.url = self.client.url.join(URL.objectify(cup))

    @classmethod
    async def create(
        cls,
        client: "DAVClient",
        url: str | ParseResult | SplitResult | URL | None = None,
        calendar_home_set: URL | None = None,
    ) -> "Principal":
        """
        Create a Principal, discovering URL if not provided.

        This is the recommended way to create a Principal with async clients
        as it handles async URL discovery.

        For sync clients, you can use the regular constructor: Principal(client)

        Args:
            client: A DAVClient or AsyncDAVClient instance
            url: The principal URL (if known)
            calendar_home_set: The calendar home set URL (if known)

        Returns:
            Principal with URL discovered if not provided

        Example (async):
            principal = await Principal.create(async_client)
        """
        # Create principal without URL discovery (pass url even if None to skip sync discovery)
        principal = cls(
            client=client,
            url=url or client.url,
            calendar_home_set=calendar_home_set,
        )

        if url is None:
            # Async URL discovery
            cup = await principal.get_property(dav.CurrentUserPrincipal())
            if cup is None:
                log.warning("calendar server lacking a feature:")
                log.warning("current-user-principal property not found")
                log.warning(f"assuming {client.url} is the principal URL")
            else:
                principal.url = client.url.join(URL.objectify(cup))

        return principal

    def make_calendar(
        self,
        name: str | None = None,
        cal_id: str | None = None,
        supported_calendar_component_set: Any | None = None,
        method=None,
    ) -> "Calendar | Coroutine[Any, Any, Calendar]":
        """
        Convenience method, bypasses the self.calendar_home_set object.
        See CalendarSet.make_calendar for details.

        For async clients, returns a coroutine that must be awaited.
        """
        if self.is_async_client:
            return self._async_make_calendar(name, cal_id, supported_calendar_component_set, method)

        return self.calendar_home_set.make_calendar(
            name,
            cal_id,
            supported_calendar_component_set=supported_calendar_component_set,
            method=method,
        )

    async def _async_make_calendar(
        self,
        name: str | None = None,
        cal_id: str | None = None,
        supported_calendar_component_set: Any | None = None,
        method=None,
    ) -> "Calendar":
        """Async implementation of make_calendar."""
        calendar_home_set = await self._async_get_calendar_home_set()
        return await calendar_home_set.make_calendar(
            name,
            cal_id,
            supported_calendar_component_set=supported_calendar_component_set,
            method=method,
        )

    async def _async_get_calendar_home_set(self) -> "CalendarSet":
        """Async helper to get the calendar home set."""
        if self._calendar_home_set:
            return self._calendar_home_set

        calendar_home_set_url = _first_calendar_home_set(
            await self.get_property(cdav.CalendarHomeSet())
        )
        if calendar_home_set_url:
            self.calendar_home_set = _sanitize_calendar_home_set_url(
                calendar_home_set_url, features=self.client.features
            )
        else:
            self.calendar_home_set = CalendarSet(client=self.client, url=self.url)
        return self._calendar_home_set

    ## TODO: the parameter names name, cal_id and cal_url is quite inconsistent
    ## I think it was made so to make sure the calendar URL was not mixed up
    ## with the caldav base URL - but I still think we should reconsider this
    ## parameter naming
    def calendar(
        self,
        name: str | None = None,
        cal_id: str | None = None,
        cal_url: str | None = None,
    ) -> "Calendar | Coroutine[Any, Any, Calendar]":
        """
        The calendar method will return a calendar object.

        For a full-URL ``cal_id`` or a ``cal_url`` it does not initiate any
        communication with the server and returns the Calendar directly (also
        for async clients).  For a bare ``cal_id``/``name`` it needs the
        calendar home set, which on an async client is resolved with a PROPFIND;
        in that case it returns a coroutine that must be awaited.
        """
        if not cal_url:
            ## For full-URL cal_id, skip calendar_home_set (which may be async-lazy)
            if cal_id and (
                isinstance(cal_id, URL)
                or (
                    isinstance(cal_id, str)
                    and (cal_id.startswith("https://") or cal_id.startswith("http://"))
                )
            ):
                if self.client is None:
                    raise ValueError("Unexpected value None for self.client")
                return Calendar(self.client, url=URL.objectify(cal_id))
            ## A bare cal_id/name needs the calendar home set.  On async clients
            ## that resolution awaits a PROPFIND, so we must hand back a coroutine
            ## rather than evaluating the (lazy, coroutine-valued) home set here.
            if self.is_async_client:
                return self._async_calendar(name, cal_id)
            return self.calendar_home_set.calendar(name, cal_id)
        else:
            if self.client is None:
                raise ValueError("Unexpected value None for self.client")

            return Calendar(self.client, url=self.client.url.join(cal_url))

    async def _async_calendar(
        self,
        name: str | None = None,
        cal_id: str | None = None,
    ) -> "Calendar":
        """Async implementation of calendar() for a bare cal_id/name."""
        calendar_home_set = await self._async_get_calendar_home_set()
        calendar = calendar_home_set.calendar(name, cal_id)
        ## A bare cal_id resolves synchronously even on an async client; a
        ## name lookup hands back a coroutine.
        if inspect.isawaitable(calendar):
            calendar = await calendar
        return calendar

    def get_vcal_address(self) -> "vCalAddress | Coroutine[Any, Any, vCalAddress]":
        """
        Returns the principal, as an icalendar.vCalAddress object.
        For async clients, returns a coroutine that must be awaited.
        """
        if self.is_async_client:
            return self._async_get_vcal_address()
        from icalendar import vCalAddress, vText

        cn = self.get_display_name()
        ids = self.calendar_user_address_set()
        cutype = self.get_property(cdav.CalendarUserType())
        ## A server may advertise calendar-user-address-set and still return it
        ## empty (Xandikos does).  RFC 6638 section 2.4.1: "In the event that a
        ## user has no well-defined identifier for his calendar user address,
        ## the URI of his principal resource can be used."  An *absent*
        ## property is a different thing - that means the user is not enabled
        ## for scheduling at all, and calendar_user_address_set() raises.
        ret = vCalAddress(next((i for i in ids if i), None) or str(self.url))
        ret.params["cn"] = vText(cn)
        ret.params["cutype"] = vText(cutype)
        return ret

    async def _async_get_vcal_address(self) -> "vCalAddress":
        """Async counterpart of get_vcal_address() for use with AsyncDAVClient."""
        from icalendar import vCalAddress, vText

        cn = self.get_display_name()
        if not isinstance(cn, str):
            cn = await cn

        addresses_el = await self.get_property(cdav.CalendarUserAddressSet(), parse_props=False)
        if addresses_el is None:
            raise error.NotFoundError("No calendar user addresses given from server")
        assert not [x for x in addresses_el if x.tag != dav.Href().tag]
        addresses = sorted(list(addresses_el), key=lambda x: -int(x.get("preferred", 0)))
        cutype = await self.get_property(cdav.CalendarUserType())
        ## empty-but-present property: the principal URL is the address,
        ## see the comment in the sync get_vcal_address()
        ret = vCalAddress(next((a.text for a in addresses if a.text), None) or str(self.url))
        ret.params["cn"] = vText(cn)
        ret.params["cutype"] = vText(cutype)
        return ret

    @property
    def calendar_home_set(self):
        if not self._calendar_home_set:
            calendar_home_set_url = _first_calendar_home_set(
                self.get_property(cdav.CalendarHomeSet())
            )
            if calendar_home_set_url:
                self.calendar_home_set = _sanitize_calendar_home_set_url(
                    calendar_home_set_url, features=self.client.features
                )
            else:
                self.calendar_home_set = CalendarSet(client=self.client, url=self.url)
        return self._calendar_home_set

    @calendar_home_set.setter
    def calendar_home_set(self, url) -> None:
        if isinstance(url, CalendarSet):
            self._calendar_home_set = url
            return
        sanitized_url = URL.objectify(url)
        ## TODO: sanitized_url should never be None, this needs more
        ## research.  added here as it solves real-world issues, ref
        ## https://github.com/python-caldav/caldav/pull/56
        if sanitized_url is not None:
            self.client._follow_calendar_home(sanitized_url)
        self._calendar_home_set = CalendarSet(self.client, self.client.url.join(sanitized_url))

    def get_calendars(self) -> "list[Calendar] | Coroutine[Any, Any, list[Calendar]]":
        """
        Return the principal's calendars.

        For sync clients, returns a list of Calendar objects directly.
        For async clients, returns a coroutine that must be awaited.

        Example (sync):
            calendars = principal.get_calendars()

        Example (async):
            calendars = await principal.get_calendars()
        """
        # Delegate to client for dual-mode support
        return self.client.get_calendars(self)

    def calendars(self) -> "list[Calendar] | Coroutine[Any, Any, list[Calendar]]":
        """
        Deprecated: Use :meth:`get_calendars` instead.

        This method is an alias kept for backwards compatibility.
        """
        return self.get_calendars()

    ## TODO: we have code in lib.vcal for constructing icalendar objects,
    ## and from icalendar 7 there is also code in the icalendar library
    ## for this.  The cruft below for constructing the request should be
    ## eliminated.  Also, the async diversion should happen closer to the
    ## bottom of the method, reducing the need of duplicating code
    def freebusy_request(
        self, dtstart, dtend, attendees
    ) -> "dict[str, FreeBusy] | Coroutine[Any, Any, dict]":
        """Sends a freebusy-request for some attendee to the server
        as per RFC6638.

        The answer for each attendee is returned as the server sent it,
        unlike that of :meth:`Calendar.freebusy_request`.

        For async clients, returns a coroutine that must be awaited.
        """
        freebusy_ical = icalendar.Calendar()
        freebusy_ical.add("prodid", "-//tobixen/python-caldav//EN")
        freebusy_ical.add("version", "2.0")
        freebusy_ical.add("method", "REQUEST")
        uid = uuid.uuid4()
        freebusy_comp = icalendar.FreeBusy()
        freebusy_comp.add("uid", uid)
        freebusy_comp.add("dtstamp", datetime.now())
        freebusy_comp.add("dtstart", dtstart)
        freebusy_comp.add("dtend", dtend)
        freebusy_ical.add_component(freebusy_comp)
        outbox = self.schedule_outbox()
        caldavobj = FreeBusy(data=freebusy_ical, parent=self)

        if self.is_async_client:
            return self._async_freebusy_request(outbox, caldavobj, attendees)

        for attendee in attendees:
            caldavobj.add_attendee(attendee, no_default_parameters=True)

        caldavobj.add_organizer()

        response = self.client.post(outbox.url, caldavobj.data, headers=ICALH)
        return response._parse_scheduling_response_objects(parent=self)

    async def _async_freebusy_request(self, outbox, fb_obj, attendees) -> dict:
        """Async implementation of freebusy_request() for async clients."""
        ## TODO: could we have common headers as global variable?
        headers = ICALH
        outbox = await outbox
        for attendee in attendees:
            if isinstance(attendee, Principal):
                attendee = await attendee.get_vcal_address()
            fb_obj.add_attendee(attendee, no_default_parameters=True)
        ## TODO: it's really bad that arbitrary methods returns
        ## a coroutine in async mode.  It's needed to make it much
        ## more clear what methods involves I/O and what methods
        ## doesn't involve I/O in 4.0
        await fb_obj.add_organizer()
        response = await self.client.post(outbox.url, fb_obj.data, headers)
        return response._parse_scheduling_response_objects(parent=self)

    def calendar_user_address_set(
        self,
    ) -> "list[str | None] | Coroutine[Any, Any, list[str | None]]":
        """
        defined in RFC6638
        """
        if self.is_async_client:
            return self._async_calendar_user_address_set()
        _addresses: _Element | None = self.get_property(
            cdav.CalendarUserAddressSet(), parse_props=False
        )

        if _addresses is None:
            raise error.NotFoundError("No calendar user addresses given from server")

        assert not [x for x in _addresses if x.tag != dav.Href().tag]
        addresses = list(_addresses)
        ## possibly the preferred attribute is iCloud-specific.
        ## TODO: do more research on that
        addresses.sort(key=lambda x: -int(x.get("preferred", 0)))
        return [x.text for x in addresses]

    async def _async_calendar_user_address_set(self) -> list[str | None]:
        _addresses = await self.get_property(cdav.CalendarUserAddressSet(), parse_props=False)
        if _addresses is None:
            raise error.NotFoundError("No calendar user addresses given from server")
        assert not [x for x in _addresses if x.tag != dav.Href().tag]
        addresses = list(_addresses)
        addresses.sort(key=lambda x: -int(x.get("preferred", 0)))
        return [x.text for x in addresses]

    def schedule_inbox(self) -> "ScheduleInbox | Coroutine[Any, Any, ScheduleInbox]":
        """
        Returns the schedule inbox, as defined in RFC6638.
        For async clients, returns a coroutine that must be awaited.
        """
        if self.is_async_client:
            return self._async_schedule_inbox()
        return ScheduleInbox(principal=self)

    def schedule_outbox(self) -> "ScheduleOutbox | Coroutine[Any, Any, ScheduleOutbox]":
        """
        Returns the schedule outbox, as defined in RFC6638.
        For async clients, returns a coroutine that must be awaited.
        """
        if self.is_async_client:
            return self._async_schedule_outbox()
        return ScheduleOutbox(principal=self)

    async def _async_schedule_inbox(self) -> "ScheduleInbox":
        url = await self.get_property(cdav.ScheduleInboxURL())
        return ScheduleInbox(client=self.client, url=url)

    async def _async_schedule_outbox(self) -> "ScheduleOutbox":
        url = await self.get_property(cdav.ScheduleOutboxURL())
        return ScheduleOutbox(client=self.client, url=url)


class Calendar(DAVObject):
    """
    The `Calendar` object is used to represent a calendar collection.
    Refer to the RFC for details:
    :rfc:`4791#section-5.3.1`.
    """

    def __init__(
        self,
        client: Optional["DAVClient"] = None,
        url: str | ParseResult | SplitResult | URL | None = None,
        parent: Optional["DAVObject"] = None,
        name: str | None = None,
        id: str | None = None,
        props=None,
        **extra,
    ) -> None:
        """
        Initialize a Calendar object.

        Args:
            client: A DAVClient instance
            url: The url for this calendar. May be a full URL or a relative URL.
            parent: The parent object (typically a CalendarSet or Principal)
            name: The display name for the calendar (stored in props cache)
            id: The calendar id (used when creating new calendars)
            props: A dict with known properties for this calendar
        """
        super().__init__(
            client=client, url=url, parent=parent, id=id, props=props, name=name, **extra
        )

    def _create(
        self, name=None, id=None, supported_calendar_component_set=None, method=None
    ) -> "None | Coroutine[Any, Any, None]":
        """
        Create a new calendar with display name `name` in `parent`.

        For async clients, returns a coroutine that must be awaited.
        """
        if id is None:
            id = str(uuid.uuid4())
        self.id = id

        if method is None:
            if self.client:
                supported = self.client.features.is_supported("create-calendar", return_type=dict)
                if supported["support"] not in ("full", "fragile", "quirk"):
                    raise error.MkcalendarError(
                        "Creation of calendars (allegedly) not supported on this server"
                    )
                if (
                    supported["support"] == "quirk"
                    and supported.get("behaviour") == "mkcol-required"
                ):
                    method = "mkcol"
                else:
                    method = "mkcalendar"
            else:
                method = "mkcalendar"

        path = self.parent.url.join(id + "/")
        self.url = path

        ## A server creating calendars asynchronously (Infomaniak) answers the
        ## MKCALENDAR before the collection exists; the profile says how long
        ## it may take, and we poll for it rather than sleeping that long.
        creation_delay = self._settle_delay("synchronous-write.create-calendar")

        # TODO: mkcalendar seems to ignore the body on most servers?
        # at least the name doesn't get set this way.
        # zimbra gives 500 (!) if body is omitted ...

        prop = dav.Prop()
        display_name = None
        supports_displayname = not self.client or self.client.features.is_supported(
            "create-calendar.set-displayname"
        )
        stable_url = not self.client or self.client.features.is_supported(
            "create-calendar.stable-url"
        )
        # A few servers assign a calendar a canonical URL that differs from the
        # requested cal_id when a display name is set: Zimbra relocates the
        # collection to a display-name-derived path (a collection-level alias
        # lingers at the cal_id and answers PROPFIND/REPORT, but a GET on a child
        # object under it 404s, so the cal_id is not a usable address), while OX
        # always exposes an opaque cal://0/NNN canonical URL.  We still send the
        # display name (it sticks); afterwards, for such servers
        # (create-calendar.stable-url unsupported), we DISCOVER and ADOPT the
        # canonical URL (see _adopt_canonical_url) so that self.url - and every
        # later URL-based operation - points at the address that actually
        # resolves.  This replaces the older "drop the display name" workaround
        # and behaves identically for Zimbra and OX.  We only omit the display
        # name when the server cannot set one at creation at all
        # (create-calendar.set-displayname unsupported).
        if name and supports_displayname:
            display_name = dav.DisplayName(name)
            prop += [display_name]
        elif name:  # not supports_displayname
            log.warning(
                "Creating calendar %r without the requested display name %r: the "
                "server does not support setting a display name when a calendar is "
                "created (create-calendar.set-displayname). The calendar keeps its "
                "requested URL but will have no display name.",
                id,
                name,
            )
        if supported_calendar_component_set:
            sccs = cdav.SupportedCalendarComponentSet()
            for scc in supported_calendar_component_set:
                sccs += cdav.Comp(scc)
            prop += sccs
        if method == "mkcol":
            prop += dav.ResourceType() + [dav.Collection(), cdav.Calendar()]

        set = dav.Set() + prop
        mkcol = (dav.Mkcol() if method == "mkcol" else cdav.Mkcalendar()) + set

        if self.is_async_client:
            return self._async_create(
                path, mkcol, method, name, display_name, stable_url, creation_delay
            )

        response = self._query(
            root=mkcol, query_method=method, url=path, expected_return_value=_CREATED_STATUSES
        )
        _assert_created(response, method)
        if isinstance(getattr(response, "redirected_to", None), URL):
            ## Created at the Location of a redirect
            self.url = self.url.relocate(response.redirected_to)

        if creation_delay:
            self._wait_until(self._exists, creation_delay, "the new calendar to appear")

        # COMPATIBILITY ISSUE
        # name should already be set, but we've seen caldav servers failing
        # on setting the DisplayName on calendar creation
        # (DAViCal, Zimbra, ...).  Doing an attempt on explicitly setting the
        # display name using PROPPATCH.
        if display_name:
            try:
                self.set_properties([display_name])
            except Exception:
                ## TODO: investigate.  Those asserts break.
                try:
                    current_display_name = self.get_display_name()
                    error.assert_(current_display_name == name)
                except Exception:
                    log.warning(
                        "calendar server does not support display name on calendar?  Ignoring",
                        exc_info=True,
                    )

        # On servers that don't keep the calendar at the requested cal_id when a
        # display name is set (create-calendar.stable-url unsupported), re-point
        # self.url to the canonical URL the server actually assigned.
        if display_name and not stable_url:
            self._adopt_canonical_url(name)

    def _exists(self) -> bool:
        """Whether the collection answers a PROPFIND yet (see _create)."""
        try:
            self.get_properties([dav.ResourceType()])
            return True
        except error.NotFoundError:
            return False

    async def _async_exists(self) -> bool:
        """Async twin of :meth:`_exists`."""
        try:
            await self.get_properties([dav.ResourceType()])
            return True
        except error.NotFoundError:
            return False

    def _adopt_canonical_url(self, name) -> None:
        """Re-point ``self.url`` to the server's canonical URL for this calendar.

        Called only for servers where ``create-calendar.stable-url`` is
        unsupported: the calendar just created is reachable under a canonical URL
        that differs from the requested cal_id (Zimbra: a display-name-derived
        path; OX: an opaque ``cal://0/NNN`` segment).  The requested cal_id is not
        a reliable address there (on Zimbra a collection alias answers
        PROPFIND/REPORT but a GET on a child object 404s).  We locate the calendar
        by the display name we just set and adopt its URL so later URL-based
        operations resolve.

        Best effort: if the calendar can't be located (or its name is ambiguous
        because another calendar already shares it), ``self.url`` is left at the
        requested URL.
        """
        requested = self.url.canonical()
        try:
            relocated = [
                cal.url
                for cal in self.parent.calendars()
                if _safe_display_name(cal) == name and cal.url.canonical() != requested
            ]
        except Exception:
            log.warning("Could not list calendars to discover canonical URL", exc_info=True)
            return
        self._adopt_relocated_url(name, relocated)

    async def _async_adopt_canonical_url(self, name) -> None:
        """Async twin of :meth:`_adopt_canonical_url`."""
        try:
            cals = await self.parent.calendars()
        except Exception:
            log.warning("Could not list calendars to discover canonical URL (async)", exc_info=True)
            return
        requested = self.url.canonical()
        relocated = []
        for cal in cals:
            try:
                display_name = await cal.get_display_name()
            except Exception:
                ## a calendar that refuses to report its display name is not a match
                continue
            if display_name == name and cal.url.canonical() != requested:
                relocated.append(cal.url)
        self._adopt_relocated_url(name, relocated)

    def _adopt_relocated_url(self, name, relocated: list) -> None:
        """Adopt the one relocated URL found, or keep the requested one.

        Shared by :meth:`_adopt_canonical_url` and its async twin.  An
        ambiguous display name is deliberately *not* resolved by picking the
        first candidate: the other candidate is typically a pre-existing,
        unrelated calendar, and adopting it would send every later
        ``add_event()``, ``search()`` and ``delete()`` to the wrong calendar
        while orphaning the one just created.
        """
        if not relocated:
            return
        if len(relocated) > 1:
            log.warning(
                "%d calendars are named %r, so the canonical URL of the calendar just "
                "created is ambiguous; keeping the requested URL (%s) rather than risk "
                "adopting a pre-existing unrelated calendar",
                len(relocated),
                name,
                self.url,
            )
            return
        self.url = relocated[0]

    async def _async_create(
        self, path, mkcol, method, name, display_name, stable_url, creation_delay=0
    ) -> None:
        """Async implementation of _create (call via _create, not directly)."""
        import asyncio

        response = await self._query(
            root=mkcol, query_method=method, url=path, expected_return_value=_CREATED_STATUSES
        )
        _assert_created(response, method)
        if isinstance(getattr(response, "redirected_to", None), URL):
            ## Created at the Location of a redirect
            self.url = self.url.relocate(response.redirected_to)

        if creation_delay:
            await self._async_wait_until(
                self._async_exists, creation_delay, "the new calendar to appear"
            )

        # COMPATIBILITY ISSUE - try to set display name explicitly
        if display_name:
            try:
                await self.set_properties([display_name])
            except Exception:
                try:
                    current_display_name = await self.get_property(dav.DisplayName())
                    error.assert_(current_display_name == name)
                except Exception:
                    log.warning(
                        "calendar server does not support display name on calendar?  Ignoring",
                        exc_info=True,
                    )

        # See _adopt_canonical_url (sync) - re-point self.url on unstable servers.
        if display_name and not stable_url:
            await self._async_adopt_canonical_url(name)

    def delete(self, wipe=None):
        """Delete the calendar.

        For async clients, returns a coroutine that must be awaited.

        wipe: tristate controlling cleanup behaviour
          None (default) – wipe all objects instead of deleting if the server
                           doesn't support calendar deletion
          True           – wipe all objects and return without deleting the
                           calendar itself (useful for servers where deletion
                           moves calendars to a trashbin)
          False          – always attempt to delete the calendar via HTTP DELETE
        """
        if self.is_async_client:
            return self._async_delete_calendar(wipe=wipe)

        if wipe is True:
            try:
                objects = list(self.search())
            except error.NotFoundError:
                return
            for obj in objects:
                try:
                    obj.delete()
                except error.NotFoundError:
                    pass
            return

        ## TODO: remove quirk handling from the functional tests
        ## TODO: this needs test code
        quirk_info = self.client.features.is_supported("delete-calendar", dict)
        if wipe is None:
            wipe = not self.client.features.is_supported("delete-calendar")
        if quirk_info["support"] == "fragile":
            ## Do some retries on deleting the calendar
            for _ in range(0, 20):
                try:
                    super().delete()
                except error.DeleteError:
                    pass
                try:
                    self.get_events()
                    sleep(0.3)
                except error.NotFoundError:
                    wipe = False
                    break

        if wipe:
            return self.delete(wipe=True)
        super().delete()

        ## A server deleting calendars asynchronously (Infomaniak) answers the
        ## DELETE before the collection is gone; poll for up to the delay, so
        ## a calendar re-created under the same id does not meet the old one.
        deletion_delay = self._settle_delay("synchronous-write.delete-calendar")
        if deletion_delay:
            self._wait_until(lambda: not self._exists(), deletion_delay, "the calendar to go away")

    async def _async_delete_calendar(self, wipe=None):
        """Async implementation of Calendar.delete()."""
        import asyncio

        if wipe is True:
            try:
                objects = await self.search()
            except error.NotFoundError:
                return
            for obj in objects:
                try:
                    await obj.delete()
                except error.NotFoundError:
                    pass
            return

        quirk_info = self.client.features.is_supported("delete-calendar", dict)
        if wipe is None:
            wipe = not self.client.features.is_supported("delete-calendar")

        if quirk_info["support"] == "fragile":
            # Do some retries on deleting the calendar
            for _ in range(0, 20):
                try:
                    await self._async_delete()
                except error.DeleteError:
                    pass
                try:
                    await self.search(event=True)
                    await asyncio.sleep(0.3)
                except error.NotFoundError:
                    wipe = False
                    break

        if wipe:
            await self._async_delete_calendar(wipe=True)
            return
        await self._async_delete()

        # See delete() (sync) - wait for an asynchronous deletion to land.
        deletion_delay = self._settle_delay("synchronous-write.delete-calendar")
        if deletion_delay:

            async def gone() -> bool:
                return not await self._async_exists()

            await self._async_wait_until(gone, deletion_delay, "the calendar to go away")

    def _supported_components_from_response(self, response: Any, with_fallback: bool) -> list[Any]:
        """Extract supported component types from a propfind DAVResponse.

        Both the sync and async paths produce a DAVResponse via propfind,
        which always populates response.results via the protocol layer.
        """
        for result in response.results or []:
            components = result.properties.get(cdav.SupportedCalendarComponentSet().tag)
            if components:
                return components
        ## Property absent: RFC 4791 s.5.2.3 says accept all types; trim by known server limits
        if not with_fallback:
            raise error.PropfindError("supported-calendar-component-set not supported")
        rfc_default = ["VEVENT"]
        if self.client and self.client.features.is_supported("save-load.todo"):
            rfc_default.append("VTODO")
        if self.client and self.client.features.is_supported("save-load.journal"):
            rfc_default.append("VJOURNAL")
        return rfc_default

    def get_supported_components(
        self, with_fallback=True, use_cached=False
    ) -> "list[Any] | Coroutine[Any, Any, list[Any]]":
        """
        returns a list of component types supported by the calendar, in
        string format (typically ['VJOURNAL', 'VTODO', 'VEVENT'])

        With ``use_cached``, a set already in ``props`` - from the
        get_calendars() listing - is returned without asking the server.

        RFC 4791 section 5.2.3: supported-calendar-component-set is optional.
        When absent, the server MUST accept all component types, so we return
        the RFC default list (trimmed by known server limitations from
        compatibility hints) rather than raising or returning empty.
        See https://github.com/python-caldav/caldav/issues/653
        """
        if self.url is None:
            raise ValueError("Unexpected value None for self.url")
        cached = self.props.get(cdav.SupportedCalendarComponentSet.tag) if use_cached else None
        if cached:
            return self.client._value_or_coroutine(list(cached))
        if self.is_async_client:
            return self._async_get_supported_components(with_fallback)
        props = [cdav.SupportedCalendarComponentSet()]
        response = self.get_properties(props, parse_response_xml=False)
        return self._supported_components_from_response(response, with_fallback)

    async def _async_get_supported_components(self, with_fallback=True) -> list[Any]:
        props = [cdav.SupportedCalendarComponentSet()]
        response = await self.get_properties(props, parse_response_xml=False)
        return self._supported_components_from_response(response, with_fallback)

    def save_with_invites(
        self, ical: str, attendees, increase_seqno: bool = True, **attendeeoptions
    ) -> "CalendarObjectResource | Coroutine[Any, Any, CalendarObjectResource]":
        """
        sends a schedule request to the server.  Equivalent with add_event, add_todo, etc,
        but the attendees will be added to the ical object before sending it to the server.

        ``increase_seqno`` is passed on to
        :meth:`CalendarObjectResource.save`, see there.

        For async clients, returns a coroutine that must be awaited.
        """
        if self.is_async_client:
            return self._async_save_with_invites(
                ical, attendees, increase_seqno=increase_seqno, **attendeeoptions
            )
        ## TODO: consolidate together with save_*
        obj = self._calendar_comp_class_by_data(ical)(data=ical, client=self.client)
        obj.parent = self
        obj.add_organizer()
        for attendee in attendees:
            obj.add_attendee(attendee, **attendeeoptions)
        obj.id = obj.icalendar_instance.walk("vevent")[0]["uid"]
        obj.save(increase_seqno=increase_seqno)
        return obj

    async def _async_save_with_invites(
        self, ical: str, attendees, increase_seqno: bool = True, **attendeeoptions
    ):
        """Async implementation of save_with_invites() for async clients."""
        obj = self._calendar_comp_class_by_data(ical)(data=ical, client=self.client)
        obj.parent = self
        await obj.add_organizer()
        for attendee in attendees:
            if isinstance(attendee, Principal):
                attendee = await attendee.get_vcal_address()
            obj.add_attendee(attendee, **attendeeoptions)
        obj.id = obj.icalendar_instance.walk("vevent")[0]["uid"]
        await obj.save(increase_seqno=increase_seqno)
        return obj

    def _use_or_create_ics(self, ical, objtype, **ical_data):
        add_vtimezones = ical_data.pop("add_vtimezones", None)
        if ical_data or (
            (isinstance(ical, str) or isinstance(ical, bytes))
            and b"BEGIN:VCALENDAR" not in to_wire(ical)
        ):
            ## TODO: the ical_fragment code is not much tested
            if ical and "ical_fragment" not in ical_data:
                ical_data["ical_fragment"] = ical
            if add_vtimezones is None:
                add_vtimezones = not (
                    self.client
                    and self.client.features.is_supported("save-load.icalendar.olson-tzid")
                )
            return vcal.create_ical(objtype=objtype, add_vtimezones=add_vtimezones, **ical_data)
        return ical

    def add_object(
        self,
        ## TODO: this should be made optional.  The class may be given in the ical object.
        ## TODO: also, accept a string.
        objclass: type[DAVObject],
        ## TODO: ical may also be a vobject or icalendar instance
        ical: str | None = None,
        no_overwrite: bool = False,
        no_create: bool = False,
        increase_seqno: bool = True,
        **ical_data,
    ) -> "CalendarObjectResource | Coroutine[Any, Any, CalendarObjectResource]":
        """Add a new calendar object (event, todo, journal) to the calendar.

        This method is for adding new content to the calendar.  To update
        an existing object, fetch it first and use ``object.save()``.

        Args:
          objclass: Event, Journal or Todo
          ical: ical object (text, icalendar or vobject instance)
          no_overwrite: existing calendar objects should not be overwritten
          no_create: don't create a new object, existing calendar objects should be updated
          increase_seqno: bump SEQUENCE if the ical data carries one.  Defaults to
            True; pass False when storing data verbatim (sync, copy, import).
            See :meth:`CalendarObjectResource.save`.
          add_vtimezones: add a VTIMEZONE for every TZID lacking one that
            icalendar knows, when the object is built or amended from
            properties.  Defaults to True unless the server hint
            ``save-load.icalendar.olson-tzid`` says the server handles a
            bare TZID.  Ignored when ``ical`` is a complete VCALENDAR (text
            or object) and no properties are given.
          dtstart: properties to be inserted into the icalendar object
          dtend: properties to be inserted into the icalendar object
          summary: properties to be inserted into the icalendar object
          alarm_trigger: when given, one alarm will be added
          alarm_action: when given, one alarm will be added
          alarm_attach: when given, one alarm will be added

        Note that the list of parameters going into the icalendar
        object and alarms is not complete.  Refer to the RFC or the
        icalendar library for a full list of properties.
        """
        o = objclass(
            self.client,
            data=self._use_or_create_ics(
                ical, objtype=f"V{objclass.__name__.upper()}", **ical_data
            ),
            parent=self,
        )
        if self.is_async_client:
            return self._async_add_object_finish(
                o, no_overwrite=no_overwrite, no_create=no_create, increase_seqno=increase_seqno
            )
        o = o.save(
            no_overwrite=no_overwrite,
            no_create=no_create,
            increase_seqno=increase_seqno,
            only_this_recurrence=None,
        )
        ## TODO: Saving nothing is currently giving an object with None as URL.
        ## This should probably be changed in some future version to raise an error
        ## See also CalendarObjectResource.save()
        if o.url is not None:
            o._handle_reverse_relations(fix=True)
        return o

    async def _async_add_object_finish(
        self, o, no_overwrite=False, no_create=False, increase_seqno=True
    ):
        """Async helper for add_object(): awaits save() then handles reverse relations."""
        o = await o.save(
            no_overwrite=no_overwrite,
            no_create=no_create,
            increase_seqno=increase_seqno,
            only_this_recurrence=None,
        )
        if o.url is not None:
            await o._handle_reverse_relations(fix=True)
        return o

    def add_event(self, *largs, **kwargs) -> "Event | Coroutine[Any, Any, Event]":
        """
        Add an event to the calendar.

        Returns ``self.add_object(Event, ...)`` - see :meth:`add_object`
        """
        return self.add_object(Event, *largs, **kwargs)

    def add_todo(self, *largs, **kwargs) -> "Todo | Coroutine[Any, Any, Todo]":
        """
        Add a todo/task to the calendar.

        Returns ``self.add_object(Todo, ...)`` - see :meth:`add_object`
        """
        return self.add_object(Todo, *largs, **kwargs)

    def add_journal(self, *largs, **kwargs) -> "Journal | Coroutine[Any, Any, Journal]":
        """
        Add a journal entry to the calendar.

        Returns ``self.add_object(Journal, ...)`` - see :meth:`add_object`
        """
        return self.add_object(Journal, *largs, **kwargs)

    ## Deprecated aliases - use add_* instead
    ## These will be removed in a future version

    def save_object(
        self, *largs, **kwargs
    ) -> "CalendarObjectResource | Coroutine[Any, Any, CalendarObjectResource]":
        """
        Deprecated: Use :meth:`add_object` instead.

        This method is an alias kept for backwards compatibility.
        See https://github.com/python-caldav/caldav/issues/71
        """
        return self.add_object(*largs, **kwargs)

    def save_event(self, *largs, **kwargs) -> "Event | Coroutine[Any, Any, Event]":
        """
        Deprecated: Use :meth:`add_event` instead.

        This method is an alias kept for backwards compatibility.
        See https://github.com/python-caldav/caldav/issues/71
        """
        return self.add_event(*largs, **kwargs)

    def save_todo(self, *largs, **kwargs) -> "Todo | Coroutine[Any, Any, Todo]":
        """
        Deprecated: Use :meth:`add_todo` instead.

        This method is an alias kept for backwards compatibility.
        See https://github.com/python-caldav/caldav/issues/71
        """
        return self.add_todo(*largs, **kwargs)

    def save_journal(self, *largs, **kwargs) -> "Journal | Coroutine[Any, Any, Journal]":
        """
        Deprecated: Use :meth:`add_journal` instead.

        This method is an alias kept for backwards compatibility.
        See https://github.com/python-caldav/caldav/issues/71
        """
        return self.add_journal(*largs, **kwargs)

    def save(self, method=None) -> "Calendar | Coroutine[Any, Any, Calendar]":
        """
        The save method for a calendar is only used to create it, for now.
        We know we have to create it when we don't have a url.

        For async clients, returns a coroutine that must be awaited.

        Returns:
         * self
        """
        if self.url is None:
            # Get display name from props cache
            display_name = self.props.get("{DAV:}displayname")
            if self.is_async_client:
                return self._async_save(display_name, method)

            self._create(id=self.id, name=display_name, method=method, **self.extra_init_options)
        return self

    async def _async_save(self, display_name, method=None):
        """Async implementation of save."""
        await self._create(name=display_name, id=self.id, method=method, **self.extra_init_options)
        return self

    # def data2object_class

    def _build_multiget_root(self, event_urls: Iterable[URL]) -> cdav.CalendarMultiGet:
        """Build the calendar-multiget REPORT body for the given hrefs.

        Pure (no I/O) — shared by the sync and async multiget twins.
        """
        if self.url is None:
            raise ValueError("Unexpected value None for self.url")
        prop = dav.Prop() + [cdav.CalendarData(), dav.GetEtag(), cdav.ScheduleTag()]
        features = getattr(self.client, "features", None)
        return (
            cdav.CalendarMultiGet()
            + prop
            + [dav.Href(value=at_spelling_for_report_href(features, u.path)) for u in event_urls]
        )

    def _extract_multiget_results(
        self, response: Any, raise_notfound: bool
    ) -> list[tuple[str, str, dict[str, str]]]:
        """Turn a multiget REPORT response into ``(href, calendar_data, tags)``
        tuples, ``tags`` being the ETag and Schedule-Tag props found.

        Pure (no I/O) — shared by the sync and async multiget twins.
        """
        tag_names = (dav.GetEtag.tag, cdav.ScheduleTag.tag)
        results = response.expand_simple_props(
            [cdav.CalendarData(), dav.GetEtag(), cdav.ScheduleTag()]
        )
        if raise_notfound:
            for href, status in response.statuses.items():
                if status and "404" in status:
                    raise error.NotFoundError(f"Status {status} in {href}")
        return [
            (
                r,
                results[r][cdav.CalendarData.tag],
                {t: results[r][t] for t in tag_names if results[r].get(t)},
            )
            for r in results
        ]

    def _multiget(
        self, event_urls: Iterable[URL], raise_notfound: bool = False
    ) -> list[tuple[str, str, dict[str, str]]]:
        """get multiple events' data, ETags and Schedule-Tags.

        TODO: Does it overlap the _request_report_build_resultlist method?
        """
        # RFC 4791 section 7.9: "the 'Depth' header MUST be ignored by the
        # server and SHOULD NOT be sent by the client" for calendar-multiget
        response = self._query(self._build_multiget_root(event_urls), None, "report")
        return self._extract_multiget_results(response, raise_notfound)

    def _post_multiget(self, results: Iterable[tuple[str, str, dict[str, str]]]) -> list[_CC]:
        """Post-processing shared by multiget and _async_multiget_objects."""
        return [
            self._calendar_comp_class_by_data(data)(
                self.client,
                # Quote path to handle servers returning unencoded spaces (e.g., Zimbra)
                url=self.url.join(quote_href(str(url), safe="/:@", preserve_at=self._preserve_at)),
                data=data,
                parent=self,
                props=dict(tags) or None,
            )._keep_raw_data(data)
            for url, data, tags in results
        ]

    def multiget(
        self, event_urls: Iterable[URL], raise_notfound: bool = False
    ) -> "list[_CC] | Coroutine[Any, Any, list[_CC]]":
        """
        get multiple events' data
        TODO: Does it overlap the _request_report_build_resultlist method?
        @author mtorange@gmail.com (refactored by Tobias)
        """
        if self.is_async_client:
            return self._async_multiget_objects(event_urls, raise_notfound=raise_notfound)
        return self._post_multiget(self._multiget(event_urls, raise_notfound=raise_notfound))

    async def _async_multiget(
        self, event_urls: Iterable[URL], raise_notfound: bool = False
    ) -> list[tuple[str, str, dict[str, str]]]:
        response = await self._query(self._build_multiget_root(event_urls), None, "report")
        return self._extract_multiget_results(response, raise_notfound)

    async def _async_multiget_objects(
        self, event_urls: Iterable[URL], raise_notfound: bool = False
    ) -> list[_CC]:
        """Async version of multiget."""
        return self._post_multiget(
            await self._async_multiget(event_urls, raise_notfound=raise_notfound)
        )

    def _assign_multiget_data(
        self, unloaded: list, results: Iterable[tuple[str, str, dict[str, str]]]
    ) -> None:
        """Assign multiget (href, data, tags) results onto the matching unloaded objects.

        Shared post-processing for _batch_load_objects and its async twin: index
        the results by normalised URL (quoting to match servers that return
        unencoded spaces, e.g. Zimbra) and set obj.data on each match.

        Both sides of the comparison are unquoted before matching.  Servers
        disagree on what to percent-encode, and the object URLs themselves
        went through `quote()` with the default `safe="/"` -- so a UID of the
        conventional `<something>@<domain>` form ends up as `%40` on one side
        and `@` on the other.  Comparing the unquoted forms makes the two
        spellings equal instead of silently dropping the object.  The href
        arrives decoded already, so it is quoted without a second decode,
        which would turn the ``%2F`` of a UID holding a ``/`` into a ``/``.
        """
        url_to_data = {
            unquote(
                str(self.url.join(quote_href(str(href), safe="/:@", preserve_at=self._preserve_at)))
            ): (data, tags)
            for href, data, tags in results
        }
        for obj in unloaded:
            key = unquote(str(obj.url))
            if key in url_to_data:
                data, tags = url_to_data[key]
                obj.data = data
                obj._keep_raw_data(data)
                obj.props.update(tags)

    def _batch_load_objects(self, objects: list, reload: bool = False) -> None:
        """Load unloaded objects from the list in a single calendar-multiget REPORT.

        Already-loaded objects are skipped, unless ``reload``: then all are
        loaded again.  If the REPORT fails, falls back to individual
        obj.load() calls per object; a per-object failure is logged at debug
        level and otherwise swallowed, so callers can filter on is_loaded()
        afterward.
        """
        unloaded = list(objects) if reload else [o for o in objects if not o.is_loaded()]
        if not unloaded:
            return
        try:
            self._assign_multiget_data(unloaded, self._multiget([o.url for o in unloaded]))
        except Exception:
            logging.error("Batch multiget failed, falling back to individual loads", exc_info=True)
            for obj in unloaded:
                try:
                    obj.load(only_if_unloaded=not reload)
                except Exception:
                    ## Deliberate: this method's contract is that the caller
                    ## filters on is_loaded() afterwards, so one object that
                    ## cannot be fetched must not abort the rest.  Logged at
                    ## debug rather than warning because the batch failure above
                    ## is already an error-level line, and a large batch would
                    ## otherwise produce a wall of warnings.
                    log.debug("Individual load failed for %s", obj.url, exc_info=True)

    async def _async_batch_load_objects(self, objects: list, reload: bool = False) -> None:
        """Async version of _batch_load_objects.

        The post-processing is shared via _assign_multiget_data(); the only
        sync/async difference is the await on the multiget REPORT and on the
        per-object fallback load().
        """
        unloaded = list(objects) if reload else [o for o in objects if not o.is_loaded()]
        if not unloaded:
            return
        try:
            self._assign_multiget_data(
                unloaded, await self._async_multiget([o.url for o in unloaded])
            )
        except Exception:
            logging.error(
                "Async batch multiget failed, falling back to individual loads", exc_info=True
            )
            for obj in unloaded:
                try:
                    load_result = obj.load(only_if_unloaded=not reload)
                    if inspect.isawaitable(load_result):
                        await load_result
                except Exception:
                    ## Same contract as the sync twin above: skip and let the
                    ## caller filter on is_loaded().
                    log.debug("Individual load failed for %s", obj.url, exc_info=True)

    def calendar_multiget(self, *largs, **kwargs):
        """
        get multiple events' data
        @author mtorange@gmail.com
        (refactored by Tobias)
        This is for backward compatibility.  It may be removed in a later release.
        """
        return list(self.multiget(*largs, **kwargs))

    def date_search(
        self,
        start: datetime,
        end: datetime | None = None,
        compfilter: None = "VEVENT",
        expand: bool | Literal["maybe"] = "maybe",
        verify_expand: bool = False,
    ) -> Sequence["CalendarObjectResource"]:
        # type (TimeStamp, TimeStamp, str, str) -> CalendarObjectResource
        """
        .. deprecated:: 3.0
            Use :meth:`search` instead. This method will be removed in 4.0.

        Search events by date in the calendar.

        Args:
            start: Start of the date range to search.
            end: End of the date range (optional for open-ended search).
            compfilter: Component type to search for. Defaults to "VEVENT".
                Set to None to fetch all calendar components.
            expand: Should recurrent events be expanded? Default "maybe"
                becomes True unless the search is open-ended.
            verify_expand: Not in use anymore, kept for backward compatibility.

        Returns:
            List of CalendarObjectResource objects matching the search.

        Example (migrate to search)::

            # Legacy (deprecated):
            events = calendar.date_search(start, end, expand=True)

            # Recommended:
            events = calendar.search(start=start, end=end, event=True, expand=True)
        """
        ## date_search will be removed in 4.0
        warnings.warn(
            "use `calendar.search rather than `calendar.date_search`",
            DeprecationWarning,
            stacklevel=2,
        )

        if verify_expand:
            logging.warning(
                "verify_expand in date_search does not work anymore, as we're doing client side expansion instead"
            )

        ## for backward compatibility - expand should be false
        ## in an open-ended date search, otherwise true
        if expand == "maybe":
            expand = start is not None and end is not None

        if compfilter == "VEVENT":
            comp_class = Event
        elif compfilter == "VTODO":
            comp_class = Todo
        else:
            comp_class = None

        objects = self.search(
            start=start,
            end=end,
            comp_class=comp_class,
            expand=expand,
            split_expanded=False,
        )

        return objects

    ## TODO: this logic has been partly duplicated in calendar_multiget, but
    ## the code there is much more readable and condensed than this.
    ## Can code below be refactored?
    def _post_request_report_build_resultlist(self, response, comp_class, props_):
        """Shared post-processing for _request_report_build_resultlist."""
        matches = []
        ## The search REPORT asks for getetag and schedule-tag (and some
        ## servers, like GMX, send getetag anyway); left unexpanded they
        ## would be cached as XML elements rather than as strings
        for tag_prop in (dav.GetEtag, cdav.ScheduleTag):
            if not any(p.tag == tag_prop.tag for p in props_):
                props_ = props_ + [tag_prop()]
        results = response.expand_simple_props(props_)
        for r in results:
            pdata = results[r]
            for tag in (dav.GetEtag.tag, cdav.ScheduleTag.tag):
                if pdata.get(tag) is None:
                    pdata.pop(tag, None)
            if cdav.CalendarData.tag in pdata:
                cdata = pdata.pop(cdav.CalendarData.tag)
                comp_class_ = (
                    self._calendar_comp_class_by_data(cdata) if comp_class is None else comp_class
                )
            else:
                cdata = None
            if comp_class_ is None:
                ## no CalendarData fetched - which is normal i.e. when doing a sync-token report and only asking for the URLs
                comp_class_ = CalendarObjectResource
            url = self._href_to_url(r)
            ## icloud hack - icloud returns the calendar URL as well as the calendar item URLs
            if self.url.join(url) == self.url:
                continue
            matches.append(
                comp_class_(
                    self.client,
                    url=self.url.join(url),
                    data=cdata,
                    parent=self,
                    props=pdata,
                )._keep_raw_data(cdata)
            )
        return (response, matches)

    def _href_to_url(self, href: str) -> "URL | str":
        """An href from a multistatus, ready for ``self.url.join()``."""
        url = URL(href)
        if url.hostname is None:
            # Quote when result is not a full URL
            return quote_href(href, preserve_at=self._preserve_at)
        return url

    def _request_report_build_resultlist(
        self, xml, comp_class=None, props=None, no_calendardata=False, depth=1
    ) -> "tuple[Any, list[CalendarObjectResource]] | Coroutine[Any, Any, tuple[Any, list[CalendarObjectResource]]]":
        """
        Takes some input XML, does a report query on a calendar object
        and returns the resource objects found.

        ``depth`` is 1 for calendar-query; sync-collection needs 0
        (RFC 6578 section 3.2).

        For async clients, returns a coroutine that must be awaited.
        """
        props_ = [cdav.CalendarData()] if props is None else [cdav.CalendarData()] + props
        if self.is_async_client:
            return self._async_request_report_build_resultlist(xml, comp_class, props_, depth)
        response = self._query(xml, depth, "report")
        return self._post_request_report_build_resultlist(response, comp_class, props_)

    async def _async_request_report_build_resultlist(self, xml, comp_class, props_, depth=1):
        """Async implementation of _request_report_build_resultlist."""
        response = await self._query(xml, depth, "report")
        return self._post_request_report_build_resultlist(response, comp_class, props_)

    def _populate_searcher(self, my_searcher, searchargs: dict, sort_reverse: bool) -> None:
        """Populate a CalDAVSearcher from a dict of search keyword arguments.

        Shared by :meth:`searcher` and :meth:`search`.
        """
        for key in searchargs:
            assert key[0] != "_"  ## not allowed
            alias = key
            if key == "class_":  ## because class is a reserved word
                alias = "class"
            if key == "no_category":
                alias = "no_categories"
            if key == "no_class_":
                alias = "no_class"
            if key == "sort_keys":
                if isinstance(searchargs["sort_keys"], str):
                    searchargs["sort_keys"] = [searchargs["sort_keys"]]
                for sortkey in searchargs["sort_keys"]:
                    my_searcher.add_sort_key(sortkey, sort_reverse)
            elif key == "sort_reverse":
                pass  # handled with sort_keys
            elif key == "comp_class" or key in my_searcher.__dataclass_fields__:
                value = searchargs[key]
                if (
                    key in ("start", "end", "alarm_start", "alarm_end")
                    and isinstance(value, _date)
                    and not isinstance(value, datetime)
                ):
                    value = datetime(value.year, value.month, value.day, tzinfo=timezone.utc)
                setattr(my_searcher, key, value)
            elif alias.startswith("no_"):
                my_searcher.add_property_filter(alias[3:], searchargs[key], operator="undef")
            else:
                my_searcher.add_property_filter(alias, searchargs[key])

    def searcher(self, **searchargs) -> "CalDAVSearcher":
        """Create a searcher object for building complex search queries.

        This is the recommended way to perform advanced searches. The
        returned searcher can have filters added, and then be executed:

        .. code-block:: python

            searcher = calendar.searcher(event=True, start=..., end=...)
            searcher.add_property_filter("SUMMARY", "meeting")
            results = searcher.search()

        For simple searches, use :meth:`search` directly instead.

        :param searchargs: Search parameters (same as for :meth:`search`)
        :return: A CalDAVSearcher bound to this calendar

        See :class:`caldav.search.CalDAVSearcher` for available filter methods.
        """
        from .search import CalDAVSearcher

        my_searcher = CalDAVSearcher()
        my_searcher._calendar = self
        self._populate_searcher(my_searcher, searchargs, searchargs.get("sort_reverse", False))
        return my_searcher

    def search(
        self,
        xml: str = None,
        server_expand: bool = False,
        split_expanded: bool = True,
        sort_reverse: bool = False,
        props: list[cdav.CalendarData] | None = None,
        filters=None,
        post_filter=None,
        _hacks=None,
        compatibility_workarounds: bool | None = None,
        **searchargs,
    ) -> "list[_CC] | Coroutine[Any, Any, list[_CC]]":
        """Sends a search request towards the server, processes the
        results if needed and returns the objects found.

        Refactoring 2025-11: a new class
        class:`caldav.search.CalDAVSearcher` has been made, and
        this method is sort of a wrapper for
        CalDAVSearcher.search, ensuring backward
        compatibility.  The documentation may be slightly overlapping.

        I believe that for simple tasks, this method will be easier to
        use than the new interface, hence there are no plans for the
        foreseeable future to deprecate it.  This search method will
        continue working as it has been doing before for all
        foreseeable future.  I believe that for simple tasks, this
        method will be easier to use than to construct a
        CalDAVSearcher object and do searches from there.  The
        refactoring was made necessary because the parameter list to
        `search` was becoming unmanagable.  Advanced searches should
        be done via the new interface.

        Caveat: The searching is done on the server side, the RFC is
        not very crystal clear on many of the corner cases, and
        servers often behave differently when presented with a search
        request.  There is planned work to work around server
        incompatibilities on the client side, but as for now
        complicated searches will give different results on different
        servers.

        If parsing an object from the server raises ``ValueError``, the
        client-side filter will log the object's URL and the error. It keeps
        the original object even if it does not match the search filters. Accessing its
        ``icalendar_component`` property raises ``ValueError``.

        ``todo`` - searches explicitly for todo.  Unless
        ``include_completed`` is specified, there is some special
        logic ensuring only pending tasks is returned.

        There is corresponding ``event`` and ``journal`` bools to
        specify that the search should be only for events or journals.
        When neither are set, one should expect to get all objects
        returned - but quite some calendar servers will return
        nothing.  This will be solved client-side in the future, as
        for 2.0 it's recommended to search separately for tasks,
        events and journals to ensure consistent behaviour across
        different calendar servers and providers.

        ``sort_keys`` refers to (case-insensitive) properties in the
        icalendar object, ``sort_reverse`` can also be given.  The
        sorting will be done client-side.

        Use ``start`` and ``end`` for time-range searches.  Open-ended
        searches are supported (i.e. "everything in the future"), but
        it's recommended to use closed ranges (i.e. have an "event
        horizon" of a year and ask for "everything from now and one
        year ahead") and get the data expanded.

        All-day events and floating times have no time zone.  With a
        timezone-aware ``start``/``end`` they are matched in that time
        zone, otherwise in the time zone of the Python process; a plain
        ``date`` is taken as midnight UTC.  As the server can't do this,
        a time-range search asks it for one extra day on each side and
        filters the result client-side, unless ``post_filter=False``.

        With the boolean ``expand`` set, you don't have to think too
        much about recurrences - they will be expanded, and with the
        (default) ``split_expanded`` set, each recurrence will be
        returned as a separate list object (otherwise all recurrences
        will be put into one ``VCALENDAR`` and returned as one
        ``Event``).  This makes it safe to use the ``event.component``
        property.  The non-expanded resultset may include events where
        the timespan doesn't match the date interval you searched for,
        as well as items with multiple components ("special"
        recurrences), meaning you may need logic on the client side to
        handle the recurrences.  *Only time range searches over closed
        time intervals may be expanded*.

        As for 2.0, the expand-logic is by default done on the
        client-side, for consistent results across various server
        incompabilities.  However, you may force server-side expansion
        by setting ``server_expand=True``

        Text attribute search parameters can be given to query the
        "properties" in the calendar data: category, uid, summary,
        comment, description, location, status.  According to the RFC,
        a substring search should be done.

        You may use no_category, no_summary, etc to search for objects
        that are missing those attributes.

        Negated text matches are not supported yet.

        For power-users, those parameters are also supported:

         * ``xml`` - use this search query, and ignore other filter parameters
         * ``comp_class`` - alternative to the ``event``, ``todo`` or ``journal`` booleans described above.
         * ``filters`` - other kind of filters (in lxml tree format)

        """
        ## Late import to avoid cyclic imports
        from .search import CalDAVSearcher

        ## This is basically a wrapper for CalDAVSearcher.search
        ## The logic below will massage the parameters in ``searchargs``
        ## and put them into the CalDAVSearcher object.

        ## In caldav 1, expand could be set to True, False, "server" or "client".
        ## in caldav 2, the extra argument `server_expand` was introduced
        ## and usage of "server"/"client" was deprecated.
        ## In caldav 3, the support for "server" or "client" will be shedded.
        ## For server-side expansion, set `expand=True, server_expand=True`
        assert isinstance(searchargs.get("expand", True), bool)

        ## Transfer all the arguments to CalDAVSearcher
        my_searcher = CalDAVSearcher()
        self._populate_searcher(my_searcher, searchargs, sort_reverse)

        if not xml and filters:
            xml = filters

        # For async clients, use async_search
        if self.is_async_client:
            return my_searcher.async_search(
                self,
                server_expand,
                split_expanded,
                props,
                xml,
                post_filter,
                _hacks,
                compatibility_workarounds,
            )

        return my_searcher.search(
            self,
            server_expand,
            split_expanded,
            props,
            xml,
            post_filter,
            _hacks,
            compatibility_workarounds,
        )

    def freebusy_request(
        self,
        start: datetime | _date | None,
        end: datetime | _date | None,
        compatibility_workarounds: bool = True,
    ) -> "FreeBusy | Coroutine[Any, Any, FreeBusy]":
        """
        Search the calendar, but return only the free/busy information.

        As for a time-range search, the server is asked for a day more on
        each side, and the answer is cut back to the range: sabre/dav
        (Nextcloud, Baikal, Davis) and DAViCal look for all-day events and
        floating times as if they were in UTC, also when the calendar has
        a time zone, and leave out those only in the range in that time
        zone.

        Each VFREEBUSY of the answer is cut on its own with
        :func:`icalendar_searcher.cut_freebusy`: the FREEBUSY lines have
        one period each, in UTC, cut to the range and sorted, DTSTART and
        DTEND are cut to the range or added, and a DURATION is dropped.
        Any other component of the answer, which RFC4791 section 7.10
        doesn't allow there, is kept as it is.

        If the server refuses the query for the wider range, or its answer
        can't be read, cut or written or would become many times longer, it
        is asked again for exactly the range, and that answer is returned as
        the server sent it.  This is the case for the one VFREEBUSY per busy
        time Radicale 3.2.3 to 3.8.1 sends, and for busy times that are
        floating or have a TZID that isn't in the time zone database.  An
        error that has nothing to do with the range is raised, such as one
        for a missing calendar or permission or a lost connection.  A range
        that doesn't end after it starts, which RFC4791 section 9.9 doesn't
        allow, is only asked for as it is.

        Args:
          start : start of the range, a datetime, taken to the second and
            as local time if it has no time zone, or a date, taken as its
            start in UTC.  None leaves it open, which RFC4791 section 9.9
            allows for start or end but not both; sabre/dav (Nextcloud,
            Baikal) refuses an open start or end.  The answer isn't cut on
            an open side.
          end : end of the range, as for start.
          compatibility_workarounds : when False, the server is asked for
            exactly the range, and the answer is returned as it sent it.

        Returns:
          FreeBusy object (or a coroutine for async clients)
        """
        utc_start, utc_end = (None if ts is None else to_utc_datetime(ts) for ts in (start, end))
        widened = None
        if compatibility_workarounds and (
            utc_start is None or utc_end is None or utc_start < utc_end
        ):
            widened = widen(utc_start, utc_end, TIME_RANGE_MARGIN)
        if self.is_async_client:
            return self._async_freebusy_request(utc_start, utc_end, widened)
        if widened is not None:
            try:
                response = self._query(_freebusy_query(*widened), 1, "report")
            except (error.DAVError, XMLSyntaxError) as err:
                if not _may_depend_on_range(err):
                    raise
                log.debug("The wider free-busy query to %s failed: %s", self.url, err)
            else:
                freebusy = self._cut_freebusy(response, utc_start, utc_end)
                if freebusy is not None:
                    return freebusy
        response = self._query(_freebusy_query(utc_start, utc_end), 1, "report")
        return FreeBusy(self, response.raw)

    async def _async_freebusy_request(
        self,
        start: datetime | None,
        end: datetime | None,
        widened: tuple[datetime | None, datetime | None] | None,
    ) -> "FreeBusy":
        if widened is not None:
            try:
                response = await self._query(_freebusy_query(*widened), 1, "report")
            except (error.DAVError, XMLSyntaxError) as err:
                if not _may_depend_on_range(err):
                    raise
                log.debug("The wider free-busy query to %s failed: %s", self.url, err)
            else:
                freebusy = self._cut_freebusy(response, start, end)
                if freebusy is not None:
                    return freebusy
        response = await self._query(_freebusy_query(start, end), 1, "report")
        return FreeBusy(self, response.raw)

    def _cut_freebusy(
        self, response: Any, start: datetime | None, end: datetime | None
    ) -> "FreeBusy | None":
        """The answer to a free-busy-query for a wider range, cut to the
        range, or None if icalendar can't read or write it, would write
        it many times longer, or it can't be cut."""
        try:
            freebusy = FreeBusy(self, response.raw)
            calendar = vcal.parse_ical(freebusy.data, context=freebusy.url)
            everything = calendar.walk()
        except _ICALENDAR_ERRORS as err:
            log.debug("The free-busy answer from %s can't be read: %s", self.url, err)
            return None
        if not isinstance(calendar, icalendar.Calendar):
            return None
        parts = calendar.subcomponents
        found = [part for part in parts if part.name == "VFREEBUSY"]
        ## one inside of another component isn't iCalendar and wouldn't be cut
        if not found or len(found) != sum(part.name == "VFREEBUSY" for part in everything):
            return None
        if _repeats_parameters(everything, 10 * len(freebusy.data)):
            log.debug("The free-busy answer from %s repeats long parameters", self.url)
            return None
        try:
            calendar.subcomponents = [
                cut_freebusy(part, start, end) if part.name == "VFREEBUSY" else part
                for part in parts
            ]
        except ValueError as err:
            log.debug("The free-busy answer from %s can't be cut: %s", self.url, err)
            return None
        try:
            calendar.to_ical()
        except _ICALENDAR_ERRORS as err:
            log.debug("The free-busy answer from %s can't be written: %s", self.url, err)
            return None
        freebusy.icalendar_instance = calendar
        return freebusy

    def get_todos(
        self,
        sort_keys: Sequence[str] = ("due", "priority"),
        include_completed: bool = False,
        sort_key: str | None = None,
    ) -> "list[Todo] | Coroutine[Any, Any, list[Todo]]":
        """
        Fetches a list of todo items (this is a wrapper around search).

        For sync clients, returns a list of Todo objects directly.
        For async clients, returns a coroutine that must be awaited.

        Args:
          sort_keys: use this field in the VTODO for sorting (iterable of lower case string, i.e. ('priority','due')).
          include_completed: boolean - by default, only pending tasks are listed
          sort_key: DEPRECATED, for backwards compatibility with version 0.4.

        Example (sync):
            todos = calendar.get_todos()

        Example (async):
            todos = await calendar.get_todos()
        """
        if sort_key:
            sort_keys = (sort_key,)

        # Use search() for both sync and async - this ensures any
        # delay decorators applied to search() are respected
        return self.search(todo=True, include_completed=include_completed, sort_keys=sort_keys)

    def todos(self, *largs, **kwargs) -> "list[Todo] | Coroutine[Any, Any, list[Todo]]":
        """
        Deprecated: Use :meth:`get_todos` instead.

        This method is an alias kept for backwards compatibility.
        """
        return self.get_todos(*largs, **kwargs)

    def _calendar_comp_class_by_data(self, data):
        """
        takes some data, either as icalendar text or icalender object (TODO:
        consider vobject) and returns the appropriate
        CalendarResourceObject child class.
        """
        if data is None:
            ## no data received - we'd need to load it before we can know what
            ## class it really is.  Assign the base class as for now.
            return CalendarObjectResource
        if hasattr(data, "split"):
            for line in data.split("\n"):
                line = line.strip()
                if line == "BEGIN:VEVENT":
                    return Event
                if line == "BEGIN:VTODO":
                    return Todo
                if line == "BEGIN:VJOURNAL":
                    return Journal
                if line == "BEGIN:VFREEBUSY":
                    return FreeBusy
        elif hasattr(data, "subcomponents"):
            if not len(data.subcomponents):
                return CalendarObjectResource

            ical2caldav = {
                icalendar.Event: Event,
                icalendar.Todo: Todo,
                icalendar.Journal: Journal,
                icalendar.FreeBusy: FreeBusy,
            }
            for sc in data.subcomponents:
                if sc.__class__ in ical2caldav:
                    return ical2caldav[sc.__class__]
        return CalendarObjectResource

    def event_by_url(self, href, data: Any | None = None) -> "Event":
        """
        Returns the event with the given URL.
        """
        return Event(url=href, data=data, parent=self).load()

    def get_object_by_uid(
        self,
        uid: str,
        comp_filter: cdav.CompFilter | None = None,
        comp_class: Optional["CalendarObjectResource"] = None,
    ) -> "CalendarObjectResource | Coroutine[Any, Any, CalendarObjectResource]":
        """
        Get one calendar object from the calendar by UID.

        Args:
         uid: the object uid
         comp_class: filter by component type (Event, Todo, Journal)
         comp_filter: for backward compatibility.  Don't use!

        Unless the ``search.text.uid`` feature says the server handles
        UID searches, a failing search (iCloud answers 412, issue #783)
        makes this fetch the object as ``<uid>.ics``, the name ``save()``
        gives it.  If the server is known not to handle UID searches
        (``search.text.uid`` unsupported, broken or ungraceful), the search is
        skipped.  Should the object not be found that way, and the
        search failed with 412 or is known to fail, the object is found
        among all objects of the type - a download of the whole calendar
        for every missing UID - unless the server is known to name every
        object ``<uid>.ics`` (``forces_uid_ics`` on ``save-load.stable-url``).

        Returns:
         CalendarObjectResource (Event, Todo, or Journal)
        """
        gen = self._uid_lookup(uid, comp_filter, comp_class)
        if self.is_async_client:
            return self._async_run_uid_lookup(gen)
        try:
            step = next(gen)
            while True:
                try:
                    result = self._uid_lookup_step(*step)
                except error.DAVError as e:
                    step = gen.throw(e)
                else:
                    step = gen.send(result)
        except StopIteration as done:
            return done.value

    async def _async_run_uid_lookup(self, gen: Generator) -> "CalendarObjectResource":
        """Async driver for _uid_lookup(), see get_object_by_uid()."""
        try:
            step = next(gen)
            while True:
                try:
                    result = await self._uid_lookup_step(*step)
                except error.DAVError as e:
                    step = gen.throw(e)
                else:
                    step = gen.send(result)
        except StopIteration as done:
            return done.value

    def _uid_lookup_step(self, action: str, arg: Any) -> Any:
        """Execute one step of _uid_lookup().  Returns a coroutine with
        an async client."""
        if action == "search":
            return self.search(**arg)
        return self.client.request(str(arg))

    def _uid_lookup(
        self,
        uid: str,
        comp_filter: cdav.CompFilter | None,
        comp_class: Optional["CalendarObjectResource"],
    ) -> Generator:
        """The logic of get_object_by_uid(), as a generator yielding
        ``("search", kwargs)`` and ``("request", url)`` for the driver to
        execute, and getting the results (or the DAVError) back."""
        ## Use self.search() rather than CalDAVSearcher directly, so that any
        ## monkey-patching of Calendar.search (e.g. the search-cache delay that
        ## tests/test_caldav.py wraps it with for servers with lazy search
        ## indexes) is respected.  This mirrors the pattern used in get_todos()
        ## and get_events().
        ##
        ## search(uid=...) does substring matching on the server side, so we
        ## apply an exact match filter afterwards to preserve the semantics of
        ## this method (see testObjectByUID).
        ##
        ## No return_defaults: an unconfigured server is not known to be fine.
        uid_search = self.client.features.is_supported(
            "search.text.uid", return_type=str, return_defaults=False
        )
        known_to_fail = uid_search in ("unsupported", "broken", "ungraceful")
        ## The deprecated comp_filter has no fallback.
        fallback = comp_filter is None and uid_search not in ("full", "quirk")
        scan = False
        absent = False
        search_error = None
        if not (fallback and known_to_fail):
            try:
                items_found = yield (
                    "search",
                    dict(
                        uid=uid,
                        comp_class=comp_class,
                        xml=comp_filter,
                        post_filter=True,
                        _hacks="insist",
                        include_completed=True,
                    ),
                )
                return self._uid_match(items_found, uid)
            except (error.NotFoundError, error.RateLimitError, error.AuthorizationError):
                ## the fallback won't help with these
                raise
            except error.DAVError as e:
                if not fallback:
                    raise
                scan = e.status == 412
                search_error = e
                log.debug(f"Search by UID failed ({e}), trying GET {uid}.ics")
        else:
            scan = True
        url = self._uid_fallback_url(uid)
        if url is not None:
            try:
                response = yield ("request", url)
                found = self._uid_fallback_object(url, response, uid, comp_class)
                if (
                    found is None
                    and response.status in (404, 410)
                    and self.client.features.is_supported(
                        "save-load.stable-url", return_type=dict
                    ).get("forces_uid_ics")
                ):
                    ## the server names every object <uid>.ics: nothing to scan for
                    scan = False
                    absent = True
            except error.RateLimitError:
                raise
            except error.DAVError:
                found = None
            if found is not None:
                return found
        items_found = []
        if search_error is not None and not (scan or absent):
            ## the search failed and nothing says the object is not there:
            ## a NotFoundError would be a false answer
            raise search_error
        if scan:
            try:
                items_found = yield (
                    "search",
                    dict(comp_class=comp_class, include_completed=True),
                )
            except error.DAVError as e:
                if search_error is None:
                    raise
                raise e from search_error
        return self._uid_match(items_found, uid)

    def _uid_fallback_url(self, uid: str) -> "URL | None":
        """Return the URL save() would use for this UID, or None if GET
        by URL is unsupported."""
        if not self.client.features.is_supported("save-load.get-by-url"):
            return None
        return self.url.join(_quote_uid(uid, self.client.features) + ".ics")

    def _uid_fallback_object(
        self,
        url: "URL",
        response: Any,
        uid: str,
        comp_class: Optional["CalendarObjectResource"],
    ) -> "CalendarObjectResource | None":
        """Return the object in a GET response if it has this UID and
        type, else None."""
        if not 200 <= response.status < 300:
            return None
        found_class = self._calendar_comp_class_by_data(response.raw)
        if found_class is CalendarObjectResource:  ## not calendar data
            return None
        if comp_class is not None and found_class is not comp_class:
            return None
        obj = found_class(self.client, url=url, data=response.raw, parent=self)
        try:
            if obj.id != uid:
                return None
        except ValueError:  ## unparsable data
            return None
        obj._keep_raw_data(getattr(response, "_raw_body", None))
        obj._update_tag_props(response)
        return obj

    def _uid_match(self, items_found: list, uid: str) -> "CalendarObjectResource":
        """Return the single object in items_found with exactly this UID."""
        items_found = [o for o in items_found if o.id == uid]
        if not items_found:
            raise error.NotFoundError("%s not found on server" % uid)
        error.assert_(len(items_found) == 1)
        return items_found[0]

    def get_todo_by_uid(
        self, uid: str
    ) -> "CalendarObjectResource | Coroutine[Any, Any, CalendarObjectResource]":
        """
        Get a task/todo from the calendar by UID.

        Returns the task with the given uid.
        See :meth:`get_object_by_uid` for more details.
        """
        return self.get_object_by_uid(uid, comp_class=Todo)

    def get_event_by_uid(
        self, uid: str
    ) -> "CalendarObjectResource | Coroutine[Any, Any, CalendarObjectResource]":
        """
        Get an event from the calendar by UID.

        Returns the event with the given uid.
        See :meth:`get_object_by_uid` for more details.
        """
        return self.get_object_by_uid(uid, comp_class=Event)

    def get_journal_by_uid(
        self, uid: str
    ) -> "CalendarObjectResource | Coroutine[Any, Any, CalendarObjectResource]":
        """
        Get a journal entry from the calendar by UID.

        Returns the journal with the given uid.
        See :meth:`get_object_by_uid` for more details.
        """
        return self.get_object_by_uid(uid, comp_class=Journal)

    ## Deprecated aliases - use get_*_by_uid instead

    def object_by_uid(
        self, *largs, **kwargs
    ) -> "CalendarObjectResource | Coroutine[Any, Any, CalendarObjectResource]":
        """
        Deprecated: Use :meth:`get_object_by_uid` instead.

        This method is an alias kept for backwards compatibility.
        """
        return self.get_object_by_uid(*largs, **kwargs)

    def event_by_uid(
        self, uid: str
    ) -> "CalendarObjectResource | Coroutine[Any, Any, CalendarObjectResource]":
        """
        Deprecated: Use :meth:`get_event_by_uid` instead.

        This method is an alias kept for backwards compatibility.
        """
        return self.get_event_by_uid(uid)

    def todo_by_uid(
        self, uid: str
    ) -> "CalendarObjectResource | Coroutine[Any, Any, CalendarObjectResource]":
        """
        Deprecated: Use :meth:`get_todo_by_uid` instead.

        This method is an alias kept for backwards compatibility.
        """
        return self.get_todo_by_uid(uid)

    def journal_by_uid(
        self, uid: str
    ) -> "CalendarObjectResource | Coroutine[Any, Any, CalendarObjectResource]":
        """
        Deprecated: Use :meth:`get_journal_by_uid` instead.

        This method is an alias kept for backwards compatibility.
        """
        return self.get_journal_by_uid(uid)

    # alias for backward compatibility
    event = event_by_uid

    def get_events(self) -> "list[Event] | Coroutine[Any, Any, list[Event]]":
        """
        List all events from the calendar.

        For sync clients, returns a list of Event objects directly.
        For async clients, returns a coroutine that must be awaited.

        Returns:
         * [Event(), ...]

        Example (sync):
            events = calendar.get_events()

        Example (async):
            events = await calendar.get_events()
        """
        # Use search() for both sync and async - this ensures any
        # delay decorators applied to search() are respected
        return self.search(comp_class=Event)

    def events(self) -> "list[Event] | Coroutine[Any, Any, list[Event]]":
        """
        Deprecated: Use :meth:`get_events` instead.

        This method is an alias kept for backwards compatibility.
        """
        return self.get_events()

    def _generate_fake_sync_token(self, objects: list["CalendarObjectResource"]) -> str:
        """
        Generate a fake sync token for servers without sync support.
        Uses a hash of all ETags to detect changes.

        Args:
            objects: List of calendar objects to generate token from

        Returns:
            A fake sync token string
        """
        import hashlib

        etags = []
        for obj in objects:
            if hasattr(obj, "props") and dav.GetEtag.tag in obj.props:
                etags.append(str(obj.props[dav.GetEtag.tag]))
            elif hasattr(obj, "url"):
                ## If no etag, use URL as fallback identifier
                etags.append(str(obj.url.canonical()))
        etags.sort()  ## Consistent ordering
        combined = "|".join(etags)
        hash_value = hashlib.md5(combined.encode(), usedforsecurity=False).hexdigest()
        return f"fake-{hash_value}"

    ## The helpers below carry the pure (no-I/O) logic shared between the
    ## get_objects_by_sync_token sync/async twins, so only the awaited
    ## server round-trips differ between them.

    #: How many truncated sync-collection pages (RFC 6578 section 3.6)
    #: get_objects_by_sync_token follows before giving up and returning a
    #: collection flagged ``truncated``.
    sync_max_pages: int = 100

    def _sync_page_truncated(self, response: Any) -> bool:
        """Did the server truncate this sync-collection reply?

        RFC 6578 section 3.6 marks a truncated reply with a 507 response
        for the request URL.  A 507 for some other href is not that marker,
        and is reported as the failure it is.
        """
        href = getattr(response, "sync_truncated_href", None)
        if href is None:
            return False
        ## Compare unquoted: the marker href went through quote() (@ -> %40)
        ## while the calendar URL may keep a literal @ (Nextcloud).
        marker = unquote(self.url.join(self._href_to_url(href)).path).rstrip("/")
        if marker != unquote(self.url.path).rstrip("/"):
            raise error.ResponseError(
                f"sync-collection: 507 Insufficient Storage for {href}", status=507
            )
        return True

    def _absorb_sync_page(
        self, response: Any, objects: list, collected: dict, previous_token: Any, deleted: set
    ) -> tuple[Any, bool, bool]:
        """Add one sync-collection page to ``collected`` (url -> object), and
        the URLs of removed members to ``deleted``.

        A member may turn up on more than one page; the later page wins.
        Within one page, an ETag in any of its entries makes it changed.
        A removed member has a 404 status and no propstat (RFC 6578 section
        3.2), so no ETag; one also listed as changed (Cyrus) has one.
        Returns ``(sync_token, truncated, fetch_another_page)``.
        """
        removed = {
            self.url.join(self._href_to_url(href)).canonical()
            for (href, status) in response.statuses.items()
            if _status_to_code(status) == 404
        }
        for obj in objects:
            url = obj.url.canonical()
            collected[url] = obj
            if url in removed and dav.GetEtag.tag not in obj.props:
                deleted.add(url)
            else:
                deleted.discard(url)
        token = response.sync_token
        truncated = self._sync_page_truncated(response)
        again = truncated and bool(token) and token != previous_token
        if truncated and not again:
            log.warning(
                "Server truncated the sync-collection reply without a new sync-token; "
                "returning an incomplete result"
            )
        return (token, truncated, again)

    def _initial_sync_cannot_be_paged(self, sync_token: Any, truncated: bool) -> bool:
        """Does this truncated initial sync have a checkpoint that skips members?

        Stalwart's checkpoint token of a truncated initial sync is its newest
        token, so the remaining members are never reported (feature
        ``sync-token.limit.initial-sync``).  It truncates on its own at its
        maxResults setting, and caps a PROPFIND the same way, so the client
        cannot list them either: the page is returned flagged truncated.
        """
        if sync_token or not truncated:
            return False
        support = self.client.features.is_supported(
            "sync-token.limit.initial-sync", return_type=dict
        )
        if support.get("support") != "broken":
            return False
        log.warning(
            "The server truncated the initial sync, and its checkpoint token skips the "
            "remaining objects; returning an incomplete result"
        )
        return True

    def _should_use_sync_token(self, sync_token: Any, disable_fallback: bool) -> bool:
        """Decide whether to attempt a real sync-collection REPORT.

        Raises ReportError when the server can't do sync-tokens and the caller
        forbade the full-retrieval fallback.
        """
        sync_support = self.client.features.is_supported("sync-token", return_type=dict)
        if sync_support.get("support") == "unsupported":
            if disable_fallback:
                raise error.ReportError("Sync tokens are not supported by the server")
            return False
        ## A fake token means we emulated sync support last time; don't try a real one.
        if sync_token and isinstance(sync_token, str) and sync_token.startswith("fake-"):
            return False
        return True

    def _is_genuine_authorization_error(self, e: Exception) -> bool:
        """True for an AuthorizationError that is not an expired sync token.

        RFC 6578 section 3.2 answers an invalid sync token with 403 and a
        DAV:valid-sync-token precondition; that one should trigger a full
        resync, and so does DAV:supported-report (RFC 3253, Zimbra: the
        report is not supported).  A 401/403 naming some other precondition is a real
        permission problem and must not be hidden by the fallback (issue
        #738).  A 401/403 naming no precondition at all is only taken as a
        permission problem when the server is configured with full
        sync-token support; otherwise (unconfigured, or fragile like
        Zimbra) it is taken as "can't sync" and the fallback is used.
        """
        if not isinstance(e, error.AuthorizationError):
            return False
        ## An expired token, or (Zimbra) a server refusing the
        ## sync-collection REPORT altogether: neither is a permission problem
        if dav.ValidSyncToken.tag in e.preconditions or dav.SupportedReport.tag in e.preconditions:
            return False
        if e.preconditions:
            return True
        support = self.client.features.is_supported(
            "sync-token", return_type=dict, return_defaults=False
        )
        return bool(support) and support.get("support") == "full"

    def _apply_fallback_etags(self, response: Any, all_objects: list) -> None:
        """Map ETags from a depth-1 PROPFIND response onto the given objects.

        ETags are crucial for detecting content changes in the fallback
        mechanism (which can otherwise only see additions/deletions).
        """
        etag_props = response.expand_simple_props([dav.GetEtag()])
        url_to_obj = {str(obj.url.canonical()): obj for obj in all_objects}
        log.debug(f"Fallback: Fetching ETags for {len(url_to_obj)} objects")
        for url_str, props in etag_props.items():
            canonical_url_str = str(self.url.join(url_str).canonical())
            if canonical_url_str in url_to_obj:
                if not hasattr(url_to_obj[canonical_url_str], "props"):
                    url_to_obj[canonical_url_str].props = {}
                url_to_obj[canonical_url_str].props.update(props)
                log.debug(f"Fallback: Added ETag to {canonical_url_str}")

    def _build_fallback_sync_result(
        self, all_objects: list, sync_token: Any
    ) -> "SynchronizableCalendarObjectCollection":
        """Build the fallback collection from a full object list, emulating
        sync-token semantics: if the caller passed back our previous fake
        token and nothing changed, return an empty collection.
        """
        fake_sync_token = self._generate_fake_sync_token(all_objects)
        if (
            sync_token
            and isinstance(sync_token, str)
            and sync_token.startswith("fake-")
            and sync_token == fake_sync_token
        ):
            return SynchronizableCalendarObjectCollection(
                calendar=self, objects=[], sync_token=fake_sync_token
            )
        return SynchronizableCalendarObjectCollection(
            calendar=self, objects=all_objects, sync_token=fake_sync_token
        )

    def get_objects_by_sync_token(
        self,
        sync_token: Any | None = None,
        load_objects: bool = False,
        disable_fallback: bool = False,
    ) -> "SynchronizableCalendarObjectCollection | Coroutine[Any, Any, SynchronizableCalendarObjectCollection]":
        """get_objects_by_sync_token aka get_objects

        For async clients, returns a coroutine that must be awaited.

        Do a sync-collection report, ref RFC 6578 and
        https://github.com/python-caldav/caldav/issues/87

        This method will return all objects in the calendar if no
        sync_token is passed (the method should then be referred to as
        "objects"), or if the sync_token is unknown to the server.  If
        a sync-token known by the server is passed, it will return
        objects that are added, deleted or modified since last time
        the sync-token was set.

        If load_objects is set to True, the objects will be loaded -
        otherwise empty CalendarObjectResource objects will be returned.

        This method will return a SynchronizableCalendarObjectCollection object, which is
        an iterable.

        This method transparently falls back to retrieving all objects if the server
        doesn't support sync tokens. The fallback behavior is identical from the user's
        perspective, but less efficient as it transfers the entire calendar on each sync.
        An expired sync token (DAV:valid-sync-token, RFC 6578 section 3.2 - a 403, or a 412
        on Xandikos) also triggers the fallback, while any other AuthorizationError is
        raised.  With disable_fallback, the raised error's ``preconditions`` tells an
        expired token apart from other failures.

        If disable_fallback is set to True, the method will raise an exception instead
        of falling back to retrieving all objects. This is useful for testing whether
        the server truly supports sync tokens.
        """
        if self.is_async_client:
            return self._async_get_objects_by_sync_token(sync_token, load_objects, disable_fallback)

        if self._should_use_sync_token(sync_token, disable_fallback):
            try:
                ## A truncated reply (RFC 6578 section 3.6) is followed up
                ## with the new token until the server says it is complete
                collected: dict = {}
                deleted: set = set()
                token = sync_token
                for _page in range(max(1, self.sync_max_pages)):
                    root = self.client._build_sync_collection_body(
                        sync_token=token, props=["getetag"]
                    )
                    (response, objects) = self._request_report_build_resultlist(
                        root, props=[dav.GetEtag()], no_calendardata=True, depth=0
                    )
                    (token, truncated, again) = self._absorb_sync_page(
                        response, objects, collected, token, deleted
                    )
                    if self._initial_sync_cannot_be_paged(sync_token, truncated):
                        token = sync_token
                        break
                    if not again:
                        break
                else:
                    log.warning(f"sync-collection still truncated after {_page + 1} pages")
                objects = list(collected.values())

                ## this is not quite right - the etag we've fetched can already be outdated
                if load_objects:
                    for obj in objects:
                        if obj.url.canonical() in deleted:
                            continue
                        try:
                            obj.load()
                        except error.NotFoundError:
                            ## The object was deleted
                            pass
                return SynchronizableCalendarObjectCollection(
                    calendar=self,
                    objects=objects,
                    sync_token=token,
                    truncated=truncated,
                    deleted_urls=deleted,
                )
            except (error.ReportError, error.DAVError) as e:
                ## Server doesn't support sync tokens or the sync-collection REPORT failed
                if self._is_genuine_authorization_error(e):
                    raise
                if disable_fallback:
                    raise
                log.info(f"Sync-collection REPORT failed ({e}), falling back to full retrieval")
                ## Fall through to fallback implementation

        ## FALLBACK: Server doesn't support sync tokens
        ## Retrieve all objects and emulate sync token behavior
        log.debug("Using fallback sync mechanism (retrieving all objects)")

        ## Use search() to get all objects. search() will include CalendarData by default.
        ## We can't avoid this in the fallback mechanism without significant refactoring.
        all_objects = list(self.search())

        ## Load objects if requested (objects may already have data from search)
        if load_objects:
            for obj in all_objects:
                ## Only load if not already loaded
                if not hasattr(obj, "_data") or obj._data is None:
                    try:
                        obj.load()
                    except error.NotFoundError:
                        pass

        ## Fetch ETags for all objects if not already present
        if all_objects and (
            not hasattr(all_objects[0], "props") or dav.GetEtag.tag not in all_objects[0].props
        ):
            try:
                ## Do a depth-1 PROPFIND on the calendar to get all ETags
                response = self._query_properties([dav.GetEtag()], depth=1)
                self._apply_fallback_etags(response, all_objects)
            except Exception as e:
                log.debug(f"Failed to fetch ETags for fallback sync: {e}")

        return self._build_fallback_sync_result(all_objects, sync_token)

    def objects_by_sync_token(
        self, *largs, **kwargs
    ) -> "SynchronizableCalendarObjectCollection | Coroutine[Any, Any, SynchronizableCalendarObjectCollection]":
        """
        Deprecated: Use :meth:`get_objects_by_sync_token` instead.

        This method is an alias kept for backwards compatibility.
        """
        return self.get_objects_by_sync_token(*largs, **kwargs)

    objects = objects_by_sync_token
    get_objects = get_objects_by_sync_token

    async def _async_get_objects_by_sync_token(
        self,
        sync_token: Any | None = None,
        load_objects: bool = False,
        disable_fallback: bool = False,
    ) -> "SynchronizableCalendarObjectCollection":
        """Async implementation of get_objects_by_sync_token."""
        if self._should_use_sync_token(sync_token, disable_fallback):
            try:
                collected: dict = {}
                deleted: set = set()
                token = sync_token
                for _page in range(max(1, self.sync_max_pages)):
                    root = self.client._build_sync_collection_body(
                        sync_token=token, props=["getetag"]
                    )
                    (response, objects) = await self._request_report_build_resultlist(
                        root, props=[dav.GetEtag()], no_calendardata=True, depth=0
                    )
                    (token, truncated, again) = self._absorb_sync_page(
                        response, objects, collected, token, deleted
                    )
                    if self._initial_sync_cannot_be_paged(sync_token, truncated):
                        token = sync_token
                        break
                    if not again:
                        break
                else:
                    log.warning(f"sync-collection still truncated after {_page + 1} pages")
                objects = list(collected.values())
                if load_objects:
                    for obj in objects:
                        if obj.url.canonical() in deleted:
                            continue
                        try:
                            await obj.load()
                        except error.NotFoundError:
                            pass
                return SynchronizableCalendarObjectCollection(
                    calendar=self,
                    objects=objects,
                    sync_token=token,
                    truncated=truncated,
                    deleted_urls=deleted,
                )
            except (error.ReportError, error.DAVError) as e:
                if self._is_genuine_authorization_error(e):
                    raise
                if disable_fallback:
                    raise
                log.info(f"Sync-collection REPORT failed ({e}), falling back to full retrieval")

        log.debug("Using fallback sync mechanism (retrieving all objects)")

        all_objects = list(await self.search())

        if load_objects:
            for obj in all_objects:
                if not hasattr(obj, "_data") or obj._data is None:
                    try:
                        await obj.load()
                    except error.NotFoundError:
                        pass

        if all_objects and (
            not hasattr(all_objects[0], "props") or dav.GetEtag.tag not in all_objects[0].props
        ):
            try:
                response = await self._query_properties([dav.GetEtag()], depth=1)
                self._apply_fallback_etags(response, all_objects)
            except Exception as e:
                log.debug(f"Failed to fetch ETags for fallback sync: {e}")

        return self._build_fallback_sync_result(all_objects, sync_token)

    def get_journals(self) -> "list[Journal] | Coroutine[Any, Any, list[Journal]]":
        """
        List all journals from the calendar.

        Returns:
         * [Journal(), ...]
        """
        return self.search(comp_class=Journal)

    def journals(self) -> "list[Journal] | Coroutine[Any, Any, list[Journal]]":
        """
        Deprecated: Use :meth:`get_journals` instead.

        This method is an alias kept for backwards compatibility.
        """
        return self.get_journals()


class ScheduleMailbox(Calendar):
    """
    RFC6638 defines an inbox and an outbox for handling event scheduling.

    TODO: As ScheduleMailboxes works a bit like calendars, I've chosen
    to inheritate the Calendar class, but this is a bit incorrect, a
    ScheduleMailbox is a collection, but not really a calendar.  We
    should create a common base class for ScheduleMailbox and Calendar
    eventually.
    """

    def __init__(
        self,
        client: Optional["DAVClient"] = None,
        principal: Principal | None = None,
        url: str | ParseResult | SplitResult | URL | None = None,
    ) -> None:
        """
        Will locate the mbox if no url is given
        """
        super().__init__(client=client, url=url)
        self._items = None
        if not client and principal:
            self.client = principal.client
        if not principal and client:
            if self.client is None:
                raise ValueError("Unexpected value None for self.client")

            principal = self.client.principal
        if url is not None:
            if client is None:
                raise ValueError("Unexpected value None for client")

            self.url = client.url.join(URL.objectify(url))
        else:
            if principal is None:
                raise ValueError("Unexpected value None for principal")

            if self.client is None:
                raise ValueError("Unexpected value None for self.client")

            self.url = principal.url
            try:
                # we ignore the type here as this is defined in sub-classes only; require more changes to
                # properly fix in a future revision
                self.url = self.client.url.join(URL(self.get_property(self.findprop())))  # type: ignore
            except Exception:
                logging.error("something bad happened", exc_info=True)
                error.assert_(self.client.check_scheduling_support())
                self.url = None
                # we ignore the type here as this is defined in sub-classes only; require more changes to
                # properly fix in a future revision
                raise error.NotFoundError(
                    "principal has no %s.  %s" % (str(self.findprop()), error.ERR_FRAGMENT)  # type: ignore
                ) from None

    def get_items(self) -> "list | Coroutine[Any, Any, list]":
        """Return all items currently in this scheduling mailbox (inbox or outbox).

        For async clients, returns a coroutine that must be awaited.

        Unlike regular calendars, schedule mailboxes contain raw iTIP messages
        (METHOD:REQUEST, METHOD:REPLY, METHOD:CANCEL, …) rather than permanent
        calendar objects.  Items should be processed and then deleted; they are
        not meant to be kept indefinitely.

        Servers often do not support the sync-collection REPORT (RFC 6578) on
        schedule-inbox/outbox — the inbox is not a full calendar collection and
        may not be indexed the same way.  We therefore attempt the sync-token
        path first (efficient for repeat polling) but fall back transparently to
        a plain PROPFIND depth-1 followed by individual GETs.  Both paths return
        loaded CalendarObjectResource objects.

        Claude says that this method does NOT belong on the Calendar
        super-class.  Calendar exposes type-specific accessors
        (get_events, get_todos, …) and uses search() internally.  The
        mailbox is a different beast — it holds transient, mixed-type
        scheduling messages and must use children() as its fallback
        because search() / REPORT queries against a mailbox URL are
        unreliable across servers.
        """
        if self.is_async_client:
            return self._async_get_items()

        def _load_from_children():
            items = [CalendarObjectResource(url=x[0], client=self.client) for x in self.children()]
            for x in items:
                x.load()
            return items

        if not self._items:
            try:
                self._items = self.objects(load_objects=True)
            except Exception:
                logging.debug(
                    "sync-collection REPORT not supported on scheduling mailbox %s; "
                    "falling back to PROPFIND depth-1",
                    self.url,
                )
                self._items = _load_from_children()
        else:
            try:
                self._items.sync()
            except Exception:
                self._items = _load_from_children()
        return self._items

    async def _async_get_items(self):
        """Async implementation of get_items."""

        async def _load_from_children():
            items = [
                CalendarObjectResource(url=x[0], client=self.client) for x in await self.children()
            ]
            for x in items:
                await x.load()
            return items

        if not self._items:
            try:
                self._items = await self.objects(load_objects=True)
            except Exception:
                logging.debug(
                    "sync-collection REPORT not supported on scheduling mailbox %s; "
                    "falling back to PROPFIND depth-1",
                    self.url,
                )
                self._items = await _load_from_children()
        else:
            try:
                await self._items._async_sync()
            except Exception:
                self._items = await _load_from_children()
        return self._items


#    def get_invites():
#        for item in self.get_items():
#            if item.vobject_instance.vevent.


class ScheduleInbox(ScheduleMailbox):
    findprop = cdav.ScheduleInboxURL


class ScheduleOutbox(ScheduleMailbox):
    findprop = cdav.ScheduleOutboxURL


class SynchronizableCalendarObjectCollection:
    """
    This class may hold a cached snapshot of a calendar, and changes
    in the calendar can easily be copied over through the sync method.

    To create a SynchronizableCalendarObjectCollection object, use
    calendar.objects(load_objects=True)

    ``truncated`` is set when the server kept truncating the sync-collection
    reply (RFC 6578 section 3.6) beyond ``Calendar.sync_max_pages`` pages,
    or without moving the token on: the collection is then incomplete, and
    ``sync()`` will continue from ``sync_token``.

    ``deleted_urls`` holds the canonical URLs of the members the server
    reported as removed, as RFC 6578 section 3.2 specifies: a 404 status
    and no properties.  Their objects are among the ``objects`` too, without
    data or ETag.  It is empty after the full-retrieval fallback, which
    reports no removals, and after ``sync()``, which returns the removed
    objects and drops them from ``objects``.
    """

    def __init__(
        self,
        calendar,
        objects,
        sync_token,
        truncated: bool = False,
        deleted_urls: Iterable[URL] | None = None,
    ) -> None:
        self.calendar = calendar
        self.sync_token = sync_token
        self.objects = objects
        self.truncated = truncated
        self.deleted_urls = set(deleted_urls) if deleted_urls else set()
        self._objects_by_url = None

    def __iter__(self) -> Iterator[Any]:
        return self.objects.__iter__()

    def __len__(self) -> int:
        return len(self.objects)

    def objects_by_url(self):
        """
        returns a dict of the contents of the SynchronizableCalendarObjectCollection, URLs -> objects.
        """
        if self._objects_by_url is None:
            self._objects_by_url = {}
            for obj in self:
                self._objects_by_url[obj.url.canonical()] = obj
        return self._objects_by_url

    def _post_sync_fallback(
        self, current_by_url: dict, old_by_url: dict
    ) -> tuple[list[Any], list[Any]]:
        """Pure post-processing for the fallback sync path (no I/O).

        Compares current server state against cached state to determine what
        changed, then updates internal state.
        """
        updated_objs: list[Any] = []
        deleted_objs: list[Any] = []

        for url, obj in current_by_url.items():
            if url in old_by_url:
                old_data = old_by_url[url].data if hasattr(old_by_url[url], "data") else None
                new_data = obj.data if hasattr(obj, "data") else None
                if old_data != new_data and new_data is not None:
                    updated_objs.append(obj)
            else:
                updated_objs.append(obj)

        for url in old_by_url:
            if url not in current_by_url:
                deleted_objs.append(old_by_url[url])

        self.objects = list(current_by_url.values())
        self._objects_by_url = None
        self.sync_token = self.calendar._generate_fake_sync_token(self.objects)
        self.truncated = False
        self.deleted_urls = set()
        return (updated_objs, deleted_objs)

    def sync(
        self,
    ) -> "tuple[Any, Any] | Coroutine[Any, Any, tuple[Any, Any]]":
        """Contact the server, fetch changes, and update the local collection.

        Falls back to comparing the full calendar state when the server does
        not support sync tokens.

        Returns a coroutine for async clients; call with ``await`` in that case.
        """
        if self.calendar.is_async_client:
            return self._async_sync()

        updated_objs: list[Any] = []
        deleted_objs: list[Any] = []

        ## Check if we're using fake sync tokens (fallback mode)
        is_fake_token = isinstance(self.sync_token, str) and self.sync_token.startswith("fake-")

        if not is_fake_token:
            ## Try to use real sync tokens.
            ## NOTE: the loop below mixes I/O (obj.load()) with data manipulation;
            ## any changes here must be mirrored in _async_sync().
            try:
                updates = self.calendar.get_objects_by_sync_token(
                    self.sync_token, load_objects=False
                )

                if isinstance(updates.sync_token, str) and updates.sync_token.startswith("fake-"):
                    is_fake_token = True
                else:
                    obu = self.objects_by_url()
                    for obj in updates:
                        obj.url = obj.url.canonical()
                        if (
                            obj.url in obu
                            and dav.GetEtag.tag in obu[obj.url].props
                            and dav.GetEtag.tag in obj.props
                        ):
                            if obu[obj.url].props[dav.GetEtag.tag] == obj.props[dav.GetEtag.tag]:
                                continue
                        ## A removal of something we never held (e.g.
                        ## Nextcloud purging a trashed object) is no news
                        known = obu.pop(obj.url, None) is not None
                        if obj.url in updates.deleted_urls:
                            if known:
                                deleted_objs.append(obj)
                            continue
                        try:
                            obj.load()
                        except error.NotFoundError:
                            if known:
                                deleted_objs.append(obj)
                            continue
                        obu[obj.url] = obj
                        updated_objs.append(obj)

                    self.objects = list(obu.values())
                    self._objects_by_url = None
                    self.sync_token = updates.sync_token
                    self.truncated = updates.truncated
                    ## the removed members are handed back and dropped
                    self.deleted_urls = set()
                    return (updated_objs, deleted_objs)
            except (error.ReportError, error.DAVError) as e:
                if self.calendar._is_genuine_authorization_error(e):
                    raise
                is_fake_token = True

        ## FALLBACK: fetch all objects and compare
        log.debug("Using fallback sync mechanism (comparing all objects)")
        current_objects = list(self.calendar.search())
        for obj in current_objects:
            try:
                obj.load()
            except error.NotFoundError:
                pass
        current_by_url = {obj.url.canonical(): obj for obj in current_objects}
        return self._post_sync_fallback(current_by_url, self.objects_by_url())

    async def _async_sync(self) -> tuple[Any, Any]:
        """Async implementation of sync().

        NOTE: the real-token loop mixes I/O (await obj.load()) with data
        manipulation; any changes here must be mirrored in sync().
        """
        updated_objs: list[Any] = []
        deleted_objs: list[Any] = []

        is_fake_token = isinstance(self.sync_token, str) and self.sync_token.startswith("fake-")

        if not is_fake_token:
            try:
                updates = await self.calendar.get_objects_by_sync_token(
                    self.sync_token, load_objects=False
                )

                if isinstance(updates.sync_token, str) and updates.sync_token.startswith("fake-"):
                    is_fake_token = True
                else:
                    obu = self.objects_by_url()
                    for obj in updates:
                        obj.url = obj.url.canonical()
                        if (
                            obj.url in obu
                            and dav.GetEtag.tag in obu[obj.url].props
                            and dav.GetEtag.tag in obj.props
                        ):
                            if obu[obj.url].props[dav.GetEtag.tag] == obj.props[dav.GetEtag.tag]:
                                continue
                        ## A removal of something we never held (e.g.
                        ## Nextcloud purging a trashed object) is no news
                        known = obu.pop(obj.url, None) is not None
                        if obj.url in updates.deleted_urls:
                            if known:
                                deleted_objs.append(obj)
                            continue
                        try:
                            await obj.load()
                        except error.NotFoundError:
                            if known:
                                deleted_objs.append(obj)
                            continue
                        obu[obj.url] = obj
                        updated_objs.append(obj)

                    self.objects = list(obu.values())
                    self._objects_by_url = None
                    self.sync_token = updates.sync_token
                    self.truncated = updates.truncated
                    ## the removed members are handed back and dropped
                    self.deleted_urls = set()
                    return (updated_objs, deleted_objs)
            except (error.ReportError, error.DAVError) as e:
                if self.calendar._is_genuine_authorization_error(e):
                    raise
                is_fake_token = True

        ## FALLBACK: fetch all objects and compare
        log.debug("Using fallback sync mechanism (comparing all objects)")
        current_objects = list(await self.calendar.search())
        for obj in current_objects:
            try:
                await obj.load()
            except error.NotFoundError:
                pass
        current_by_url = {obj.url.canonical(): obj for obj in current_objects}
        return self._post_sync_fallback(current_by_url, self.objects_by_url())
