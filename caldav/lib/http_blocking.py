"""One-off blocking HTTP requests, with whichever library is installed.

A few requests are made outside the DAV clients: the RFC 6764 ``.well-known``
lookup in :mod:`caldav.discovery`, and the readiness probes of the test servers
in :mod:`caldav.testing`.  They are blocking even when the caller is async, and
they only need a status code and a header or two, so any library will do.

The sync library (:mod:`caldav.lib.http_sync`) is used when there is one.  An
async-only install - an httpx-family library, neither niquests nor requests -
uses the async client's library instead: its module-level ``request`` is
blocking.  Ref https://github.com/python-caldav/caldav/issues/860
"""

import logging
from typing import Any

log = logging.getLogger(__name__)


def require_library() -> None:
    """Fail now, with the explanatory message, if no HTTP library is installed.

    For callers that would otherwise only find out at their first request -
    or never, if they swallow its errors.

    :raises ImportError: if neither a sync nor an async library is installed.
    """
    try:
        from caldav.lib.http_sync import requests  # noqa: F401
    except ImportError:
        from caldav.async_davclient import httpx  # noqa: F401


def request(
    method: str,
    url: str,
    *,
    timeout: float,
    headers: dict[str, str] | None = None,
    data: bytes | None = None,
    verify: bool = True,
    follow_redirects: bool = True,
) -> Any:
    """Send one request; return the response, or ``None`` if it failed.

    "Failed" means the request did not get an HTTP response at all (refused
    connection, timeout, invalid URL); an error status is still a response.

    :raises ImportError: if no HTTP library is installed at all.
    """
    try:
        from caldav.lib.http_sync import requests
    except ImportError:
        ## Raises an ImportError of its own if there is no async library either.
        from caldav.async_davclient import httpx

        try:
            return httpx.request(
                method,
                url,
                headers=headers,
                content=data,
                timeout=timeout,
                verify=verify,
                follow_redirects=follow_redirects,
            )
        except (httpx.HTTPError, httpx.InvalidURL) as e:
            log.debug(f"{method} {url} failed: {e}")
            return None

    try:
        return requests.request(
            method,
            url,
            headers=headers,
            data=data,
            timeout=timeout,
            verify=verify,
            allow_redirects=follow_redirects,
        )
    except requests.exceptions.RequestException as e:
        log.debug(f"{method} {url} failed: {e}")
        return None
