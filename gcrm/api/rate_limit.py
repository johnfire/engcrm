"""Lightweight in-memory rate limiting for the authentication endpoints.

Throttles repeated login / token-issue attempts per client to blunt
brute-forcing. Process-local (no external store) — fine for the single-worker
deployment; if the app is ever scaled to multiple workers, move the counter to
a shared store (e.g. Redis). The limiter fails OPEN: any internal error logs a
warning and allows the request, so a limiter bug can never lock users out.
"""
import ipaddress
import logging
import time
from threading import Lock

from fastapi import HTTPException, Request

logger = logging.getLogger(__name__)


class FixedWindowRateLimiter:
    """At most `max_attempts` per `window_seconds` for a given key."""

    def __init__(self, max_attempts: int, window_seconds: float):
        self.max_attempts = max_attempts
        self.window_seconds = window_seconds
        self._hits: dict[str, tuple[float, int]] = {}
        self._lock = Lock()

    def allow(self, key: str) -> bool:
        """Record an attempt for `key`; return False once the window is exceeded."""
        now = time.monotonic()
        with self._lock:
            window_start, count = self._hits.get(key, (now, 0))
            if now - window_start >= self.window_seconds:
                window_start, count = now, 0
            count += 1
            self._hits[key] = (window_start, count)
            return count <= self.max_attempts

    def blocked(self, key: str) -> bool:
        """True when `key` has used up its window, without recording an attempt."""
        now = time.monotonic()
        with self._lock:
            window_start, count = self._hits.get(key, (now, 0))
            return now - window_start < self.window_seconds and count >= self.max_attempts

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


# 10 auth attempts per minute per client is generous for humans, hostile to
# brute-force. Login is infrequent, so this won't inconvenience real users.
_auth_limiter = FixedWindowRateLimiter(max_attempts=10, window_seconds=60.0)


def _is_trusted_proxy(peer: str) -> bool:
    """True when the socket peer is inside one of the TRUSTED_PROXY_IPS networks."""
    from gcrm.config import TRUSTED_PROXY_IPS

    try:
        address = ipaddress.ip_address(peer)
    except ValueError:
        return False  # "unknown", "testclient": never a proxy
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        address = address.ipv4_mapped
    return any(address in network for network in TRUSTED_PROXY_IPS)


def client_key(request: Request) -> str:
    """Return the forwarded client only when a trusted proxy supplied it.

    The last entry is the address the trusted proxy itself observed: Apache appends it to
    whatever X-Forwarded-For the client sent, so the first entry is client-controlled."""
    peer = request.client.host if request.client else "unknown"
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded and _is_trusted_proxy(peer):
        return forwarded.split(",")[-1].strip()
    return peer


def rate_limit_auth(request: Request) -> None:
    """FastAPI dependency: throttle repeated auth attempts per client (HTTP 429)."""
    try:
        allowed = _auth_limiter.allow(client_key(request))
    except Exception as error:  # never let the limiter itself block a legitimate login
        logger.warning("auth rate limiter error (failing open): %s", error)
        return
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail="Too many attempts — please wait a minute and try again.",
            headers={"Retry-After": "60"},
        )
