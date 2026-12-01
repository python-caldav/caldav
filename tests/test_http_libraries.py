"""Tests for the error raised when no HTTP library is installed.

caldav needs an HTTP library, but which one is up to the user - see
``docs/source/http-libraries.rst``.  From v3.3.0 the dependency may be absent
from a plain ``pip install caldav``, so the failure has to explain itself
rather than surfacing as ``No module named 'requests'``.
"""

import ast
import importlib.util
import pathlib
import subprocess
import sys
import textwrap

import pytest

from caldav.lib.http_libraries import (
    ASYNC_CANDIDATES,
    ASYNC_HTTPX_CANDIDATES,
    DOCS_URL,
    SYNC_CANDIDATES,
    no_http_library_error,
    required_library_error,
)


def _any_installed(names: tuple[str, ...]) -> bool:
    return any(importlib.util.find_spec(name) for name in names)


## The tests below that import a real client need a library to be there.  CI
## has a job with none installed at all, where they skip and the rest of this
## file - the part about the missing-library message - does the work.
needs_sync_library = pytest.mark.skipif(
    not _any_installed(SYNC_CANDIDATES), reason="no sync HTTP library installed"
)
needs_async_library = pytest.mark.skipif(
    not _any_installed(ASYNC_CANDIDATES), reason="no async HTTP library installed"
)
needs_an_httpx = pytest.mark.skipif(
    not _any_installed(ASYNC_HTTPX_CANDIDATES), reason="no httpx-family library installed"
)

## Modules that reach the HTTP-library import on their own, so the message has
## to come out of their own import.  caldav.jmap.* is deliberately absent:
## since caldav/jmap became a thin wrapper around the standalone
## calendaring-jmap package, its HTTP-library selection is calendaring-jmap's
## own concern, not caldav's.
SYNC_MODULES = [
    "caldav.davclient",
    "caldav.requests",
]

_BLOCK_AND_IMPORT = textwrap.dedent(
    """
    import sys

    class Blocker:
        def __init__(self, names):
            self.names = names

        def find_spec(self, fullname, path=None, target=None):
            if fullname.split(".")[0] in self.names:
                raise ImportError("blocked by the test: " + fullname)
            return None

    sys.meta_path.insert(0, Blocker({names!r}))
    try:
        import {module}
    except ImportError as e:
        print(str(e))
        sys.exit(0)
    sys.exit("expected an ImportError from {module}")
    """
)


def _import_with_libraries_blocked(module: str, names: tuple[str, ...]) -> str:
    """Import `module` in a subprocess with `names` unimportable, return the error."""
    result = subprocess.run(
        [sys.executable, "-c", _BLOCK_AND_IMPORT.format(module=module, names=set(names))],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr or result.stdout
    return result.stdout


class TestNoHTTPLibraryMessage:
    """The message itself - it has one job, so it is spelled out here."""

    @pytest.mark.parametrize("candidates", [SYNC_CANDIDATES, ASYNC_CANDIDATES])
    def test_names_every_candidate(self, candidates: tuple[str, ...]) -> None:
        message = no_http_library_error(candidates)
        for name in candidates:
            assert name in message

    def test_recommends_niquests(self) -> None:
        assert "pip install niquests" in no_http_library_error(SYNC_CANDIDATES)

    def test_points_at_the_extra(self) -> None:
        """The whole point: tell a downstream packager how to declare it."""
        assert "caldav[niquests]" in no_http_library_error(SYNC_CANDIDATES)

    def test_links_the_documentation(self) -> None:
        assert DOCS_URL in no_http_library_error(SYNC_CANDIDATES)

    def test_says_which_mode(self) -> None:
        assert "async" in no_http_library_error(ASYNC_CANDIDATES, mode="async")


class TestImportWithoutAnyHTTPLibrary:
    """The real import paths, with the libraries genuinely unavailable."""

    @pytest.mark.parametrize("module", SYNC_MODULES)
    def test_sync_module_explains_itself(self, module: str) -> None:
        message = _import_with_libraries_blocked(module, SYNC_CANDIDATES)
        assert "caldav[niquests]" in message
        assert DOCS_URL in message
        assert "No module named" not in message

    def test_async_module_explains_itself(self) -> None:
        message = _import_with_libraries_blocked("caldav.async_davclient", ASYNC_CANDIDATES)
        assert "caldav[niquests]" in message
        assert DOCS_URL in message

    def test_testing_module_explains_itself(self) -> None:
        """caldav.testing works with either kind of library, so it fails only
        when there is none at all - at import, rather than as a test server
        that never answers its readiness probe."""
        message = _import_with_libraries_blocked(
            "caldav.testing", SYNC_CANDIDATES + ASYNC_HTTPX_CANDIDATES
        )
        assert "caldav[niquests]" in message
        assert DOCS_URL in message


class TestOnlyOneModuleImportsTheHTTPLibrary:
    """The HTTP library is imported in one place, by design.

    Before this was enforced, six modules carried their own copy of the
    "niquests, or else requests" try/except - and every one of them had to be
    found and fixed when the "no HTTP library at all" case appeared.
    """

    ## async_davclient owns the httpx-family selection (a different set of
    ## libraries and a different fallback order), so it imports its own.
    ALLOWED = {
        "caldav/lib/http_sync.py",
        "caldav/async_davclient.py",
    }
    HTTP_LIBRARIES = {"niquests", "requests", "httpx", "httpx2", "httpxyz"}

    def _direct_importers(self) -> dict[str, set[str]]:
        """Map source file -> HTTP libraries it imports by name."""
        root = pathlib.Path(__file__).parent.parent
        found: dict[str, set[str]] = {}
        for path in sorted((root / "caldav").rglob("*.py")):
            ## Not a module: e.g. Emacs' .#foo.py lock, a dangling symlink.
            if path.name.startswith("."):
                continue
            rel = path.relative_to(root).as_posix()
            tree = ast.parse(path.read_text(), filename=rel)
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    names = {alias.name.split(".")[0] for alias in node.names}
                elif isinstance(node, ast.ImportFrom):
                    ## A relative import cannot name a third-party library.
                    names = {node.module.split(".")[0]} if node.module and not node.level else set()
                else:
                    continue
                hits = names & self.HTTP_LIBRARIES
                if hits:
                    found.setdefault(rel, set()).update(hits)
        return found

    def test_no_module_outside_the_allowlist_imports_one(self) -> None:
        offenders = {
            path: sorted(libs)
            for path, libs in self._direct_importers().items()
            if path not in self.ALLOWED
        }
        assert not offenders, (
            "these modules import an HTTP library directly; import the symbols "
            f"from caldav.lib.http_sync instead: {offenders}"
        )

    def test_the_allowlisted_modules_really_do_import_one(self) -> None:
        """Guard against the allowlist going stale."""
        importers = self._direct_importers()
        for path in self.ALLOWED:
            assert path in importers, f"{path} no longer imports an HTTP library"


class TestSharedCandidateLists:
    """The point of the shared lists is that there is one copy."""

    @needs_async_library
    def test_async_davclient_uses_the_shared_httpx_list(self) -> None:
        """A literal re-spelled here and in http_libraries drifts silently - and
        the tests below take their blocklist from the shared copy, so a drift
        would make them block the wrong libraries."""
        from caldav.async_davclient import _ASYNC_HTTPX_CANDIDATES

        assert _ASYNC_HTTPX_CANDIDATES is ASYNC_HTTPX_CANDIDATES

    def test_async_candidates_is_niquests_then_the_httpx_family(self) -> None:
        """Pins the literal, which now lives in exactly one place."""
        assert ASYNC_CANDIDATES == ("niquests", "httpx2", "httpxyz", "httpx")


class TestRequiredLibraryMessage:
    """A library that has no fallback needs different wording from "none of
    them is installed" - the sync stack may well be running on requests.

    The helper has no caller in caldav today; its last one was
    require_async_session(), removed when JMAP moved out into
    calendaring-jmap.  It is kept because the condition it describes recurs
    whenever a component is built on one library, and the example below is
    written as a hypothetical rather than naming something that no longer
    exists."""

    def test_names_the_required_library(self) -> None:
        message = required_library_error("niquests", "some niquests-only component")
        assert "niquests" in message
        assert "some niquests-only component" in message

    def test_does_not_claim_nothing_is_installed(self) -> None:
        message = required_library_error("niquests", "some niquests-only component")
        assert "none of the supported" not in message

    def test_still_points_at_the_extra_and_the_docs(self) -> None:
        message = required_library_error("niquests", "some niquests-only component")
        assert "caldav[niquests]" in message
        assert DOCS_URL in message


@needs_an_httpx
class TestAsyncOnlyInstall:
    """niquests gone, an httpx present, requests gone - the shape an async-only
    consumer gets once caldav stops depending on niquests."""

    def test_importing_the_async_client_works(self) -> None:
        code = textwrap.dedent(
            """
            import sys

            class Blocker:
                def find_spec(self, fullname, path=None, target=None):
                    if fullname.split(".")[0] in ("niquests", "requests"):
                        raise ImportError("blocked by the test: " + fullname)
                    return None

            sys.meta_path.insert(0, Blocker())
            import caldav.async_davclient as a
            assert a._USE_HTTPX, "expected the httpx family to be selected"
            print("ok")
            """
        )
        result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
        assert result.returncode == 0, (
            "an httpx-only install must not need the sync HTTP library:\n"
            + (result.stderr or result.stdout)
        )

    def test_constructing_a_client_works(self) -> None:
        ## https://github.com/python-caldav/caldav/issues/794
        code = textwrap.dedent(
            """
            import sys

            class Blocker:
                def find_spec(self, fullname, path=None, target=None):
                    if fullname.split(".")[0] in ("niquests", "requests"):
                        raise ImportError("blocked by the test: " + fullname)
                    return None

            sys.meta_path.insert(0, Blocker())
            from caldav.async_davclient import AsyncDAVClient
            client = AsyncDAVClient(url="https://caldav.example.com/dav/")
            assert str(client.url) == "https://caldav.example.com/dav/"
            ## A bare domain goes through RFC 6764 discovery; stub it out
            ## here, so the test stays off the network.
            import caldav.discovery
            def no_discovery(**kwargs):
                raise caldav.discovery.DiscoveryError("no discovery in unit tests")
            caldav.discovery.discover_caldav = no_discovery
            client = AsyncDAVClient(url="caldav.example.com")
            assert "caldav.example.com" in str(client.url)
            print("ok")
            """
        )
        result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
        assert result.returncode == 0, (
            "an httpx-only install must be able to create a client:\n"
            + (result.stderr or result.stdout)
        )

    def test_well_known_discovery_works(self) -> None:
        ## https://github.com/python-caldav/caldav/issues/860
        code = textwrap.dedent(
            """
            import sys

            class Blocker:
                def find_spec(self, fullname, path=None, target=None):
                    if fullname.split(".")[0] in ("niquests", "requests"):
                        raise ImportError("blocked by the test: " + fullname)
                    return None

            sys.meta_path.insert(0, Blocker())
            import caldav.async_davclient
            from caldav.discovery import _well_known_lookup

            calls = []

            class Redirect:
                status_code = 301
                headers = {"Location": "https://dav.example.com/caldav/"}

            def fake_request(method, url, **kwargs):
                calls.append((method, url, kwargs))
                return Redirect()

            caldav.async_davclient.httpx.request = fake_request
            info = _well_known_lookup("example.com", "caldav")
            assert calls, "the httpx-family library was not used"
            method, url, kwargs = calls[0]
            assert method == "GET", method
            assert url == "https://example.com/.well-known/caldav", url
            assert kwargs.get("follow_redirects") is False, kwargs
            assert kwargs.get("verify") is True, kwargs
            assert kwargs.get("timeout") == 10, kwargs
            assert info is not None and info.url == "https://dav.example.com/caldav/", info
            print("ok")
            """
        )
        result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
        assert result.returncode == 0, (
            "an httpx-only install must be able to do well-known discovery:\n"
            + (result.stderr or result.stdout)
        )

    def test_well_known_discovery_survives_a_connection_error(self) -> None:
        code = textwrap.dedent(
            """
            import sys

            class Blocker:
                def find_spec(self, fullname, path=None, target=None):
                    if fullname.split(".")[0] in ("niquests", "requests"):
                        raise ImportError("blocked by the test: " + fullname)
                    return None

            sys.meta_path.insert(0, Blocker())
            import caldav.async_davclient
            from caldav.discovery import _well_known_lookup

            httpx = caldav.async_davclient.httpx
            for error in (httpx.ConnectError("refused"), httpx.InvalidURL("bad")):
                def failing_request(method, url, error=error, **kwargs):
                    raise error

                httpx.request = failing_request
                assert _well_known_lookup("example.com", "caldav") is None, error
            print("ok")
            """
        )
        result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
        assert result.returncode == 0, (
            "a failed well-known request must mean no result, not an exception:\n"
            + (result.stderr or result.stdout)
        )

    def test_blocking_request_works(self) -> None:
        """The one-off requests outside the clients (RFC 6764 discovery, the
        test servers' readiness probes) fall back to the httpx family."""
        code = textwrap.dedent(
            """
            import sys

            class Blocker:
                def find_spec(self, fullname, path=None, target=None):
                    if fullname.split(".")[0] in ("niquests", "requests"):
                        raise ImportError("blocked by the test: " + fullname)
                    return None

            sys.meta_path.insert(0, Blocker())
            import socket
            import threading
            from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

            from caldav.lib.http_blocking import request

            class Handler(BaseHTTPRequestHandler):
                def do_PROPFIND(self):
                    body = self.rfile.read(int(self.headers["Content-Length"]))
                    assert body == b"<propfind/>", body
                    assert self.headers["Depth"] == "0", self.headers
                    self.send_response(207)
                    self.send_header("Content-Length", "0")
                    self.end_headers()

                def log_message(self, *args):
                    pass

            server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            url = "http://127.0.0.1:%d/" % server.server_port
            response = request(
                "PROPFIND", url, headers={"Depth": "0"}, data=b"<propfind/>", timeout=5
            )
            assert response is not None and response.status_code == 207, response
            server.shutdown()

            with socket.socket() as s:
                s.bind(("127.0.0.1", 0))
                closed = s.getsockname()[1]
            assert request("GET", "http://127.0.0.1:%d/" % closed, timeout=5) is None
            print("ok")
            """
        )
        result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
        assert result.returncode == 0, (
            "an httpx-only install must be able to do a blocking request:\n"
            + (result.stderr or result.stdout)
        )

    def test_async_tests_import(self) -> None:
        """CI runs the async tests on an httpx-only install, so neither the
        test support code nor the async test modules may need the sync
        library just to be imported."""
        code = textwrap.dedent(
            """
            import sys

            class Blocker:
                def find_spec(self, fullname, path=None, target=None):
                    if fullname.split(".")[0] in ("niquests", "requests"):
                        raise ImportError("blocked by the test: " + fullname)
                    return None

            sys.meta_path.insert(0, Blocker())
            import caldav.testing
            import caldav.testing.docker
            import caldav.testing.helpers
            import tests.test_async_davclient
            import tests.test_async_integration
            print("ok")
            """
        )
        root = pathlib.Path(__file__).parent.parent
        result = subprocess.run(
            [sys.executable, "-c", code], capture_output=True, text=True, cwd=root
        )
        assert result.returncode == 0, (
            "the async tests must import without a sync HTTP library:\n"
            + (result.stderr or result.stdout)
        )


@needs_sync_library
class TestBackwardCompatibleReExports:
    """``caldav.davclient`` used to do the HTTP-library import itself, so a few
    of the library's own names have been reachable from it for years.  The
    import moved to :mod:`caldav.lib.http_sync` in v3.3.0 and the names stayed
    behind as re-exports; nothing in the library uses them, which is exactly
    why they need a test - an unused-import sweep would otherwise delete them
    and silently break whoever imports them.

    ``_USE_NIQUESTS`` and ``_USE_REQUESTS`` were re-exported here too, until
    the code-quality bot pointed out that a private name nobody reads is just
    dead weight; they are only ever read as
    :data:`caldav.lib.http_sync.USE_NIQUESTS` now."""

    def test_connkeys_resolves(self) -> None:
        """Read by tests/test_caldav.py, which imports it from here."""
        from caldav.config import CONNKEYS as SharedCONNKEYS
        from caldav.davclient import CONNKEYS

        assert CONNKEYS is SharedCONNKEYS

    def test_response_resolves(self) -> None:
        """Importable from davclient since 2023 and shipped in v3.0 and v3.2;
        no consumer at all, kept so that removing it is a decision someone
        makes rather than an accident."""
        from caldav.davclient import Response
        from caldav.lib.http_sync import Response as SharedResponse

        assert Response is SharedResponse


@needs_sync_library
class TestBlockingRequestWithSyncLibrary:
    """http_blocking.request() on niquests or requests.  The httpx-family
    path is covered in TestAsyncOnlyInstall."""

    def test_passes_the_redirect_policy_on(self) -> None:
        ## RFC 6764 discovery must see the redirect itself, not follow it:
        ## its TLS-downgrade and same-domain checks look at the Location.
        from unittest import mock

        from caldav.lib import http_blocking

        with mock.patch("caldav.lib.http_sync.requests.request") as request:
            http_blocking.request(
                "GET", "https://example.com/", timeout=3, verify=False, follow_redirects=False
            )
        kwargs = request.call_args.kwargs
        assert kwargs["allow_redirects"] is False
        assert kwargs["verify"] is False
        assert kwargs["timeout"] == 3

    def test_transport_error_means_none(self) -> None:
        from unittest import mock

        from caldav.lib import http_blocking
        from caldav.lib.http_sync import requests

        error = requests.exceptions.ConnectionError("refused")
        with mock.patch("caldav.lib.http_sync.requests.request", side_effect=error):
            assert http_blocking.request("GET", "https://example.com/", timeout=3) is None


_SYNC_WITHOUT_ASYNC = textwrap.dedent(
    """
    import sys

    class Blocker:
        def find_spec(self, fullname, path=None, target=None):
            if fullname.split(".")[0] in {names!r}:
                raise ImportError("blocked by the test: " + fullname)
            return None

    sys.meta_path.insert(0, Blocker())
    from caldav import DAVClient
    from caldav.collection import Calendar

    client = DAVClient(url="http://cal.example.com/")
    calendar = Calendar(client=client, url="http://cal.example.com/cal/")
    assert calendar.is_async_client is False
    """
)


@pytest.mark.skipif(not importlib.util.find_spec("requests"), reason="requests not installed")
def test_sync_client_works_without_an_async_library() -> None:
    """A requests-only install must not trip over the async client's import."""
    result = subprocess.run(
        [sys.executable, "-c", _SYNC_WITHOUT_ASYNC.format(names=set(ASYNC_CANDIDATES))],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr or result.stdout
