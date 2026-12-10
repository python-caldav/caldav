import inspect
import logging
import re
from collections.abc import Iterable
from copy import deepcopy
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from enum import Enum, auto
from typing import TYPE_CHECKING, Any, Optional

from icalendar import Timezone
from icalendar.prop import TypesFactory
from icalendar_searcher import Searcher
from icalendar_searcher.collation import Collation

from .calendarobjectresource import CalendarObjectResource, Event, Journal, Todo
from .collection import Calendar
from .elements import cdav, dav
from .lib import error
from .lib.python_utilities import to_normal_str
from .lib.time_range import TIME_RANGE_MARGIN, widen

if TYPE_CHECKING:
    from collections.abc import Generator

    from .calendarobjectresource import (
        CalendarObjectResource as AsyncCalendarObjectResource,
    )
    from .collection import Calendar as AsyncCalendar

_icalendar_types = TypesFactory()


def _collation_to_caldav(collation: Collation, case_sensitive: bool = True) -> str:
    """Map a Collation enum value to a CalDAV collation identifier string."""
    if collation == Collation.SIMPLE:
        return "i;octet" if case_sensitive else "i;ascii-casemap"
    elif collation == Collation.UNICODE:
        return "i;octet" if case_sensitive else "i;unicode-casemap"
    elif collation == Collation.LOCALE:
        return "i;ascii-casemap"
    return "i;octet"


# backward-compat alias used inside this module
collation_to_caldav = _collation_to_caldav


def _filter_search_results(
    objects: list["CalendarObjectResource"],
    searcher: "Searcher",
    post_filter: bool | None = None,
    split_expanded: bool = True,
    server_expand: bool = False,
) -> list["CalendarObjectResource"]:
    """Apply client-side filtering and handle recurrence expansion/splitting."""
    if not (post_filter or searcher.expand or (split_expanded and server_expand)):
        return objects

    result = []
    for o in objects:
        if searcher.expand or post_filter:
            try:
                filtered = searcher.check_component(o, expand_only=not post_filter)
            except ValueError:
                filtered = [
                    x for x in o.icalendar_instance.subcomponents if not isinstance(x, Timezone)
                ]
            if not filtered:
                continue
        else:
            filtered = [
                x for x in o.icalendar_instance.subcomponents if not isinstance(x, Timezone)
            ]

        i = o.icalendar_instance
        tz_ = [x for x in i.subcomponents if isinstance(x, Timezone)]
        i.subcomponents = tz_

        for comp in filtered:
            if isinstance(comp, Timezone):
                continue
            if split_expanded:
                new_obj = o.copy(keep_uid=True)
                new_i = new_obj.icalendar_instance
                new_i.subcomponents = []
                for tz in tz_:
                    new_i.add_component(tz)
                result.append(new_obj)
            else:
                new_i = i
            new_i.add_component(comp)

        if not split_expanded:
            result.append(o)

    return result


# backward-compat alias
filter_search_results = _filter_search_results


def _flag_component_type(searcher: "Searcher", flag: str) -> None:
    """Set the todo/event/journal flag the client-side filter goes by.

    A type given by comp_class or a comp-filter rather than by todo=True means
    all tasks, completed ones included - also when the result is post-filtered
    (search.comp-type unsupported/broken).
    """
    if (
        flag == "todo"
        and not getattr(searcher, "todo", False)
        and searcher.include_completed is None
    ):
        searcher.include_completed = True
    setattr(searcher, flag, True)


## Operators the server is never trusted with: negations and "defined".
## Whether servers honour negate-condition, or a bare prop-filter, has not
## been probed yet (caldav-server-tester), so search() decides these
## client-side.  https://github.com/python-caldav/caldav/issues/568
## "in" (equal to one of several values) has no CalDAV form at all.
_NEGATED_OR_PRESENCE_OPERATORS = ("!=", "!contains", "def", "in")


def _collation_str(searcher: "Searcher", property: str) -> str:
    """The CalDAV collation name for a property filter."""
    if hasattr(searcher, "_property_collation") and property in searcher._property_collation:
        case_sensitive = searcher._property_case_sensitive.get(property, True)
        return _collation_to_caldav(searcher._property_collation[property], case_sensitive)
    return "i;octet"


def _build_search_xml_query(
    searcher: "Searcher",
    server_expand: bool = False,
    props: list[Any] | None = None,
    filters: Any = None,
    _hacks: str | None = None,
    time_range_margin: timedelta | None = None,
) -> tuple[Any, type | None]:
    """Build a CalDAV calendar-query XML request body.

    ``time_range_margin`` widens the time ranges (also for expansion and
    alarms) sent to the server; see ``TIME_RANGE_MARGIN``.
    """
    alarm_margin = time_range_margin
    if getattr(searcher, "_injected_range", False):
        time_range_margin = None
    data = cdav.CalendarData()
    tag_props = [dav.GetEtag, cdav.ScheduleTag]
    if server_expand:
        if not searcher.start or not searcher.end:
            raise error.ReportError("can't expand without a date range")
        data += cdav.Expand(*widen(searcher.start, searcher.end, time_range_margin))
        ## DAViCal ignores <C:expand> once schedule-tag is asked for.  An
        ## expanded occurrence is not saved as it is anyway.
        tag_props.remove(cdav.ScheduleTag)

    props_ = [data] if props is None else [data] + list(props)
    ## The ETag and the Schedule-Tag let save() after a search send
    ## If-Match or If-Schedule-Tag-Match
    for tag_prop in tag_props:
        if not any(p.tag == tag_prop.tag for p in props_):
            props_.append(tag_prop())
    prop = dav.Prop() + props_
    vcalendar = cdav.CompFilter("VCALENDAR")

    comp_filter = None
    comp_class = searcher.comp_class

    if filters:
        filters = deepcopy(filters)
        if hasattr(filters, "tag") and filters.tag == cdav.CompFilter.tag:
            comp_filter = filters
            filters = []
    else:
        filters = []

    vNotCompleted = cdav.TextMatch("COMPLETED", negate=True)
    vNotCancelled = cdav.TextMatch("CANCELLED", negate=True)
    vNeedsAction = cdav.TextMatch("NEEDS-ACTION")
    vStatusNotCompleted = cdav.PropFilter("STATUS") + vNotCompleted
    vStatusNotCancelled = cdav.PropFilter("STATUS") + vNotCancelled
    vStatusNeedsAction = cdav.PropFilter("STATUS") + vNeedsAction
    vStatusNotDefined = cdav.PropFilter("STATUS") + cdav.NotDefined()
    vNoCompleteDate = cdav.PropFilter("COMPLETED") + cdav.NotDefined()

    if _hacks == "ignore_completed1":
        filters.extend([vNoCompleteDate, vStatusNotCompleted, vStatusNotCancelled])
    elif _hacks == "ignore_completed2":
        filters.extend([vNoCompleteDate, vStatusNotDefined])
    elif _hacks == "ignore_completed3":
        filters.extend([vStatusNeedsAction])

    if searcher.start or searcher.end:
        filters.append(cdav.TimeRange(*widen(searcher.start, searcher.end, time_range_margin)))

    if searcher.alarm_start or searcher.alarm_end:
        filters.append(
            cdav.CompFilter("VALARM")
            + cdav.TimeRange(*widen(searcher.alarm_start, searcher.alarm_end, alarm_margin))
        )

    comp_mappings = [
        ("event", "VEVENT", Event),
        ("todo", "VTODO", Todo),
        ("journal", "VJOURNAL", Journal),
    ]

    for flag, comp_name, sync_class in comp_mappings:
        flagged = getattr(searcher, flag, False)

        if flagged:
            if comp_class is not None and comp_class is not sync_class:
                raise error.ConsistencyError(
                    f"inconsistent search parameters - comp_class = {comp_class}, want {sync_class}"
                )
            comp_class = sync_class

        if comp_filter and comp_filter.attributes.get("name") == comp_name:
            comp_class = sync_class

        if comp_class is sync_class:
            if comp_filter:
                assert comp_filter.attributes.get("name") == comp_name
            else:
                comp_filter = cdav.CompFilter(comp_name)
            _flag_component_type(searcher, flag)

    if comp_class and not comp_filter:
        raise error.ConsistencyError(f"unsupported comp class {comp_class} for search")

    if _hacks == "no_comp_filter":
        comp_filter = None

    for property in searcher._property_operator:
        operator = searcher._property_operator[property]
        prop_name = (
            "CATEGORIES" if property.lower() in ("category", "categories") else property.upper()
        )
        if operator == "undef":
            filters.append(cdav.PropFilter(prop_name) + cdav.NotDefined())
        elif operator == "!contains" and prop_name != "CATEGORIES":
            ## RFC 4791 9.7.5: a negated text-match is a negated substring match
            value = searcher._property_filters[property]
            if hasattr(value, "to_ical"):
                value = value.to_ical()
            filters.append(
                cdav.PropFilter(prop_name)
                + cdav.TextMatch(value, collation=_collation_str(searcher, property), negate=True)
            )
        elif operator in _NEGATED_OR_PRESENCE_OPERATORS:
            ## A bare prop-filter matches any defined property (RFC 4791
            ## 9.7.2).  That is all CalDAV can say about != (a negated
            ## text-match means "does not contain", not "not equal") and
            ## about def.  Nor does a negated text-match fit !contains on
            ## categories: the plural form means "not all of these", which
            ## is not the AND of one negation per category, and the
            ## singular form matches within one category, which a match
            ## against the whole comma-joined property value is not.  The
            ## client-side filter has to decide the rest.
            filters.append(cdav.PropFilter(prop_name))
        else:
            value = searcher._property_filters[property]
            property_ = property.upper()
            if property.lower() == "category":
                property_ = "CATEGORIES"
            if property.lower() == "categories":
                values = value.cats
            else:
                values = [value]

            for value in values:
                if hasattr(value, "to_ical"):
                    value = value.to_ical()

                match = cdav.TextMatch(value, collation=_collation_str(searcher, property))
                filters.append(cdav.PropFilter(property_) + match)

    if comp_filter and filters:
        comp_filter += filters
        vcalendar += comp_filter
    elif comp_filter:
        vcalendar += comp_filter
    elif filters:
        vcalendar += filters

    filter_elem = cdav.Filter() + vcalendar
    root = cdav.CalendarQuery() + [prop, filter_elem]

    return (root, comp_class)


def _dedup_resources(matches: list) -> list:
    """Drop repeated resources, keeping the first occurrence and the order.

    A search that is split into several server queries can return the same
    resource more than once: the include-completed split issues overlapping
    queries, and in a comp-type split a resource that legally holds both a
    VEVENT and a VTODO matches two of the three queries.

    The RECURRENCE-ID is part of the key: with ``expand=True`` every
    occurrence of a recurring event is a separate object carrying the URL of
    the resource, and those must all be kept.
    See https://github.com/python-caldav/caldav/issues/722
    """
    objects = []
    seen = set()
    for item in matches:
        recurrence_id = item.icalendar_component.get("RECURRENCE-ID")
        key = (item.url, recurrence_id.to_ical() if recurrence_id is not None else None)
        if key not in seen:
            seen.add(key)
            objects.append(item)
    return objects


def _text_search_untrusted(features: Any, text_filters: Iterable[str] = ()) -> bool:
    """Whether an empty text search may be the server failing rather than a miss.

    Decides if ``_hacks="insist"`` retries without the text filters, which
    downloads everything and filters client-side.  Only a feature profile
    saying so makes it untrusted; the filter is sent with the i;octet
    collation, so without search.text.case-sensitive a miss proves nothing.  A
    search-cache delay counts too: until the index catches up, a text filter
    matches nothing while an unfiltered REPORT finds the object (purelymail).
    With no profile configured nothing says the text search is broken, and
    fetching the whole calendar on every miss is too disruptive to do on a guess.

    ``text_filters`` names the properties the query filters on.  A query on
    UID alone is trusted wherever the profile says UID search works, as
    search.text.uid is probed with the query search() sends, i;octet and
    all: also where other text searches fail (Zimbra, Bedework) or their
    case-sensitivity is unknown or unsupported (#892).
    """
    if features.backward_compatibility_mode:
        return False
    if not features.is_supported("search.text.case-sensitive") and not (
        set(text_filters) == {"uid"} and features.is_supported("search.text.uid")
    ):
        return True
    return features.is_supported("search-cache", dict).get("behaviour", "normal") == "delay"


def _is_not_defined_supported(features: Any, prop: str) -> bool:
    """Check if is-not-defined search is supported for a specific property.

    Checks the property-specific sub-feature (e.g. search.is-not-defined.category
    or search.is-not-defined.dtend) if one is defined, otherwise falls back to
    the parent search.is-not-defined feature.

    The ``categories`` → ``category`` mapping exists because the feature is named
    after the singular form while the iCalendar property is plural.
    """
    from .compatibility_hints import FeatureSet

    feature_prop = "category" if prop == "categories" else prop
    sub_feature = f"search.is-not-defined.{feature_prop}"
    if sub_feature in FeatureSet.FEATURES:
        return features.is_supported(sub_feature)
    return features.is_supported("search.is-not-defined")


# Property filter attribute names used for cloning searchers with modified filters
_PROPERTY_FILTER_ATTRS = (
    "_property_filters",
    "_property_operator",
    "_property_locale",
    "_property_collation",
)


_VTIMEZONE = re.compile(r"^BEGIN:VTIMEZONE\b.*?^END:VTIMEZONE\b", re.I | re.M | re.S)
_RECURRENCE = re.compile(r"^(RRULE|RDATE|RECURRENCE-ID)[;:]", re.I | re.M)


def _is_recurring(obj: CalendarObjectResource) -> bool:
    """Whether a loaded object is (part of) a recurrence set, by a look at its text.

    The rules of a VTIMEZONE don't count.
    """
    if not obj.is_loaded():
        return False
    return bool(_RECURRENCE.search(_VTIMEZONE.sub("", to_normal_str(obj.data))))


class SearchAction(Enum):
    """Actions yielded by the search generator to be executed by sync/async wrappers."""

    RECURSIVE_SEARCH = auto()  # (clone, calendar, args) -> do recursive search
    SEARCH_WITH_COMPTYPES = auto()  # (args) -> search with all comp types
    REQUEST_REPORT = auto()  # (xml, comp_class, props) -> make CalDAV request
    LOAD_OBJECT = auto()  # (obj) -> load object data
    LOAD_OBJECTS_BATCH = (
        auto()
    )  # (calendar, objects) -> batch-load via calendar._batch_load_objects
    RELOAD_OBJECTS_BATCH = (
        auto()
    )  # (calendar, objects) -> load again via calendar._batch_load_objects(reload=True)
    RETURN = auto()  # (result) -> return this value


def _advance_search_gen(
    gen: "Generator[tuple[SearchAction, Any], Any, None]",
    result: Any = None,
    exc: BaseException | None = None,
) -> "tuple[SearchAction, Any] | None":
    """Phase 2 of the search driver protocol, shared by sync and async drivers.

    Feed the Phase-1 ``result`` (or the ``exc`` raised while executing the
    yielded action) back into the search generator.  Feeding an exception via
    ``gen.throw()`` lets the search logic's own try/except blocks act on it
    (the issue #681 time-range fallback, per-object load error handling, ...);
    if the generator does not handle it, ``gen.throw()`` re-raises it out of
    here, which is the correct propagation.

    Passing ``result=None, exc=None`` on a fresh generator primes it.

    :return: the next ``(action, data)`` to execute, or ``None`` when the
             generator is exhausted (StopIteration → the driver returns ``[]``).
    """
    try:
        if exc is not None:
            return gen.throw(exc)
        return gen.send(result)
    except StopIteration:
        return None


@dataclass
class CalDAVSearcher(Searcher):
    """The baseclass (which is generic, and not CalDAV-specific)
    allows building up a search query search logic.

    The base class also allows for simple client-side filtering (and
    at some point in the future, more complex client-side filtering).

    The CalDAV protocol is difficult, ambigiuous and does not offer
    all kind of searches.  Client-side filtering may be needed to
    smoothen over differences in how the different servers handle
    search queries, as well as allowing for more complex searches.

    A search may be performed by first setting up a CalDAVSearcher,
    populate it with filter options, and then initiate the search.
    The recommended approach (as of 3.0) is to create the searcher
    from a calendar:

    ``searcher = calendar.searcher(event=True, start=..., end=...)``
    ``searcher.add_property_filter("SUMMARY", "meeting")``
    ``results = searcher.search()``

    For simple searches, the direct method call still works:

    ``calendar.search(event=True, start=..., end=..., ...)``

    The ``todo``, ``event`` and ``journal`` parameters are booleans
    for filtering the component type.  It's currently recommended to
    set one and only one of them to True, as of 2025-11 there is no
    guarantees for correct behaviour if setting two of them.  Also, if
    none is given (the default), all objects should be returned -
    however, all examples in the CalDAV RFC filters things by
    component, and the different servers do different things when
    confronted with a search missing component type.  With the correct
    ``compatibility_hints`` (``davclient.features``) configured for
    the caldav server, the algorithms will ensure correct behaviour.

    Both the iCalendar standard and the (Cal)DAV standard defines
    "properties".  Make sure not to confuse those.  iCalendar
    properties used for filtering can be passed using
    ``searcher.add_property_filter``.
    """

    comp_class: Optional["CalendarObjectResource"] = None
    _explicit_operators: set = field(default_factory=set)
    _calendar: Optional["Calendar"] = field(default=None, repr=False)
    ## When False, all server-compatibility workarounds in _search_impl are
    ## disabled and the query the searcher describes is sent verbatim (a single
    ## REPORT, no comp-type splitting, no filter rewriting, no fallback retries).
    ## Used by the server-compatibility checker to observe raw server behaviour.
    ## Propagates to clones automatically via dataclasses.replace().
    _compatibility_workarounds: bool = True
    ## True when start/end is the 1970-2126 range injected for servers with a
    ## sliding window (search.unlimited-time-range), not a range of the
    ## caller's: it is neither widened nor a reason to post-filter.
    _injected_range: bool = field(default=False, repr=False)

    def add_property_filter(
        self,
        key: str,
        value: Any,
        operator: str = None,
        case_sensitive: bool = True,
        collation: Collation | None = None,
        locale: str | None = None,
    ) -> None:
        """Adds a filter for some specific iCalendar property.

        Examples of valid iCalendar properties: SUMMARY,
        LOCATION, DESCRIPTION, DTSTART, STATUS, CLASS, etc

        :param key: iCalendar property name (e.g., SUMMARY).
                   Special virtual property "category" (singular) is also supported
                   for substring matching within category names
        :param value: Filter value, should adhere to the type defined in the RFC
        :param operator: Comparison operator ("contains", "==", "in",
                        "!contains", "!=", "def", "undef"; see below). If not
                        specified, the server decides the matching behavior (usually
                        substring search per RFC). If explicitly set to "contains"
                        and the server doesn't support substring search, client-side
                        filtering is used (may transfer more data from server).
        :param case_sensitive: If False, text comparisons are case-insensitive.
                              Note: CalDAV standard case-insensitivity only applies
                              to ASCII characters.
        :param collation: Advanced collation strategy for text comparison.
                         May not work on all servers.
        :param locale: Locale string (e.g., "de_DE") for locale-aware collation.
                      Only used with collation=Collation.LOCALE. May not work on
                      all servers.

        **Supported operators:**

        * **contains** - substring match (e.g., "rain" matches "Training session"
          and "Singing in the rain")
        * **==** - exact match required, enforced client-side
        * **in** - equal to one of the values in a collection (a list, a
          range ...), e.g. ``PRIORITY`` in ``range(1, 4)``; the property must
          be defined.  Not for categories.
        * **!contains** - no substring match; the property must be defined
        * **!=** (or **<>**) - not an exact match; the property must be defined
        * **def** - matches if property is defined (value parameter ignored)
        * **undef** - matches if property is not defined (value parameter ignored)

        search() decides the negations, ``def`` and ``in`` client-side and
        leaves them out of the server query, unless ``post_filter=False``;
        then, as with build_search_xml_query() on its own, they are sent as the
        closest CalDAV filter that never excludes a match, and !=, def
        and in match any object where the property is defined.

        **Special handling for categories:**

        - **"categories"** (plural): Exact category name matching
          - "contains": subset check (all filter categories must be in component)
          - "==": exact set equality (same categories, order doesn't matter)
          - "!contains": not all of the filter categories are in the component
          - "!=": set inequality
          - Commas in filter values split into multiple categories

        - **"category"** (singular): Substring matching within category names
          - "contains": substring match (e.g., "out" matches "outdoor")
          - "==": exact match to at least one category name
          - "!contains" / "!=": no category name contains / equals the value
          - Commas in filter values treated as literal characters

        Examples:
            # Case-insensitive search
            searcher.add_property_filter("SUMMARY", "meeting", case_sensitive=False)

            # Explicit substring search (guaranteed via client-side if needed)
            searcher.add_property_filter("LOCATION", "room", operator="contains")

            # Exact match
            searcher.add_property_filter("STATUS", "CONFIRMED", operator="==")
        """
        if operator is not None:
            # Base class lowercases the key, so we need to as well
            self._explicit_operators.add(key.lower())
            super().add_property_filter(key, value, operator, case_sensitive, collation, locale)
        else:
            # operator not specified - don't pass it, let base class use default
            # Don't track as explicit
            super().add_property_filter(
                key,
                value,
                case_sensitive=case_sensitive,
                collation=collation,
                locale=locale,
            )

    def _text_filter_props(self) -> list[str]:
        """The properties filtered on a value, i.e. all but ``undef``."""
        return [prop for prop, op in self._property_operator.items() if op != "undef"]

    def _clone_without_filters(
        self,
        filters_to_remove: list[str] | None = None,
        clear_all_filters: bool = False,
    ) -> "CalDAVSearcher":
        """Create a clone of this searcher with specified property filters removed.

        This is used for compatibility workarounds where we need to remove certain
        filters from the server query and apply them client-side instead.

        :param filters_to_remove: List of property filter keys to remove (e.g., ["categories", "category"])
        :param clear_all_filters: If True, remove all property filters
        :return: Cloned searcher with filters removed
        """
        replacements = {}
        for attr in _PROPERTY_FILTER_ATTRS:
            if clear_all_filters:
                replacements[attr] = {}
            elif filters_to_remove:
                replacements[attr] = getattr(self, attr).copy()
                for key in filters_to_remove:
                    replacements[attr].pop(key, None)
            else:
                continue
        clone = replace(self, **replacements)
        # Update _explicit_operators if we removed specific filters
        if filters_to_remove and not clear_all_filters:
            clone._explicit_operators = self._explicit_operators - set(filters_to_remove)
        return clone

    def _search_impl(
        self,
        calendar: Calendar,
        server_expand: bool,
        split_expanded: bool,
        props: list[cdav.CalendarData] | None,
        xml: str | None,
        post_filter: bool | None,
        _hacks: str | None,
    ):
        """Core search implementation as a generator yielding actions.

        This generator contains all the search logic and yields (action, data) tuples
        that the caller (sync or async) executes. Results are sent back via .send().

        TODO: refactoring beyond readability?  Is this sane? If
        nothing else, the generator data flow better.  Possibly this
        method is too long and should be split up for improved
        readability

        Yields:
            Tuples of (SearchAction, data) where data depends on action type

        """
        if calendar is None:
            calendar = self._calendar
        if calendar is None:
            raise ValueError(
                "No calendar provided. Either pass a calendar to search() or "
                "create the searcher via calendar.searcher()"
            )

        ## When disabled, every server-compatibility workaround below is skipped
        ## and the query is sent verbatim (used by the compatibility checker to
        ## observe raw server behaviour).
        cw = self._compatibility_workarounds
        ## What the caller asked the server for, before the query is built
        caller_chose_data = props is not None or xml is not None

        ## Workaround for servers where REPORT without a time range only returns
        ## objects within a sliding window (search.unlimited-time-range: broken).
        ## Inject a wide time range covering 1970–2126 so that year-2000 test
        ## objects and other old data are returned.
        if (
            cw
            and not self.start
            and not self.end
            and not (self.expand or server_expand)
            and not calendar.client.features.is_supported("search.unlimited-time-range")
        ):
            clone = replace(
                self,
                start=datetime(1970, 1, 1, tzinfo=timezone.utc),
                end=datetime(2126, 1, 1, tzinfo=timezone.utc),
                _injected_range=True,
            )
            result = yield (
                SearchAction.RECURSIVE_SEARCH,
                (clone, calendar, server_expand, split_expanded, props, xml, post_filter, _hacks),
            )
            yield (SearchAction.RETURN, result)
            return

        ## Handle servers with broken component-type filtering (e.g., Bedework)
        comp_type_support = calendar.client.features.is_supported("search.comp-type", str)
        no_comp_filter = (
            cw
            and (self.comp_class or self.todo or self.event or self.journal)
            and comp_type_support == "broken"
            and post_filter is not False
        )
        if no_comp_filter:
            if not _hacks:
                _hacks = "no_comp_filter"
            post_filter = True

        ## Servers silently ignoring the comp-filter (e.g. OX, Yahoo) return
        ## the whole calendar.  The comp-filter is kept - Yahoo rejects a query
        ## without one - and the wrong-typed objects are dropped client-side.
        if (
            cw
            and (self.comp_class or self.todo or self.event or self.journal)
            and comp_type_support == "unsupported"
            and post_filter is None
        ):
            post_filter = True

        ## The client-side filter goes by the todo/event/journal flags.  A
        ## caller-supplied calendar-query bypasses build_search_xml_query,
        ## which would otherwise set them from comp_class.
        if (
            post_filter
            and comp_type_support in ("broken", "unsupported")
            and self.comp_class
            and not (self.todo or self.event or self.journal)
        ):
            flag = self.comp_class.__name__.lower()
            if flag in ("event", "todo", "journal"):
                _flag_component_type(self, flag)

        ## Setting default value for post_filter
        if (
            cw
            and post_filter is None
            and (
                (self.todo and not self.include_completed)
                or self.expand
                or "categories" in self._property_filters
                or "category" in self._property_filters
                or any(
                    op == "==" or op in _NEGATED_OR_PRESENCE_OPERATORS
                    for op in self._property_operator.values()
                )
                or not calendar.client.features.is_supported("search.text.case-sensitive")
                or not calendar.client.features.is_supported("search.time-range.accurate")
                ## the server can't place dates and floating times in the
                ## time zone of the search, see TIME_RANGE_MARGIN
                or ((self.start or self.end) and not self._injected_range)
                or self.alarm_start
                or self.alarm_end
            )
        ):
            post_filter = True

        ## split_expanded should only take effect on expanded data
        if not self.expand and not server_expand:
            split_expanded = False

        ## If the server stores exception VEVENTs as separate calendar objects, client-side
        ## expansion is unreliable (the master expands without knowing its exceptions, yielding
        ## duplicate occurrences).  Fall back to server-side expansion when it handles exceptions.
        if (
            cw
            and self.expand
            and not server_expand
            and not calendar.client.features.is_supported("save-load.event.recurrences.exception")
            and calendar.client.features.is_supported("search.recurrences.expanded.exception")
        ):
            server_expand = True

        if self.expand or server_expand:
            if not self.start or not self.end:
                raise error.ReportError("can't expand without a date range")

        ## special compatibility-case for servers that do not support text search at all
        ## (e.g. Zimbra and Robur, which ignore the filter and return everything).
        ## Remove all text-value filters and rely on client-side post_filter instead.
        ## A server may still filter on UID (search.text.uid: Zimbra, Bedework 5),
        ## so the UID filter stays in the query there, sparing a download of
        ## the whole calendar for every lookup, found or not.
        if (
            cw
            and not calendar.client.features.is_supported("search.text")
            and self._property_filters
            and post_filter is not False
        ):
            ## Only where an empty answer is trusted: a retry without the
            ## filter would download the calendar anyway (search-cache delay)
            keep_uid = (
                "uid" in self._property_filters
                and calendar.client.features.is_supported("search.text.uid")
                and not _text_search_untrusted(calendar.client.features, ["uid"])
            )
            text_filter_props = [
                prop for prop in self._text_filter_props() if not (keep_uid and prop == "uid")
            ]
            if text_filter_props:
                clone = self._clone_without_filters(text_filter_props)
                objects = yield (
                    SearchAction.RECURSIVE_SEARCH,
                    (clone, calendar, server_expand, split_expanded, props, xml, None, None),
                )
                yield (
                    SearchAction.RETURN,
                    self.filter(objects, post_filter, split_expanded, server_expand),
                )
                return

        ## special compatbility-case for servers that does not
        ## support category search properly
        if (
            cw
            and not calendar.client.features.is_supported("search.text.category")
            and ("categories" in self._property_filters or "category" in self._property_filters)
            and post_filter is not False
        ):
            clone = self._clone_without_filters(["categories", "category"])
            objects = yield (
                SearchAction.RECURSIVE_SEARCH,
                (clone, calendar, server_expand, split_expanded, props, xml, None, None),
            )
            yield (
                SearchAction.RETURN,
                self.filter(objects, post_filter, split_expanded, server_expand),
            )
            return

        ## Negated and "defined" filters are left out of the server query and
        ## decided client-side; see _NEGATED_OR_PRESENCE_OPERATORS.
        if cw and post_filter is not False:
            untrusted = [
                prop
                for prop, op in self._property_operator.items()
                if op in _NEGATED_OR_PRESENCE_OPERATORS
            ]
            if untrusted:
                clone = self._clone_without_filters(untrusted)
                objects = yield (
                    SearchAction.RECURSIVE_SEARCH,
                    (clone, calendar, server_expand, split_expanded, props, xml, None, None),
                )
                yield (
                    SearchAction.RETURN,
                    self.filter(
                        objects,
                        post_filter=True,
                        split_expanded=split_expanded,
                        server_expand=server_expand,
                    ),
                )
                return

        ## special compatibility-case for servers that do not support is-not-defined
        ## for specific properties (e.g. search.is-not-defined.category or .dtend)
        if cw and post_filter is not False:
            undef_props_without_support = [
                prop
                for prop, op in self._property_operator.items()
                if op == "undef" and not _is_not_defined_supported(calendar.client.features, prop)
            ]
            if undef_props_without_support:
                clone = self._clone_without_filters(undef_props_without_support)
                objects = yield (
                    SearchAction.RECURSIVE_SEARCH,
                    (clone, calendar, server_expand, split_expanded, props, xml, None, None),
                )
                yield (
                    SearchAction.RETURN,
                    self.filter(
                        objects,
                        post_filter=True,
                        split_expanded=split_expanded,
                        server_expand=server_expand,
                    ),
                )
                return

        ## special compatibility-case for servers that do not support substring search
        if (
            cw
            and not calendar.client.features.is_supported("search.text.substring")
            and post_filter is not False
        ):
            explicit_contains = [
                prop
                for prop in self._property_operator
                if prop in self._explicit_operators and self._property_operator[prop] == "contains"
            ]
            if explicit_contains:
                clone = self._clone_without_filters(explicit_contains)
                objects = yield (
                    SearchAction.RECURSIVE_SEARCH,
                    (clone, calendar, server_expand, split_expanded, props, xml, None, None),
                )
                yield (
                    SearchAction.RETURN,
                    self.filter(
                        objects,
                        post_filter=True,
                        split_expanded=split_expanded,
                        server_expand=server_expand,
                    ),
                )
                return

        ## special compatibility-case for servers that does not
        ## support combined searches very well
        if (
            cw
            and not calendar.client.features.is_supported("search.combined-is-logical-and")
            and post_filter is not False
        ):
            if self.start or self.end:
                if self._property_filters:
                    clone = self._clone_without_filters(clear_all_filters=True)
                    objects = yield (
                        SearchAction.RECURSIVE_SEARCH,
                        (clone, calendar, server_expand, split_expanded, props, xml, None, None),
                    )
                    yield (
                        SearchAction.RETURN,
                        self.filter(objects, True, split_expanded, server_expand),
                    )
                    return

        ## There are two ways to get the pending tasks - we can
        ## ask the server to filter them out, or we can do it
        ## client side.

        ## If the server does not support combined searches, then it's
        ## safest to do it client-side.

        ## There is a special case (observed with radicale as of
        ## 2025-11) where future recurrences of a task does not
        ## match when doing a server-side filtering, so for this
        ## case we also do client-side filtering (but the
        ## "feature"
        ## search.recurrences.includes-implicit.todo.pending will
        ## not be supported if the feature
        ## "search.recurrences.includes-implicit.todo" is not
        ## supported ... hence the weird or below)

        ## To be completely sure to get all pending tasks, for all
        ## server implementations and for all valid icalendar
        ## objects, we send three different searches to the
        ## server.  This is probably bloated, and may in many
        ## cases be more expensive than to ask for all tasks.  At
        ## the other hand, for a well-used and well-handled old
        ## todo-list, there may be a small set of pending tasks
        ## and heaps of done tasks.

        ## TODO: consider if not ignore_completed3 is sufficient,
        ## then the recursive part of the query here is moot, and
        ## we wouldn't waste so much time on repeated queries
        if cw and self.todo and self.include_completed is False:
            clone = replace(self, include_completed=True)
            clone.include_completed = True  ## Why?  Isn't this redundant?
            clone.expand = False

            if (
                not no_comp_filter
                and calendar.client.features.is_supported("search.text")
                and calendar.client.features.is_supported("search.combined-is-logical-and")
                and (
                    not calendar.client.features.is_supported(
                        "search.recurrences.includes-implicit.todo"
                    )
                    or calendar.client.features.is_supported(
                        "search.recurrences.includes-implicit.todo.pending"
                    )
                )
            ):
                matches = []
                for hacks in ("ignore_completed1", "ignore_completed2", "ignore_completed3"):
                    result = yield (
                        SearchAction.RECURSIVE_SEARCH,
                        (clone, calendar, server_expand, False, props, xml, None, hacks),
                    )
                    matches.extend(result)
            else:
                matches = yield (
                    SearchAction.RECURSIVE_SEARCH,
                    (clone, calendar, server_expand, False, props, xml, None, _hacks),
                )

            objects = _dedup_resources(matches)
        else:
            orig_xml = xml

            if not xml or (not isinstance(xml, str) and not xml.tag.endswith("calendar-query")):
                (xml, self.comp_class) = self.build_search_xml_query(
                    server_expand,
                    props=props,
                    filters=xml,
                    _hacks=_hacks,
                    _time_range_margin=TIME_RANGE_MARGIN if cw and post_filter else None,
                )

            ## A CALDAV:time-range (and VALARM) filter is a component-level filter:
            ## RFC4791 section 9.7 only allows it inside a comp-filter for
            ## VEVENT/VTODO/VJOURNAL/VFREEBUSY/VALARM, never directly under VCALENDAR.
            ## So when no component type is given we cannot place such a filter in an
            ## RFC-legal way - we must split the search into one query per component
            ## type (search.time-range.comp-type-optional).  This is independent of
            ## search.comp-type.optional, which only governs comp-type-less queries
            ## WITHOUT any filter.
            ## The same applies to a prop-filter (CATEGORIES, SUMMARY, ...): under
            ## VCALENDAR it would filter on VCALENDAR's own properties (which lack
            ## component properties), so servers match nothing
            ## (search.text.comp-type-optional).
            ## See https://github.com/python-caldav/caldav/issues/681
            has_component_level_filter = bool(
                self.start or self.end or self.alarm_start or self.alarm_end
            )
            has_property_filter = bool(self._property_filters)
            needs_comptype_split = (
                cw
                and not self.comp_class
                and (
                    not calendar.client.features.is_supported("search.comp-type.optional")
                    or (
                        has_component_level_filter
                        and not calendar.client.features.is_supported(
                            "search.time-range.comp-type-optional"
                        )
                    )
                    or (
                        has_property_filter
                        and not calendar.client.features.is_supported(
                            "search.text.comp-type-optional"
                        )
                    )
                )
            )
            if needs_comptype_split:
                ## The include_completed default for the split is resolved
                ## inside _search_with_comptypes, on a clone.  Setting it on
                ## self here would permanently change the meaning of the
                ## caller's searcher - the issue-#650 class of bug.
                result = yield (
                    SearchAction.SEARCH_WITH_COMPTYPES,
                    (calendar, server_expand, split_expanded, props, orig_xml, _hacks, post_filter),
                )
                yield (SearchAction.RETURN, result)
                return

            try:
                response, objects = yield (
                    SearchAction.REQUEST_REPORT,
                    (calendar, xml, self.comp_class, props),
                )
            except error.ReportError as err:
                ## Reactive workaround for https://github.com/python-caldav/caldav/issues/681:
                ## if the server was (optimistically) configured as supporting
                ## search.time-range.comp-type-optional but actually rejects the
                ## comp-type-less time-range query (e.g. SabreDAV's HTTP 400 "You cannot
                ## add time-range filters on the VCALENDAR component"), retry by splitting
                ## into one query per component type.  Also covers prop-filters
                ## (search.text.comp-type-optional).  orig_xml must be empty - if the
                ## caller passed a full calendar-query we cannot rebuild it per comp-type.
                if (
                    cw
                    and not self.comp_class
                    and not orig_xml
                    and (has_component_level_filter or has_property_filter)
                ):
                    result = yield (
                        SearchAction.SEARCH_WITH_COMPTYPES,
                        (
                            calendar,
                            server_expand,
                            split_expanded,
                            props,
                            orig_xml,
                            _hacks,
                            post_filter,
                        ),
                    )
                    yield (SearchAction.RETURN, result)
                    return
                if (
                    cw
                    and calendar.client.features.backward_compatibility_mode
                    and not self.comp_class
                    and "400" not in err.reason
                ):
                    result = yield (
                        SearchAction.SEARCH_WITH_COMPTYPES,
                        (
                            calendar,
                            server_expand,
                            split_expanded,
                            props,
                            orig_xml,
                            _hacks,
                            post_filter,
                        ),
                    )
                    yield (SearchAction.RETURN, result)
                    return
                raise

            if not objects and not self.comp_class and _hacks == "insist":
                result = yield (
                    SearchAction.SEARCH_WITH_COMPTYPES,
                    (calendar, server_expand, split_expanded, props, orig_xml, _hacks, post_filter),
                )
                yield (SearchAction.RETURN, result)
                return

            ## If _hacks=="insist" and still no results despite having text property
            ## filters, the server may not support text search (i;octet collation,
            ## search.text.case-sensitive), or its search index may lag behind the writes (e.g.
            ## purelymail, for minutes).  Retry without the text filters and rely
            ## on client-side post_filter (which is guaranteed True in get_object_by_uid).
            ## Only on a server whose profile says its text search fails: anywhere
            ## else an empty answer is taken as a genuine miss, as the retry
            ## fetches everything.
            if (
                not objects
                and _hacks == "insist"
                and self._property_filters
                and _text_search_untrusted(calendar.client.features, self._text_filter_props())
            ):
                non_undef_filters = self._text_filter_props()
                if non_undef_filters:
                    clone = self._clone_without_filters(non_undef_filters)
                    result = yield (
                        SearchAction.RECURSIVE_SEARCH,
                        (
                            clone,
                            calendar,
                            server_expand,
                            split_expanded,
                            props,
                            orig_xml,
                            None,
                            None,
                        ),
                    )
                    yield (
                        SearchAction.RETURN,
                        self.filter(result, post_filter, split_expanded, server_expand),
                    )
                    return

        # Bedework leaves the exceptions out of the calendar-data of a search.
        # Only what the search itself returned; the batch load below fetches whole objects.
        # Not after a server-side expansion: its instances carry a RECURRENCE-ID, and a
        # multiget would swap them for the unexpanded master and exception
        partial = []
        if (
            cw
            and not caller_chose_data
            and not server_expand
            and not calendar.client.features.is_supported(
                "search.recurrences.exception.in-calendar-data"
            )
        ):
            partial = [o for o in objects if _is_recurring(o)]

        # Post-process: batch-load unloaded objects in one REPORT instead of N GETs
        yield (SearchAction.LOAD_OBJECTS_BATCH, (calendar, objects))
        if partial:
            yield (SearchAction.RELOAD_OBJECTS_BATCH, (calendar, partial))
        objects = [o for o in objects if o.is_loaded() or o.has_component()]

        # Google sometimes returns empty objects
        objects = [o for o in objects if o.has_component()]
        objects = self.filter(objects, post_filter, split_expanded, server_expand)

        # Partial workaround for https://github.com/python-caldav/caldav/issues/201
        # Re-issue a batch load in case any objects need a second fetch
        yield (SearchAction.LOAD_OBJECTS_BATCH, (calendar, objects))

        yield (SearchAction.RETURN, self.sort(objects))

    def search(
        self,
        calendar: Calendar = None,
        server_expand: bool = False,
        split_expanded: bool = True,
        props: list[cdav.CalendarData] | None = None,
        xml: str = None,
        post_filter=None,
        _hacks: str = None,
        compatibility_workarounds: bool | None = None,
    ) -> list[CalendarObjectResource]:
        """Do the search on a CalDAV calendar.

        Only CalDAV-specific parameters goes to this method.  Those
        parameters are pretty obscure - mostly for power users and
        internal usage.  Unless you have some very special needs, the
        recommendation is to not pass anything.

        :param calendar: Calendar to be searched (optional if searcher was created
                        from a calendar via ``calendar.searcher()``)
        :param server_expand: Ask the CalDAV server to expand recurrences
        :param split_expanded: Send expanded recurrences as multiple objects
        :param props: CalDAV properties to send in the query
        :param xml: XML query to be sent to the server (string or elements)
        :param post_filter: Do client-side filtering after querying the server
        :param _hacks: Please don't ask!
        :param compatibility_workarounds: When ``False``, all server-compatibility
                        workarounds are disabled and the query is sent verbatim
                        (single REPORT, no comp-type splitting, no filter
                        rewriting, no fallback retries).  Mainly for the
                        server-compatibility checker, to observe raw server
                        behaviour.  ``None`` (the default) leaves the searcher's
                        current setting unchanged.

        Make sure not to confuse he CalDAV properties with iCalendar properties.

        If ``xml`` is given, any other filtering will not be sent to the server.
        They may still be applied through client-side filtering. (TODO: work in progress)

        ``post_filter`` takes three values, ``True`` will always
        filter the results, ``False`` will never filter the results,
        and the default ``None`` filters when the search needs it: a
        time-range search, an expanded search, pending tasks, or a
        filter the server is known not to handle.  When the results are
        filtered, the time ranges sent to the server are widened by a
        day on each side, so all-day events and floating times can be
        matched in the time zone of the search.

        In the CalDAV protocol, a VCALENDAR object returned from the
        server may contain only one event/task/journal - but if the
        object is recurrent, it may contain several recurrences.
        ``split_expanded`` will split the recurrences into several
        objects.  If you don't know what you're doing, then leave this
        flag on.

        """
        if compatibility_workarounds is not None:
            self._compatibility_workarounds = compatibility_workarounds
        gen = self._search_impl(
            calendar, server_expand, split_expanded, props, xml, post_filter, _hacks
        )

        ## The driver alternates Phase 1 (execute the yielded action, here) and
        ## Phase 2 (feed the result/exception back, in _advance_search_gen).  Only
        ## Phase 1 differs between sync and async; the generator protocol is shared.
        step = _advance_search_gen(gen)  # prime the generator
        while step is not None:
            action, data = step
            if action == SearchAction.RETURN:
                return data
            result = exc = None
            try:
                result = self._dispatch_search_action(action, data)
            except Exception as e:
                exc = e
            step = _advance_search_gen(gen, result, exc)
        return []

    def _dispatch_search_action(self, action: SearchAction, data: Any) -> Any:
        """Phase 1 of the sync search driver: execute one yielded SearchAction.

        Returns the value to feed back into the generator (``None`` for actions
        whose effect is a side effect).  ``RETURN`` is handled by the driver
        loop itself.  Sync twin of :meth:`_async_dispatch_search_action`.
        """
        if action == SearchAction.RECURSIVE_SEARCH:
            clone, cal, srv_exp, spl_exp, prp, xm, pf, hk = data
            return clone.search(cal, srv_exp, spl_exp, prp, xm, pf, hk)
        if action == SearchAction.SEARCH_WITH_COMPTYPES:
            cal, srv_exp, spl_exp, prp, xm, hk, pf = data
            return self._search_with_comptypes(cal, srv_exp, spl_exp, prp, xm, hk, pf)
        if action == SearchAction.REQUEST_REPORT:
            cal, xm, comp_cls, prp = data
            return cal._request_report_build_resultlist(xm, comp_cls, props=prp)
        if action == SearchAction.LOAD_OBJECT:
            data.load(only_if_unloaded=True)
            return None
        if action == SearchAction.LOAD_OBJECTS_BATCH:
            cal, objs = data
            cal._batch_load_objects(objs)
            return None
        if action == SearchAction.RELOAD_OBJECTS_BATCH:
            cal, objs = data
            cal._batch_load_objects(objs, reload=True)
            return None
        raise AssertionError(f"unhandled search action {action!r}")

    def _search_with_comptypes(
        self,
        calendar: Calendar,
        server_expand: bool = False,
        split_expanded: bool = True,
        props: list[cdav.CalendarData] | None = None,
        xml: str = None,
        _hacks: str = None,
        post_filter: bool = None,
    ) -> list[CalendarObjectResource]:
        """
        Internal method - does three searches, one for each comp class (event, journal, todo).

        Note that the results come back grouped by component type rather than
        in server order; three queries cannot preserve an order that only one
        query ever had.  Pass a sort key if the order matters.
        """
        if xml and (isinstance(xml, str) or "calendar-query" in xml.tag):
            # Full XML provided – cannot inject a comp-type filter into it.
            # Fall back to a single REPORT request with the XML as-is; the
            # server is expected to return whatever comp-types the query
            # matches, and comp_class detection falls back to auto-detect.
            _, objects = calendar._request_report_build_resultlist(xml, None, props)
            return self.sort(objects)
        objects = []

        base = self._comptype_split_base()

        ## With _hacks="insist", a comp-type that comes back empty retries
        ## without the text filters and downloads everything of that type.
        ## An empty answer is genuine as long as some other comp-type matched
        ## (get_object_by_uid on a VTODO used to fetch all events and journals),
        ## so insist only when the whole split came back empty.
        insist_twice = _hacks == "insist" and _text_search_untrusted(
            calendar.client.features, self._text_filter_props()
        )
        for hacks in [None, _hacks] if insist_twice else [_hacks]:
            for comp_class in (Event, Todo, Journal):
                if not calendar.client.features.is_supported(
                    f"save-load.{comp_class.__name__.lower()}"
                ):
                    continue
                clone = replace(base)
                clone.comp_class = comp_class
                objects += clone.search(
                    calendar, server_expand, split_expanded, props, xml, post_filter, hacks
                )
            if objects:
                break
        return self.sort(_dedup_resources(objects))

    async def async_search(
        self,
        calendar: "AsyncCalendar" = None,
        server_expand: bool = False,
        split_expanded: bool = True,
        props: list[cdav.CalendarData] | None = None,
        xml: str = None,
        post_filter=None,
        _hacks: str = None,
        compatibility_workarounds: bool | None = None,
    ) -> list["AsyncCalendarObjectResource"]:
        """Async version of search() - does the search on an AsyncCalendar.

        This method mirrors the sync search() method but uses async HTTP operations.
        All the same compatibility logic is applied.

        See the sync search() method for full documentation.
        """
        if compatibility_workarounds is not None:
            self._compatibility_workarounds = compatibility_workarounds
        gen = self._search_impl(
            calendar, server_expand, split_expanded, props, xml, post_filter, _hacks
        )

        ## See the sync search() driver: only Phase 1 (the action execution) is
        ## awaited here; the Phase-2 generator protocol is shared via
        ## _advance_search_gen.
        step = _advance_search_gen(gen)  # prime the generator
        while step is not None:
            action, data = step
            if action == SearchAction.RETURN:
                return data
            result = exc = None
            try:
                result = await self._async_dispatch_search_action(action, data)
            except Exception as e:
                exc = e
            step = _advance_search_gen(gen, result, exc)
        return []

    async def _async_dispatch_search_action(self, action: SearchAction, data: Any) -> Any:
        """Phase 1 of the async search driver: execute one yielded SearchAction.

        Async twin of :meth:`_dispatch_search_action`; see it for semantics.
        """
        if action == SearchAction.RECURSIVE_SEARCH:
            clone, cal, srv_exp, spl_exp, prp, xm, pf, hk = data
            return await clone.async_search(cal, srv_exp, spl_exp, prp, xm, pf, hk)
        if action == SearchAction.SEARCH_WITH_COMPTYPES:
            cal, srv_exp, spl_exp, prp, xm, hk, pf = data
            return await self._async_search_with_comptypes(cal, srv_exp, spl_exp, prp, xm, hk, pf)
        if action == SearchAction.REQUEST_REPORT:
            cal, xm, comp_cls, prp = data
            return await cal._request_report_build_resultlist(xm, comp_cls, props=prp)
        if action == SearchAction.LOAD_OBJECT:
            load_result = data.load(only_if_unloaded=True)
            if inspect.isawaitable(load_result):
                await load_result
            return None
        if action == SearchAction.LOAD_OBJECTS_BATCH:
            cal, objs = data
            await cal._async_batch_load_objects(objs)
            return None
        if action == SearchAction.RELOAD_OBJECTS_BATCH:
            cal, objs = data
            await cal._async_batch_load_objects(objs, reload=True)
            return None
        raise AssertionError(f"unhandled search action {action!r}")

    async def _async_search_with_comptypes(
        self,
        calendar: "AsyncCalendar",
        server_expand: bool = False,
        split_expanded: bool = True,
        props: list[cdav.CalendarData] | None = None,
        xml: str = None,
        _hacks: str = None,
        post_filter: bool = None,
    ) -> list["AsyncCalendarObjectResource"]:
        """
        Internal async method - does three searches, one for each comp class.
        """
        if xml and (isinstance(xml, str) or "calendar-query" in xml.tag):
            # Full XML provided – cannot inject a comp-type filter into it.
            # Fall back to a single REPORT request with the XML as-is.
            _, objects = await calendar._request_report_build_resultlist(xml, None, props)
            return self.sort(objects)
        objects: list[AsyncCalendarObjectResource] = []

        base = self._comptype_split_base()

        ## See _search_with_comptypes for why "insist" is deferred.
        insist_twice = _hacks == "insist" and _text_search_untrusted(
            calendar.client.features, self._text_filter_props()
        )
        for hacks in [None, _hacks] if insist_twice else [_hacks]:
            for comp_class in (Event, Todo, Journal):
                if not calendar.client.features.is_supported(
                    f"save-load.{comp_class.__name__.lower()}"
                ):
                    continue
                clone = replace(base)
                clone.comp_class = comp_class
                results = await clone.async_search(
                    calendar, server_expand, split_expanded, props, xml, post_filter, hacks
                )
                objects.extend(results)
            if objects:
                break
        return self.sort(_dedup_resources(objects))

    def filter(
        self,
        objects: list[CalendarObjectResource],
        post_filter: bool | None = None,
        split_expanded: bool = True,
        server_expand: bool = False,
    ) -> list[CalendarObjectResource]:
        """Apply client-side filtering and handle recurrence expansion/splitting.

        This method delegates to the operations layer filter_search_results().
        See that function for full documentation.

        :param objects: List of Event/Todo/Journal objects to filter
        :param post_filter: Whether to apply the searcher's filter logic
        :param split_expanded: Whether to split recurrence sets into separate objects
        :param server_expand: Whether server was asked to expand recurrences
        :return: Filtered and/or split list of CalendarObjectResource objects
        """
        ## icalendar_searcher.Searcher.check_component() mutates include_completed from
        ## None to the effective default (not self.todo) on first use, and also mutates
        ## event/journal/todo flags from None to True/False.  This breaks reuse of a
        ## CalDAVSearcher instance across multiple search() calls (issue #650).
        ## Use a copy with include_completed already resolved so the original is unchanged.
        searcher = self
        if self.include_completed is None:
            searcher = replace(self, include_completed=not self.todo if self.todo else True)
        return filter_search_results(
            objects=objects,
            searcher=searcher,
            post_filter=post_filter,
            split_expanded=split_expanded,
            server_expand=server_expand,
        )

    def _comptype_split_base(self) -> "CalDAVSearcher":
        """Return the searcher the per-comp-type clones are built from.

        A truthy ``event``/``todo``/``journal`` flag would have produced a
        ``comp_class``, and the split only happens when there is none — so
        reaching here with one set means the caller and the driver disagree.
        ``event=False`` is *not* such a case: it is a legal argument to the
        public ``search()``, and testing it with ``is None`` used to trip a
        bare, message-less ``AssertionError``.

        ``include_completed`` defaults to True for the split (otherwise the
        VTODO sub-search would quietly drop completed tasks), but that is
        resolved on a copy: writing it back to ``self`` would change the
        meaning of the caller's searcher for every later call — the
        issue-#650 class of bug.
        """
        error.assert_(not (self.event or self.todo or self.journal))
        if self.include_completed is None:
            return replace(self, include_completed=True)
        return self

    def build_search_xml_query(
        self, server_expand=False, props=None, filters=None, _hacks=None, _time_range_margin=None
    ):
        """Build a CalDAV calendar-query XML request.

        Delegates to the operations layer for the actual XML building.
        This method updates self.comp_class as a side effect based on
        the search parameters.

        :param server_expand: Ask server to expand recurrences
        :param props: Additional CalDAV properties to request
        :param filters: Pre-built filter elements (or None to build from self)
        :param _hacks: Compatibility hack mode
        :param _time_range_margin: Widen the time ranges by this timedelta
        :return: Tuple of (xml_element, comp_class)
        """
        xml, comp_class = _build_search_xml_query(
            searcher=self,
            server_expand=server_expand,
            props=props,
            filters=filters,
            _hacks=_hacks,
            time_range_margin=_time_range_margin,
        )
        # Update self.comp_class from the result (side effect for compatibility)
        self.comp_class = comp_class
        return (xml, comp_class)
