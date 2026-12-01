"""Shared loopback HTTP security guards, exclusive socket binding, and response headers."""

from __future__ import annotations

from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

ALLOWED_LOOPBACK_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "localhost", "::1"})

STRICT_CSP_POLICY = (
    "default-src 'none'; "
    "style-src 'unsafe-inline'; "
    "script-src 'unsafe-inline'; "
    "img-src 'self' data:; "
    "base-uri 'none'; "
    "form-action 'none'; "
    "frame-ancestors 'none'"
)


class ExclusiveLoopbackHTTPServer(ThreadingHTTPServer):
    """Threading HTTP server enforcing exclusive loopback socket binding."""

    allow_reuse_address = False
    daemon_threads = True


def is_loopback_host(host: str) -> bool:
    """Return True only when host is an explicit loopback literal."""
    return host in ALLOWED_LOOPBACK_HOSTS


def _extract_hostname(host_header: str) -> str | None:
    raw = host_header.strip().lower()
    if not raw:
        return None
    if raw.startswith("["):
        end = raw.find("]")
        if end == -1:
            return None
        return raw[1:end]
    if ":" in raw:
        name, _, port_part = raw.partition(":")
        if not port_part.isdigit():
            return None
        return name
    return raw


def _is_loopback_origin(origin: str) -> bool:
    clean = origin.strip().lower()
    if clean == "null":
        return True
    parsed = urlsplit(clean)
    if parsed.scheme not in {"http", "https"}:
        return False
    return (parsed.hostname or "") in ALLOWED_LOOPBACK_HOSTS


def validate_loopback_request(
    handler: BaseHTTPRequestHandler,
    *,
    max_url_length: int = 2048,
) -> tuple[HTTPStatus, str] | None:
    """Reject DNS-rebinding Host headers, cross-site fetches, and oversized URLs."""
    if len(handler.path) > max_url_length:
        return HTTPStatus.REQUEST_URI_TOO_LONG, "Request URI too long"

    host_hdr = handler.headers.get("Host")
    if host_hdr is not None:
        hostname = _extract_hostname(host_hdr)
        if hostname not in ALLOWED_LOOPBACK_HOSTS:
            return HTTPStatus.FORBIDDEN, "Forbidden: non-loopback Host header rejected"

    sec_fetch = (handler.headers.get("Sec-Fetch-Site") or "").strip().lower()
    if sec_fetch == "cross-site":
        return HTTPStatus.FORBIDDEN, "Forbidden: cross-site request rejected"

    origin_hdr = handler.headers.get("Origin")
    if origin_hdr is not None and not _is_loopback_origin(origin_hdr):
        return HTTPStatus.FORBIDDEN, "Forbidden: cross-origin request rejected"

    return None


def send_security_headers(handler: BaseHTTPRequestHandler) -> None:
    """Emit strict defense-in-depth HTTP response headers."""
    handler.send_header("Content-Security-Policy", STRICT_CSP_POLICY)
    handler.send_header("X-Content-Type-Options", "nosniff")
    handler.send_header("X-Frame-Options", "DENY")
    handler.send_header("Referrer-Policy", "no-referrer")
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("Cross-Origin-Resource-Policy", "same-origin")
    handler.send_header("Permissions-Policy", "geolocation=(), camera=(), microphone=(), payment=(), usb=()")
