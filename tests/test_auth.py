"""Authentication challenge parsing shared by synchronous and asynchronous clients."""

import pytest

from caldav.async_davclient import AsyncDAVClient
from caldav.davclient import DAVClient
from caldav.lib.auth import extract_auth_types, select_auth_type


@pytest.mark.parametrize(
    "header, expected",
    [
        # Existing client regressions, including issue #289 and trailing commas.
        ("Basic\n", {"basic"}),
        ("Basic", {"basic"}),
        ('Basic Realm=foo;charset="UTF-8"', {"basic"}),
        ("Basic,dIGEST Realm=foo", {"basic", "digest"}),
        ("Basic,", {"basic"}),
        ('Basic realm="x",', {"basic"}),
        ('Basic realm="Test"', {"basic"}),
        ('Basic realm="Test", Digest realm="Test"', {"basic", "digest"}),
        ('Bearer realm="x", error_description="expired, basic auth not accepted"', {"bearer"}),
        ('Digest realm="x", qop="auth,auth-int", nonce="abc"', {"digest"}),
        ('Digest realm="x", qop="auth,auth-int", Basic realm="fallback"', {"digest", "basic"}),
        ('Bearer realm="x", error = "invalid_token", scope="calendar"', {"bearer"}),
        ('Bearer realm="x", error_description="escaped \\"quote, Basic fake"', {"bearer"}),
        ('Negotiate YWJjZA==, Basic realm="x"', {"negotiate", "basic"}),
        ('Basic, dIGEST realm="test",', {"basic", "digest"}),
        ("", set()),
    ],
)
def test_extract_auth_challenges(header, expected):
    assert extract_auth_types(header) == expected


@pytest.mark.parametrize(
    "header, expected, selected",
    [
        ('Digest realm="x", stale', {"digest", "stale"}, "digest"),
        ("Basic realm='a, Digest'", {"basic", "digest'"}, "basic"),
        ("stale, Digest'", {"stale", "digest'"}, None),
    ],
)
def test_unknown_tokens_do_not_enable_auth(header, expected, selected):
    schemes = extract_auth_types(header)
    assert schemes == expected
    assert select_auth_type(schemes, has_username=True, has_password=True) == selected
    assert select_auth_type(schemes, has_username=False, has_password=True) is None


def test_sync_client_extract_auth_types():
    with DAVClient(url="https://caldav.example.com/dav/") as client:
        assert client.extract_auth_types('Digest realm="x", qop="auth,auth-int"') == {"digest"}


@pytest.mark.asyncio
async def test_async_client_extract_auth_types():
    async with AsyncDAVClient(url="https://caldav.example.com/dav/") as client:
        assert client.extract_auth_types('Digest realm="x", qop="auth,auth-int"') == {"digest"}


def test_bearer_description_does_not_enable_password_auth():
    schemes = extract_auth_types(
        'Bearer realm="x", error_description="expired, basic auth not accepted"'
    )
    assert select_auth_type(schemes, has_username=True, has_password=True) is None
    assert select_auth_type(schemes, has_username=False, has_password=True) == "bearer"
