"""Request guards that protect the browser-facing API.

Host check (only with SLUICE_AUTH=none)
    Without sign-in every caller is an admin, so the app must only answer requests
    addressed to itself. Rejecting any Host header other than localhost (plus
    SLUICE_ALLOWED_HOSTS) stops DNS-rebinding attacks, where a hostile web page
    points its own domain at 127.0.0.1 and talks to the app as if it were same-origin.

Origin check (every mode)
    Browsers send an Origin header with cross-site POST/PUT/PATCH/DELETE requests.
    Those are refused unless the Origin matches the Host the request was sent to,
    which blocks cross-site request forgery. Server-to-server callers (head jobs,
    Cloud Scheduler, Eventarc) send no Origin and are unaffected.
"""
from __future__ import annotations

import json
from urllib.parse import urlsplit

LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def _hostport(value: str) -> tuple[str | None, int | None]:
    """'Localhost:8080' -> ('localhost', 8080); '[::1]:80' -> ('::1', 80)."""
    try:
        parts = urlsplit("//" + value.strip())
        return parts.hostname, parts.port
    except ValueError:
        return None, None


def _origin_hostport(origin: str) -> tuple[str | None, int | None]:
    try:
        parts = urlsplit(origin.strip())
        port = parts.port or {"http": 80, "https": 443}.get(parts.scheme)
        return parts.hostname, port
    except ValueError:
        return None, None


class RequestGuard:
    """ASGI middleware applying the host and origin checks described above."""

    def __init__(self, app, allowed_hosts: list[str] | None = None):
        self.app = app
        # None disables the host check (signed-in modes); a list enables it.
        self.hosts = None if allowed_hosts is None else {h.lower().strip("[]") for h in allowed_hosts}

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        host, port = _hostport(headers.get("host", ""))
        if self.hosts is not None and host not in self.hosts:
            return await _deny(send, 400, f"Host {headers.get('host', '')!r} is not allowed. nf-sluice only answers "
                                          "requests to localhost; add other names to SLUICE_ALLOWED_HOSTS.")
        if scope.get("method", "GET").upper() not in SAFE_METHODS and "origin" in headers:
            o_host, o_port = _origin_hostport(headers["origin"])
            # Compare ports only when the Host header names one (local use). Behind a proxy
            # such as Cloud Run the Host has no port and the hostname is what matters.
            if o_host is None or o_host != host or (port is not None and o_port != port):
                return await _deny(send, 403, "Cross-origin request refused.")
        return await self.app(scope, receive, send)


async def _deny(send, status: int, message: str) -> None:
    body = json.dumps({"message": message}).encode()
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
    await send({"type": "http.response.body", "body": body})
