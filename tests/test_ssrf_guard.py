"""SSRF guard for fetch_page: only public http(s) URLs are allowed."""
from unittest.mock import patch

import httpx

from gcrm.tools.search import fetch_page, is_public_http_url


def test_blocks_loopback_private_and_metadata():
    blocked = [
        "http://127.0.0.1/",
        "http://localhost/admin",
        "http://[::1]/",
        "http://169.254.169.254/latest/meta-data/",  # cloud metadata
        "http://10.0.0.5/",
        "http://192.168.1.1/",
        "http://172.16.0.1/",
        "file:///etc/passwd",
        "ftp://example.com/",
        "gopher://example.com/",
        "not-a-url",
    ]
    for url in blocked:
        assert is_public_http_url(url) is False, url


def test_allows_public_ip_literals():
    # IP literals need no DNS, so this stays offline.
    assert is_public_http_url("http://8.8.8.8/") is True
    assert is_public_http_url("https://93.184.216.34/path") is True


def _fake_network(addresses: dict[str, str | None], pages: dict[str, httpx.Response]):
    """DNS answers per host (None = not public) and responses per host, so the real
    fetch code runs end to end without the network."""
    sent = []

    def handler(request):
        sent.append(request)
        return pages[request.headers["host"]]

    def resolve(url):
        from urllib.parse import urlparse
        return addresses[urlparse(url).hostname]

    client = lambda: httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False)  # noqa: E731
    return sent, patch("gcrm.tools.search._public_address", side_effect=resolve), \
        patch("gcrm.tools.search._client", client)


def test_refuses_redirect_to_private_address():
    sent, dns, net = _fake_network(
        {"public.example": "93.184.216.34", "127.0.0.1": None},
        {"public.example": httpx.Response(302, headers={"location": "http://127.0.0.1/admin"})},
    )
    with patch("gcrm.config.BRIGHTDATA_API_TOKEN", ""), dns, net:
        assert fetch_page("https://public.example/") == ""
    assert len(sent) == 1


def test_follows_public_redirect_after_revalidation():
    sent, dns, net = _fake_network(
        {"public.example": "93.184.216.34", "other.example": "93.184.216.35"},
        {"public.example": httpx.Response(302, headers={"location": "https://other.example/about"}),
         "other.example": httpx.Response(200, text="<h1>Public page</h1>")},
    )
    with patch("gcrm.config.BRIGHTDATA_API_TOKEN", ""), dns, net:
        assert fetch_page("https://public.example/") == "Public page"
    assert [r.url.host for r in sent] == ["93.184.216.34", "93.184.216.35"]
