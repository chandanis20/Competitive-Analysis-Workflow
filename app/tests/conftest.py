"""Shared test setup.

The rate limiter keeps its counters in process memory keyed by client address,
and every test in the suite arrives as the same "testclient" host. Without this
the limits leak across tests: a file that registers eleven customers sees the
eleventh fail with 429, and the failure surfaces in whichever test happens to
be eleventh rather than in whatever actually broke. Resetting per test keeps
each one independent while leaving the limits themselves real and tested --
see test_auth_flow for the test that asserts the limiter still bites.
"""
import pytest


@pytest.fixture(autouse=True)
def reset_rate_limiter():
    from app.middleware.rate_limit import limiter

    limiter.reset()
    yield
    limiter.reset()
