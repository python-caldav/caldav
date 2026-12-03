"""
Mocked PROPFIND responses shared by the sync and async unit tests of a
calendar-home-set holding several hrefs, ref
https://github.com/python-caldav/caldav/issues/888

Stalwart with WebDav.enableAssistedDiscovery off lists the user's own home
first, then one home per account sharing calendars with them.  RFC 4791
section 6.2.1 allows any number of hrefs in the property.
"""

from urllib.parse import urlparse

from caldav.lib.url import URL

MULTI_HOME_ROOT = "https://stalwart.example.com/dav/"
MULTI_HOME_PRINCIPAL_URL = "https://stalwart.example.com/dav/pal/bob%40example.org/"
MULTI_HOME_OWN_HOME_URL = "https://stalwart.example.com/dav/cal/bob%40example.org/"
MULTI_HOME_SHARED_HOME_URL = "https://stalwart.example.com/dav/cal/jane%40example.org/"

MULTI_HOME_SET_XML = """<multistatus xmlns="DAV:" xmlns:C="urn:ietf:params:xml:ns:caldav">
  <response>
    <href>/dav/pal/bob%40example.org/</href>
    <propstat>
      <prop><C:calendar-home-set><href>/dav/cal/bob%40example.org/</href><href>/dav/cal/jane%40example.org/</href></C:calendar-home-set></prop>
      <status>HTTP/1.1 200 OK</status>
    </propstat>
  </response>
</multistatus>"""


def _calendar_list_xml(owner: str) -> str:
    return f"""<multistatus xmlns="DAV:" xmlns:C="urn:ietf:params:xml:ns:caldav">
  <response>
    <href>/dav/cal/{owner}%40example.org/default/</href>
    <propstat>
      <prop><resourcetype><collection/><C:calendar/></resourcetype><displayname>{owner}</displayname></prop>
      <status>HTTP/1.1 200 OK</status>
    </propstat>
  </response>
</multistatus>"""


_RESPONSES = {
    urlparse(MULTI_HOME_PRINCIPAL_URL).path: MULTI_HOME_SET_XML,
    urlparse(MULTI_HOME_OWN_HOME_URL).path: _calendar_list_xml("bob"),
    urlparse(MULTI_HOME_SHARED_HOME_URL).path: _calendar_list_xml("jane"),
}

## What get_calendars() should return: every calendar under every home,
## the user's own first.  Compare with canonical(): whether the library
## spells the "@" as "%40" is not what these tests are about.
MULTI_HOME_EXPECTED_CALENDARS = [
    MULTI_HOME_OWN_HOME_URL + "default/",
    MULTI_HOME_SHARED_HOME_URL + "default/",
]

## The requests get_calendars() should send: the home-set, then each home once.
MULTI_HOME_EXPECTED_REQUESTS = [
    MULTI_HOME_PRINCIPAL_URL,
    MULTI_HOME_OWN_HOME_URL,
    MULTI_HOME_SHARED_HOME_URL,
]


def multi_home_propfind_xml(url) -> str:
    """The answer to a PROPFIND on url; an unknown url fails the test."""
    return _RESPONSES[urlparse(str(url)).path]


def canonical(urls) -> list[str]:
    """The URLs in canonical form, so "@" and "%40" compare equal."""
    return [str(URL.objectify(str(u)).canonical()) for u in urls]


## A home the server lists may still refuse or have lost its calendars: a
## sharing account deleted, or the share revoked.  get_calendars() should
## skip it and still return the user's own calendars.
MULTI_HOME_SHARED_HOME_FAILURES = [403, 404, 500]

## The own home listed twice, once with "@" and once with "%40": queried once.
MULTI_HOME_SET_DUPLICATE_XML = MULTI_HOME_SET_XML.replace(
    "<href>/dav/cal/jane%40example.org/</href>",
    "<href>/dav/cal/bob@example.org/</href><href>/dav/cal/jane%40example.org/</href>",
)


def multi_home_answer(
    url, shared_status: int = 207, duplicate_home: bool = False
) -> tuple[int, str]:
    """The status and body of a PROPFIND on url.

    shared_status other than 207 makes the shared home answer that, with an
    empty body; duplicate_home lists the own home twice in the home-set."""
    path = urlparse(str(url)).path
    if shared_status != 207 and path == urlparse(MULTI_HOME_SHARED_HOME_URL).path:
        return shared_status, ""
    if duplicate_home and path == urlparse(MULTI_HOME_PRINCIPAL_URL).path:
        return 207, MULTI_HOME_SET_DUPLICATE_XML
    return 207, multi_home_propfind_xml(url)
