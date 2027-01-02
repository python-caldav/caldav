#!/usr/bin/env python
import datetime
import functools
import importlib.resources
import logging
import pathlib
import re
import uuid
import zoneinfo
from collections.abc import Iterator

import icalendar

from caldav.lib import error
from caldav.lib.python_utilities import to_normal_str

## Global counter.  We don't want to be too verbose on the users, ref https://github.com/home-assistant/core/issues/86938
fixup_error_loggings = 0


@functools.cache
def tzdata_links() -> dict[str, str]:
    """The tz database's link names, each to the zone it points to (Europe/Oslo to Europe/Berlin).

    Read from the ``tzdata`` package's ``tzdata.zi`` where it is installed, else from the
    system's (``zoneinfo.TZPATH``); empty where neither is found.
    """
    sources = []
    try:
        sources.append(importlib.resources.files("tzdata").joinpath("zoneinfo", "tzdata.zi"))
    except ModuleNotFoundError:
        pass  # tzdata is optional; fall back to the system's tz database below
    sources += [pathlib.Path(path, "tzdata.zi") for path in zoneinfo.TZPATH]
    for source in sources:
        try:
            text = source.read_text(encoding="utf-8")
        except (OSError, ValueError):
            continue
        return _parse_links(text)
    return {}


def _parse_links(text: str) -> dict[str, str]:
    """The ``L`` lines of a ``tzdata.zi``, each link to the zone it ends up at."""
    links = {}
    for line in text.splitlines():
        if line.startswith("L "):
            _, target, link = line.split()
            links[link] = target
    for link, target in links.items():  # a link to a link points on to the zone
        seen = {link}
        while target in links and target not in seen:
            seen.add(target)
            target = links[target]
        links[link] = target
    return links


def canonical_tzids(data: str) -> str:
    """``data`` with every TZID that is a tz database link given as the zone it points to.

    A VTIMEZONE for a link is renamed, or dropped where one for the zone is there already.
    ``data`` comes back as it is where it names no link.
    """
    ## UTC and GMT are links to Etc/UTC and Etc/GMT, but icalendar reads a
    ## TZID=UTC time as a UTC one and would write it with both a TZID and a Z,
    ## which RFC 5545 forbids.
    links = {
        link: zone for link, zone in tzdata_links().items() if zone not in ("Etc/UTC", "Etc/GMT")
    }
    cal = icalendar.Calendar.from_ical(data)
    changed = False
    named = {str(tz["TZID"]) for tz in cal.walk("VTIMEZONE") if "TZID" in tz}
    for component in cal.walk():
        if component.name == "VTIMEZONE":
            continue
        for value in component.values():
            for prop in value if isinstance(value, list) else [value]:
                params = getattr(prop, "params", None)
                if params and params.get("TZID") in links:
                    params["TZID"] = links[params["TZID"]]
                    changed = True
    for tz in list(cal.walk("VTIMEZONE")):
        target = links.get(str(tz.get("TZID")))
        if target is None:
            continue
        changed = True
        if target in named:
            cal.subcomponents.remove(tz)
        else:
            if str(tz.get("X-LIC-LOCATION")) == str(tz["TZID"]):
                tz["X-LIC-LOCATION"] = target
            tz["TZID"] = target
            named.add(target)
    return cal.to_ical().decode() if changed else data


def duration_as_due(data: str) -> str:
    """``data`` with each task's DTSTART and DURATION given as DTSTART and DUE.

    The DUE is the one icalendar computes.  A task icalendar cannot compute
    one for, and ``data`` icalendar cannot read, come back as they are.
    """
    try:
        cal = icalendar.Calendar.from_ical(data)
    except ValueError:
        return data
    changed = False
    for task in cal.walk("VTODO"):
        if "DTSTART" not in task or "DURATION" not in task or "DUE" in task:
            continue
        try:
            task.end = task.end
        except icalendar.InvalidCalendar:
            continue
        changed = True
    return cal.to_ical().decode() if changed else data


def parse_ical(data, context: str | None = None) -> icalendar.Calendar:
    """icalendar.Calendar.from_ical(), with a usable error for a body that
    holds no iCalendar at all.

    Servers do send such bodies: an empty object in a scheduling inbox, an HTML
    error page delivered with a 200, a notification carrying only headers.
    from_ical() answers with `ValueError: Found no components where exactly one
    is required`, which names neither the object the data came from nor the fact
    that it came off the wire - so the traceback tells you almost nothing.

    The guard is deliberately narrow.  Data that does contain a component is
    handed to icalendar unchanged, whatever it then makes of it: reclassifying
    every parse failure as a server error would hide client-side bugs.

    Args:
        data: the body, str or bytes.
        context: where it came from, typically a URL.  Included in the error.

    Raises:
        error.ResponseError: when the body contains no iCalendar component.
    """
    text = to_normal_str(data) if data is not None else ""
    if "BEGIN:" not in text.upper():
        where = f" from {context}" if context else ""
        raise error.ResponseError(
            f"no iCalendar data{where}: the body holds no BEGIN: line, got {text.strip()[:200]!r}"
        )
    return icalendar.Calendar.from_ical(data)


_VTIMEZONE = re.compile(
    r"^BEGIN:VTIMEZONE\r?\n.*?^END:VTIMEZONE\r?\n",
    re.MULTILINE | re.DOTALL | re.IGNORECASE,
)
_TZID = re.compile(r"^TZID:([^\r\n]+)", re.MULTILINE | re.IGNORECASE)


_IANA_NAMES: "dict | None" = None


def _iana_names():
    """Map lowercased tz database names to their canonical spelling"""
    global _IANA_NAMES
    if _IANA_NAMES is None:
        _IANA_NAMES = {name.lower(): name for name in zoneinfo.available_timezones()}
    return _IANA_NAMES


class _SpelledZoneInfo(zoneinfo.ZoneInfo):
    """A zone which vobject saves with the TZID spelling found in the data"""

    tzid_in_data: str

    @property
    def key(self):
        return self.tzid_in_data


def _zone(tzid: str, name: str) -> zoneinfo.ZoneInfo:
    if tzid == name:
        return zoneinfo.ZoneInfo(name)
    zone = _SpelledZoneInfo.no_cache(name)
    zone.tzid_in_data = tzid
    return zone


## vobject treats these specially on serialization; leave them alone
_UTC_NAMES = {"utc", "etc/utc", "gmt", "etc/gmt", "uct", "etc/uct", "zulu", "etc/zulu"}


def _split_iana_vtimezones(data: str):
    """Separate out the VTIMEZONE blocks whose TZID is a tz database name.

    Returns the remaining data and a list of (tzid, canonical name, block).
    """
    found = []
    if "VTIMEZONE" not in data.upper():
        return data, found

    def replace(match):
        block = match.group(0)
        tzid = _TZID.search(re.sub(r"\r?\n[ \t]", "", block))
        if tzid:
            tzid = tzid.group(1).strip()
            name = _iana_names().get(tzid.lstrip("/").lower())
            if name and name.lower() not in _UTC_NAMES:
                found.append((tzid, name, block))
                return ""
        return block

    return _VTIMEZONE.sub(replace, data), found


def read_vobject(data: str):
    """Like vobject.readOne, but use the tz database for IANA TZIDs.

    The original VTIMEZONE blocks are kept, so reading does not alter them.
    """
    import vobject

    stripped, found = _split_iana_vtimezones(data)
    for tzid, name, _ in found:
        vobject.icalendar.registerTzid(tzid, _zone(tzid, name))
    calendar = vobject.readOne(stripped)
    for _, _, block in found:
        ## transform=False, or vobject would register the stale rules again
        calendar.add(vobject.readOne(block, transform=False))
    return calendar


## Fixups to the icalendar data to work around compatibility issues.

## TODO:

## 1) this should only be done if needed.  Use try-except around the
## fragments where icalendar/vobject is parsing ical data, and do the
## fixups there.

## 2) arguably, this is outside the scope of the caldav library.
## check if this can be done in vobject or icalendar libraries instead
## of here


## TODO: would be nice with proper documentation on what systems are
## generating broken data.  Compatibility issues should also be collected
## in the documentation. somewhere.
def fix(event):
    """This function receives some ical as it's given from the server, checks for
    breakages with the standard, and attempts to fix up known issues:

    1) COMPLETED MUST be a datetime in UTC according to the RFC, but sometimes
    a date is given. (Google Calendar?) SOGo!  Ref https://github.com/home-assistant/core/issues/106671


    2) The RFC does not specify any range restrictions on the dates,
    but clearly it doesn't make sense with a CREATED-timestamp that is
    centuries or decades before RFC2445 was published in 1998.
    Apparently some calendar servers generate nonsensical CREATED
    timestamps while other calendar servers can't handle CREATED
    timestamps prior to 1970.  Probably it would make more sense to
    drop the CREATED line completely rather than moving it from the
    end of year 0AD to the beginning of year 1970. (Google Calendar)

    3) iCloud apparently duplicates the DTSTAMP property sometimes -
    keep the first DTSTAMP encountered (arguably the DTSTAMP with earliest value
    should be kept).

    4) ref https://github.com/python-caldav/caldav/issues/37,
    X-APPLE-STRUCTURED-EVENT attribute sometimes comes with trailing
    white space.  I've decided to remove all trailing spaces, since
    they seem to cause a traceback with vobject and those lines are
    simply ignored by icalendar.

    5) Zimbra can apparently create events with both dtstart, dtend
    and duration set - which is forbidden according to the RFC.  We
    should probably verify that the data is consistent.  As for now,
    we'll just drop DURATION or DTEND (whatever comes last).

    6) On FOSSDEM I was presented with icalendar data missing the
    DTSTAMP field.  This is mandatory according to the RFC.

    7) An empty CATEGORIES line holds no category.  The icalendar
    library inserts one when ``component.categories`` is read on a
    component without categories
    (https://github.com/PyCalendar/icalendar/issues/1722), and it ends up
    stored next to the real CATEGORIES line.  Drop it.  This is a
    temporary workaround until the upstream bug is fixed.

    8) A VTIMEZONE must hold at least one STANDARD or DAYLIGHT
    observance (RFC 5545 section 3.6.5), but OneCalendar writes one
    with only a TZID, and vobject fails on the whole object
    (https://github.com/python-caldav/caldav/issues/831, upstream fix
    proposed in https://github.com/py-vobject/vobject/pull/150).  Drop
    it; the TZID is then resolved by name.

    9) Bedework 5 stores every ATTENDEE of an event twice.  An exact
    copy of an ATTENDEE line in the same component is dropped; a line
    that differs, if only in a parameter, is kept.

    All logic here is done with on the ical string, and not on
    icalendar objects.  There are two reasons for it, originally
    optimization (not having to parse the icalendar data and create an
    object, if it's to be tossed away again shortly afterwards), but
    also because broken icalendar data may cause the instantiation of
    an icalendar object to break.

    TODO: this should probably be moved out from the library.
    """
    event = to_normal_str(event)
    if not event.endswith("\n"):
        event = event + "\n"

    ## TODO: add ^ before COMPLETED and CREATED?
    ## 1) Add an arbitrary time if completed is given as date
    fixed = re.sub(r"COMPLETED(?:;VALUE=DATE)?:(\d+)(?=\s)", r"COMPLETED:\g<1>T120000Z", event)

    ## 2) CREATED timestamps prior to epoch does not make sense,
    ## change from year 0001 to epoch.
    fixed = re.sub("CREATED:00001231T000000Z", "CREATED:19700101T000000Z", fixed)
    ## 3) Unescape quotes.  The lookbehind (here and in 4 below) makes matching
    ## start only where a run starts; without it re.sub is quadratic on a
    ## long run, see GHSA-5h4q-xm57-3mh5.
    fixed = re.sub(r"(?<!\\)\\+(['\"])", r"\1", fixed)

    ## 4) trailing whitespace probably never makes sense -- but only on a
    ## line that is not continued by a folded line.  RFC 5545 3.1 folds
    ## blind at 75 octets, so the fold may land right after a space that is
    ## part of the value; stripping it would join two words together.  The
    ## negative lookahead is what keeps that whitespace alone.
    fixed = re.sub(r"(?<![ \t])[ \t]+$(?!\n[ \t])", "", fixed, flags=re.MULTILINE)

    ## 7) drop empty CATEGORIES lines (not followed by a folded continuation).
    ## Temporary workaround for https://github.com/PyCalendar/icalendar/issues/1722
    fixed = re.sub(r"^CATEGORIES(?:;[^:\n]*)?:\r?\n(?![ \t])", "", fixed, flags=re.MULTILINE)

    ## 8) drop a VTIMEZONE without STANDARD or DAYLIGHT.  Stopping at any
    ## BEGIN: line keeps an observance in, and keeps the scan linear.
    fixed = re.sub(
        r"^BEGIN:VTIMEZONE\r?\n(?:(?!BEGIN:)[^\n]*\n)*?END:VTIMEZONE\r?\n",
        "",
        fixed,
        flags=re.MULTILINE | re.IGNORECASE,
    )

    ## 6) add DTSTAMP if not given
    ## (corner case that DTSTAMP is given in one but not all the recurrences is ignored)
    if "\nDTSTAMP:" not in fixed:
        if "\nEND" not in fixed:
            logging.getLogger(__name__).warning(
                "vcal.fix(): truncated iCalendar data (no END: line) — skipping DTSTAMP fixup"
            )
            return fixed
        dtstamp = datetime.datetime.now(tz=datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        fixed = re.sub("(\nEND:(VTODO|VEVENT|VJOURNAL))", f"\nDTSTAMP:{dtstamp}\\1", fixed)

    ## 3 fix duplicated DTSTAMP ... and ...
    ## 5 prepare to remove DURATION or DTEND/DUE if both DURATION and
    ## DTEND/DUE is set.
    ## remove duplication of DTSTAMP
    fixed2 = "\n".join(filter(LineFilterDiscardingDuplicates(), fixed.strip().split("\n"))) + "\n"
    ## 9 drop an exact copy of an ATTENDEE line
    fixed2 = _drop_duplicate_attendees(fixed2)

    if fixed2 != event:
        ## This obscure code will ensure efficient rate-limiting of the error
        ## logging. The "remove_bit" lambda will return 0 only for powers of
        ## two (2, 4, 8, 16, 32, 64, etc).
        global fixup_error_loggings
        fixup_error_loggings += 1

        def is_power_of_two(n):
            return not (n & (n - 1))

        logger = logging.getLogger("caldav")
        if is_power_of_two(fixup_error_loggings):
            log = logger.warning
        else:
            log = logger.debug

        log_message = [
            "Ical data was modified to avoid compatibility issues",
            "(The icalendar data breaks the standard or has a known flaw)",
            "This is probably harmless, particularly if not editing events or tasks",
            f"(error count: {fixup_error_loggings} - this error is ratelimited)",
        ]

        try:
            import difflib

            diff = list(difflib.unified_diff(event.split("\n"), fixed2.split("\n"), lineterm=""))
        except Exception:
            diff = ["Original: ", event, "Modified: ", fixed2]

        log("\n".join(log_message + diff))

    return fixed2


def _drop_duplicate_attendees(text):
    """Bedework 5 stores every ATTENDEE of an event twice.  An attendee is
    one calendar user, so a line that is an exact copy of another in the
    same component carries nothing; one that differs, if only in a
    parameter, is kept.  Folded lines are compared as a whole."""
    lines = text.split("\n")
    out = []
    seen = [set()]
    i = 0
    while i < len(lines):
        j = i + 1
        while j < len(lines) and lines[j][:1] in (" ", "\t"):
            j += 1
        logical = lines[i:j]
        first = logical[0]
        if first.startswith("BEGIN:"):
            seen.append(set())
        elif first.startswith("END:") and len(seen) > 1:
            seen.pop()
        elif first.startswith(("ATTENDEE;", "ATTENDEE:")):
            key = "".join(line[1:] if k else line for k, line in enumerate(logical))
            if key in seen[-1]:
                i = j
                continue
            seen[-1].add(key)
        out.extend(logical)
        i = j
    return "\n".join(out)


class LineFilterDiscardingDuplicates:
    """Needs to be a class because it keeps track of whether a certain
    group of date line was already encountered within a vobject.
    This must be called line by line in order on the complete text, at
    least comprising the complete vobject.
    """

    def __init__(self) -> None:
        self.stamped = 0
        self.ended = 0

    def __call__(self, line):
        if line.startswith("BEGIN:V"):
            self.stamped = 0
            self.ended = 0

        elif re.match("(DURATION|DTEND|DUE)[:;]", line):
            if self.ended:
                return False
            self.ended += 1

        elif re.match("DTSTAMP[:;]", line):
            if self.stamped:
                return False
            self.stamped += 1

        return True


## sorry for being english-language-euro-centric ... fits rather perfectly as default language for me :-)
def create_ical(
    ical_fragment=None, objtype=None, language="en_DK", *, add_vtimezones=True, **props
):
    """Creates some icalendar based on properties given as parameters.
    It basically creates an icalendar object with all the boilerplate,
    some sensible defaults, the properties given and returns it as a
    string.  Unless add_vtimezones is False, a VTIMEZONE is added for
    every known TZID that has none.
    """
    ical_fragment = to_normal_str(ical_fragment)
    if "class_" in props:
        props["class"] = props.pop("class_")
    ## A fragment may hold subcomponents (VALARM) of the object to be created,
    ## only a VCALENDAR or a top-level component means the object is given
    if not ical_fragment or not re.search(
        r"^BEGIN:V(CALENDAR|EVENT|TODO|JOURNAL|FREEBUSY|AVAILABILITY)\b",
        ical_fragment,
        re.MULTILINE,
    ):
        my_instance = icalendar.Calendar()
        if objtype is None:
            objtype = "VEVENT"
        try:
            component = icalendar.cal.component_factory[objtype]()
        except TypeError:
            component = icalendar.cal.component_factory.ComponentFactory()[objtype]()
        my_instance.add_component(component)
        ## STATUS should default to NEEDS-ACTION for tasks, if it's not set
        ## (otherwise we cannot easily add a task to a davical calendar and
        ## then find it again - ref https://gitlab.com/davical-project/davical/-/issues/281
        if (
            not props.get("status")
            and "\nSTATUS:" not in (ical_fragment or "")
            and objtype == "VTODO"
        ):
            props["status"] = "NEEDS-ACTION"

    else:
        if not ical_fragment.strip().startswith("BEGIN:VCALENDAR"):
            ical_fragment = (
                "BEGIN:VCALENDAR\n" + to_normal_str(ical_fragment.strip()) + "\nEND:VCALENDAR\n"
            )
        my_instance = icalendar.Calendar.from_ical(ical_fragment)
        component = _main_component(my_instance)
        ical_fragment = None

    ## Populate with mandatory fields, if missing
    if not my_instance.get("prodid"):
        my_instance.add("prodid", "-//python-caldav//caldav//" + language)
    if not my_instance.get("version"):
        my_instance.add("version", "2.0")
    if not component.get("dtstamp") and not props.get("dtstamp"):
        component.add("dtstamp", datetime.datetime.now(tz=datetime.timezone.utc))
    if not component.get("uid") and not props.get("uid"):
        component.add("uid", uuid.uuid4())

    alarm = {}
    for prop in props:
        if props[prop] is not None:
            if isinstance(props[prop], datetime.datetime) and not props[prop].tzinfo:
                ## We need to have a timezone!  Assume UTC.
                props[prop] = props[prop].astimezone(datetime.timezone.utc)
            if prop in ("child", "parent"):
                for value in props[prop]:
                    component.add(
                        "related-to",
                        str(value),
                        parameters={"reltype": prop.upper()},
                        encode=True,
                    )
            elif prop.startswith("alarm_"):
                alarm[prop[6:]] = props[prop]
            else:
                # Remove existing property to avoid duplicates when
                # overriding values from an ical_fragment
                component.pop(prop, None)
                component.add(prop, props[prop])
    if alarm:
        add_alarm(my_instance, alarm)
    if add_vtimezones:
        _add_vtimezones(my_instance)
    ret = to_normal_str(my_instance.to_ical())
    if ical_fragment and ical_fragment.strip():
        ret = re.sub(
            "^(END:V(?:EVENT|TODO|JOURNAL))",
            ical_fragment.strip() + "\n\\1",
            ret,
            flags=re.MULTILINE,
            count=1,
        )
    return ret


def _add_vtimezones(ical: icalendar.Calendar) -> None:
    missing = ical.get_used_tzids() - {"UTC"} - {tz.get("TZID") for tz in ical.timezones}
    if not missing:
        return
    ## vobject keeps the last offset after the last RDATE, icalendar stops at 2038
    ## and starts at 1970, so stretch the range to every date in the object.
    ## Stop after 2200: one RDATE per transition, and 9999 is often used for "no end"
    years = list(_years(ical))
    first_date = datetime.date(min([1970, *years]), 1, 1)
    last_date = datetime.date(min(max([2099, *years]), 2200) + 1, 1, 1)
    for tzid in sorted(missing):
        try:
            vtimezone = icalendar.Timezone.from_tzid(
                tzid, first_date=first_date, last_date=last_date
            )
        except (ValueError, OSError):
            continue
        for observance in vtimezone.subcomponents:
            rdates = observance.pop("RDATE", [])
            ## vobject 0.9.9 only reads the first value of an RDATE list in a VTIMEZONE
            for rdate in rdates if isinstance(rdates, list) else [rdates]:
                for value in rdate.dts:
                    observance.add("RDATE", value.dt)
        ## at the end, so subcomponents[0] stays the event as the docs use it
        ical.add_component(vtimezone)


def _years(ical: icalendar.Calendar) -> Iterator[int]:
    """The year of every date and date-time value in the calendar."""
    for component in ical.walk():
        for value in component.values():
            for item in value if isinstance(value, list) else [value]:
                ## RDATE and EXDATE hold a list of values in .dts
                for prop in item.dts if hasattr(item, "dts") else [item]:
                    dt = getattr(prop, "dt", None)
                    if isinstance(dt, datetime.date):
                        yield dt.year


def _main_component(ical):
    """The event, task or journal of a calendar: its first subcomponent
    that is not a VTIMEZONE (the first one, if all of them are)"""
    return next(
        (c for c in ical.subcomponents if c.name != "VTIMEZONE"),
        ical.subcomponents[0],
    )


def add_alarm(ical, alarm):
    ia = icalendar.Alarm()
    for prop in alarm:
        ia.add(prop, alarm[prop])
    _main_component(ical).add_component(ia)
    return ical
