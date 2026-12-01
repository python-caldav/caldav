`caldav.testing` no longer needs a sync HTTP library: the test servers' readiness probes fall back to the async client's httpx-family library, so the async tests can run on an async-only install.
