"""Tests for the auth rate limiter (logic + endpoint enforcement)."""
from unittest.mock import patch

from fastapi import Request
from fastapi.testclient import TestClient

import gcrm.api.main as main
from gcrm.api.rate_limit import FixedWindowRateLimiter, client_key
from gcrm.config import parse_trusted_proxies

client = TestClient(main.app)


def test_allows_up_to_limit_then_blocks():
    limiter = FixedWindowRateLimiter(max_attempts=3, window_seconds=60)
    assert [limiter.allow("ip") for _ in range(3)] == [True, True, True]
    assert limiter.allow("ip") is False


def test_separate_keys_have_independent_budgets():
    limiter = FixedWindowRateLimiter(max_attempts=1, window_seconds=60)
    assert limiter.allow("client-a") is True
    assert limiter.allow("client-b") is True
    assert limiter.allow("client-a") is False


def test_reset_clears_counts():
    limiter = FixedWindowRateLimiter(max_attempts=1, window_seconds=60)
    assert limiter.allow("ip") is True
    assert limiter.allow("ip") is False
    limiter.reset()
    assert limiter.allow("ip") is True


def _request_with_peer(peer: str, headers: list[tuple[bytes, bytes]] | None = None) -> Request:
    return Request({
        "type": "http",
        "method": "POST",
        "path": "/login",
        "headers": headers or [],
        "client": (peer, 12345),
    })


def test_untrusted_peer_cannot_supply_client_ip(monkeypatch):
    monkeypatch.setattr("gcrm.config.TRUSTED_PROXY_IPS", parse_trusted_proxies("127.0.0.1"))
    request = _request_with_peer("198.51.100.2", [(b"x-forwarded-for", b"203.0.113.9")])
    assert client_key(request) == "198.51.100.2"


def test_trusted_proxy_can_supply_client_ip(monkeypatch):
    monkeypatch.setattr("gcrm.config.TRUSTED_PROXY_IPS", parse_trusted_proxies("127.0.0.1"))
    request = _request_with_peer("127.0.0.1", [(b"x-forwarded-for", b"203.0.113.9")])
    assert client_key(request) == "203.0.113.9"


def test_the_client_cannot_choose_its_own_bucket_by_prepending_addresses(monkeypatch):
    """Apache appends the address it saw to whatever X-Forwarded-For the client sent, so the
    first entry is client-controlled and the last is the one the trusted proxy observed."""
    monkeypatch.setattr("gcrm.config.TRUSTED_PROXY_IPS", parse_trusted_proxies("127.0.0.1"))
    real = b"198.51.100.7"
    first = _request_with_peer("127.0.0.1", [(b"x-forwarded-for", b"1.1.1.1, " + real)])
    second = _request_with_peer("127.0.0.1", [(b"x-forwarded-for", b"2.2.2.2, 3.3.3.3, " + real)])
    assert client_key(first) == client_key(second) == "198.51.100.7"


def test_socket_peer_is_used_without_forwarding_header():
    assert client_key(_request_with_peer("198.51.100.2")) == "198.51.100.2"


def test_a_range_trusts_a_proxy_inside_it(monkeypatch):
    """Apache reaches the container through the Docker bridge gateway, whose address
    changes when the network is recreated; a range keeps trusting it."""
    monkeypatch.setattr("gcrm.config.TRUSTED_PROXY_IPS", parse_trusted_proxies("127.0.0.1,172.16.0.0/12"))
    request = _request_with_peer("172.23.0.1", [(b"x-forwarded-for", b"203.0.113.9")])
    assert client_key(request) == "203.0.113.9"


def test_a_range_does_not_trust_a_peer_outside_it(monkeypatch):
    monkeypatch.setattr("gcrm.config.TRUSTED_PROXY_IPS", parse_trusted_proxies("172.16.0.0/12"))
    request = _request_with_peer("192.0.2.5", [(b"x-forwarded-for", b"203.0.113.9")])
    assert client_key(request) == "192.0.2.5"


def test_parse_accepts_addresses_ranges_and_spaces():
    networks = parse_trusted_proxies(" 127.0.0.1 , ::1,172.16.0.0/12 ,, ")
    assert [str(n) for n in networks] == ["127.0.0.1/32", "::1/128", "172.16.0.0/12"]


def test_parse_skips_a_bad_entry_and_keeps_the_rest(caplog):
    networks = parse_trusted_proxies("127.0.0.1,not-an-address,10.0.0.0/8")
    assert [str(n) for n in networks] == ["127.0.0.1/32", "10.0.0.0/8"]
    assert "not-an-address" in caplog.text


def test_a_peer_that_is_not_an_address_is_never_trusted(monkeypatch):
    monkeypatch.setattr("gcrm.config.TRUSTED_PROXY_IPS", parse_trusted_proxies("0.0.0.0/0"))
    request = _request_with_peer("testclient", [(b"x-forwarded-for", b"203.0.113.9")])
    assert client_key(request) == "testclient"


def test_an_ipv4_mapped_ipv6_peer_matches_its_ipv4_range(monkeypatch):
    monkeypatch.setattr("gcrm.config.TRUSTED_PROXY_IPS", parse_trusted_proxies("172.16.0.0/12"))
    request = _request_with_peer("::ffff:172.23.0.1", [(b"x-forwarded-for", b"203.0.113.9")])
    assert client_key(request) == "203.0.113.9"


def test_token_endpoint_throttles_after_limit():
    # Patch out auth so the first attempts return 401 (no DB), then the limiter
    # kicks in with 429. The conftest fixture resets the limiter before this test.
    with patch("gcrm.api.routers.api_auth.get_user_by_email", return_value=None), \
         patch("gcrm.api.routers.api_auth.authenticate_login", return_value=None):
        codes = [
            client.post("/api/auth/token", json={"email": "a@b.com", "password": "x"}).status_code
            for _ in range(12)
        ]
    assert codes[:10] == [401] * 10
    assert codes[10] == 429 and codes[11] == 429
