"""Bad connector tokens are throttled per client, before the token lookup runs."""
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

import gcrm.mcp.remote as remote
from gcrm.api.main import app
from gcrm.api.rate_limit import FixedWindowRateLimiter

client = TestClient(app)
LIVE = {"token_id": 7, "user_id": 1, "workspace_id": 1}


@pytest.fixture(autouse=True)
def fresh_limiters(monkeypatch):
    monkeypatch.setattr(remote, "_auth_failures", FixedWindowRateLimiter(max_attempts=3, window_seconds=60))
    monkeypatch.setattr(remote, "_limiter", FixedWindowRateLimiter(max_attempts=120, window_seconds=60))


def _call(token: str):
    return client.post("/mcp/", headers={"Authorization": f"Bearer {token}"}, content="{}")


def test_repeated_bad_tokens_get_429_and_skip_the_lookup():
    with patch("gcrm.mcp.remote.verify_token", return_value=None) as lookup:
        codes = [_call("engcrm_wrong").status_code for _ in range(4)]
    assert codes == [401, 401, 401, 429]
    assert lookup.call_count == 3  # the fourth attempt never reached the database


def test_a_locked_out_client_cannot_get_in_even_with_a_valid_token():
    """Otherwise a lockout would only hide the answer, not stop the guessing."""
    with patch("gcrm.mcp.remote.verify_token", return_value=None):
        for _ in range(3):
            _call("engcrm_wrong")
    with patch("gcrm.mcp.remote.verify_token", return_value=LIVE) as lookup:
        assert _call("engcrm_right").status_code == 429
    lookup.assert_not_called()


def test_a_missing_token_counts_as_a_failure():
    codes = [client.post("/mcp/", content="{}").status_code for _ in range(4)]
    assert codes == [401, 401, 401, 429]


def test_good_tokens_are_not_counted_as_failures():
    with patch("gcrm.mcp.remote.verify_token", return_value=LIVE):
        codes = [_call("engcrm_right").status_code for _ in range(5)]
    assert 401 not in codes and 429 not in codes


def test_blocked_reports_without_spending_an_attempt():
    limiter = FixedWindowRateLimiter(max_attempts=2, window_seconds=60)
    assert limiter.blocked("ip") is False
    limiter.allow("ip")
    limiter.allow("ip")
    assert limiter.blocked("ip") is True
    assert limiter.blocked("other") is False
