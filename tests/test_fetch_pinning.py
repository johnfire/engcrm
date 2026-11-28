"""The fetcher connects to the address it checked (no second DNS lookup an attacker could
answer differently) and stops reading a body at a size cap."""
from unittest.mock import patch

import httpx
import pytest

from gcrm.tools import search

PUBLIC_IP = "93.184.216.34"


@pytest.fixture
def transport(monkeypatch):
    """Serve requests from a handler instead of the network; record what was sent."""
    sent = []

    def install(handler):
        def recording(request):
            sent.append(request)
            return handler(request)
        monkeypatch.setattr(search, "_client", lambda: httpx.Client(transport=httpx.MockTransport(recording),
                                                                    follow_redirects=False, timeout=10))
        return sent
    return install


def test_the_request_goes_to_the_checked_address_with_the_real_host_and_sni(transport):
    sent = transport(lambda request: httpx.Response(200, html="<p>Hello</p>"))
    with patch.object(search, "_public_address", return_value=PUBLIC_IP), \
         patch("gcrm.config.BRIGHTDATA_API_TOKEN", ""):
        assert search.fetch_page("https://public.example/about") == "Hello"
    request = sent[0]
    assert request.url.host == PUBLIC_IP
    assert request.headers["host"] == "public.example"
    assert request.extensions["sni_hostname"] == "public.example"
    assert request.url.path == "/about"


def test_dns_is_resolved_once_per_hop_and_the_answer_is_used(transport):
    """A rebinding DNS server answers public first and private second; the second
    answer must never be asked for."""
    sent = transport(lambda request: httpx.Response(200, html="<p>ok</p>"))
    with patch.object(search, "_public_address", side_effect=[PUBLIC_IP, "127.0.0.1"]) as resolve, \
         patch("gcrm.config.BRIGHTDATA_API_TOKEN", ""):
        search.fetch_html("http://public.example/")
    assert resolve.call_count == 1
    assert sent[0].url.host == PUBLIC_IP


def test_a_host_that_resolves_to_a_private_address_is_never_contacted(transport):
    sent = transport(lambda request: httpx.Response(200, html="<p>secret</p>"))
    with patch.object(search, "_public_address", return_value=None), \
         patch("gcrm.config.BRIGHTDATA_API_TOKEN", ""):
        assert search.fetch_page("http://internal.example/") == ""
        assert search.fetch_html("http://internal.example/") == ("", "")
    assert sent == []


def test_an_ipv6_address_is_bracketed_in_the_url(transport):
    sent = transport(lambda request: httpx.Response(200, html="<p>v6</p>"))
    with patch.object(search, "_public_address", return_value="2606:2800:220:1::248"):
        search.fetch_html("https://public.example:8443/x")
    assert sent[0].url.host == "2606:2800:220:1::248"
    assert sent[0].url.port == 8443
    assert sent[0].headers["host"] == "public.example:8443"


def test_a_huge_body_is_not_read_past_the_cap(transport):
    pulled = []

    def endless():
        for _ in range(10_000):  # 640 MB if read to the end
            pulled.append(1)
            yield b"x" * 65_536

    transport(lambda request: httpx.Response(200, headers={"content-type": "text/html"}, content=endless()))
    with patch.object(search, "_public_address", return_value=PUBLIC_IP), \
         patch.object(search, "MAX_FETCH_BYTES", 200_000):
        final_url, html = search.fetch_html("https://public.example/")
    assert final_url == "https://public.example/"
    assert len(html) <= 200_000
    assert len(pulled) < 10  # stopped after a few chunks, not 10,000
