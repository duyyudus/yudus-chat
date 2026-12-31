"""Who may talk to the app: a pure ASGI middleware in front of everything (SPA and `/api`).

Two threats, two checks:

- **Other websites.** Any page open in your browser can send requests to
  `http://127.0.0.1:8765`. A plain cross-site request carries an `Origin` header, so one from
  another origin is refused. With **DNS rebinding** the page makes its own name resolve to
  127.0.0.1 and becomes "same origin"; its requests then carry that name in `Host`, so without
  a token only loopback names are accepted as `Host`. Pictures, scripts and links of a page are
  asked for without an `Origin`; there the browser says `Sec-Fetch-Site: cross-site`, which `/api`
  refuses. That holds for the sandboxed pages of the preview too.
- **Other machines.** Serving beyond loopback (`--host 0.0.0.0`) needs an access token. A
  browser signs in once by opening `/?token=…`, which sets an HttpOnly, SameSite=Strict cookie;
  scripts can send `Authorization: Bearer …` instead. Names on the LAN vary (IP, hostname), so
  with a token the `Host` check is left to the token: a rebinding page never has the cookie.

One exception: `/preview/…` (routes/preview.py) serves files to the preview
pane. A key in the address stands in for the token there, and `Origin: null` (the sandboxed
pages it serves) is let through, but only there.
"""

from __future__ import annotations

import html
import ipaddress
import json
import secrets
from collections.abc import Awaitable, Callable, MutableMapping
from http.cookies import SimpleCookie
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit

Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]

# Hostnames that always mean this machine. Tests add the TestClient's "testserver".
LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}
COOKIE = "yudus_token"
COOKIE_MAX_AGE = 400 * 24 * 3600  # the longest browsers keep a cookie


def is_loopback(host: str) -> bool:
    """True for a bind address that only this machine can reach."""
    host = host.strip("[]")
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _hostname(netloc: str) -> str:
    """`Host` / `Origin` netloc → lower-case hostname without port or IPv6 brackets."""
    netloc = netloc.strip().lower()
    if netloc.startswith("["):
        return netloc[1 : netloc.find("]")] if "]" in netloc else netloc
    return netloc.rsplit(":", 1)[0] if netloc.count(":") == 1 else netloc


def _is_local_name(name: str) -> bool:
    return name in LOOPBACK_HOSTS or name.endswith(".localhost") or is_loopback(name)


class AccessGuard:
    def __init__(self, app: ASGIApp, token: str | None = None) -> None:
        self.app = app
        self.token = token or None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}
        host = headers.get("host", "")
        is_api = scope["path"] == "/api" or scope["path"].startswith("/api/")
        # Files for the preview pane (routes/preview.py): the key in the address
        # stands in for the token, and their pages are sandboxed (`Origin: null`).
        is_preview = scope["path"].startswith("/preview/")

        if not self.token and not _is_local_name(_hostname(host)):
            await _deny(
                send,
                scope,
                421,
                "This address isn't allowed: open the app at http://127.0.0.1 or http://localhost.",
                is_api,
            )
            return

        origin = headers.get("origin")
        if origin is not None and not self._origin_ok(origin, host, is_preview):
            await _deny(send, scope, 403, "Requests from other sites aren't allowed.", is_api)
            return

        if is_api and headers.get("sec-fetch-site") == "cross-site":
            await _deny(send, scope, 403, "Requests from other sites aren't allowed.", is_api)
            return

        if self.token and not is_preview:
            query = dict(parse_qsl(scope.get("query_string", b"").decode("latin-1")))
            if not is_api and "token" in query:
                await self._sign_in(scope, send, query)
                return
            if not self._authorized(headers):
                await _deny(
                    send,
                    scope,
                    401,
                    "Open the link yudus-chat printed when it started "
                    "(it ends in ?token=…), or send Authorization: Bearer <token>.",
                    is_api,
                )
                return

        await self.app(scope, receive, send)

    def _origin_ok(self, origin: str, host: str, preview: bool = False) -> bool:
        if preview and origin == "null":
            return True
        parts = urlsplit(origin)
        if parts.scheme not in ("http", "https") or not parts.netloc:
            return False  # includes "null" (sandboxed frames, file://)
        if parts.netloc.lower() == host.strip().lower():
            return True
        # The Vite dev server (localhost:5173) proxies /api with Host rewritten to the backend.
        return _is_local_name(_hostname(parts.netloc)) and _is_local_name(_hostname(host))

    def _authorized(self, headers: dict[str, str]) -> bool:
        assert self.token
        auth = headers.get("authorization", "")
        if auth.lower().startswith("bearer ") and _same(auth[7:].strip(), self.token):
            return True
        cookie = SimpleCookie()
        try:
            cookie.load(headers.get("cookie", ""))
        except Exception:
            return False
        morsel = cookie.get(COOKIE)
        return morsel is not None and _same(morsel.value, self.token)

    async def _sign_in(self, scope: Scope, send: Send, query: dict[str, str]) -> None:
        assert self.token
        if not _same(query["token"], self.token):
            await _deny(send, scope, 401, "That token is wrong.", False)
            return
        rest = urlencode({k: v for k, v in query.items() if k != "token"})
        location = scope["path"] + (f"?{rest}" if rest else "")
        cookie = (
            f"{COOKIE}={self.token}; Path=/; Max-Age={COOKIE_MAX_AGE}; HttpOnly; SameSite=Strict"
        )
        await _respond(
            send,
            303,
            b"",
            [
                (b"location", location.encode()),
                (b"set-cookie", cookie.encode()),
                (b"cache-control", b"no-store"),
            ],
        )


def _same(a: str, b: str) -> bool:
    return secrets.compare_digest(a.encode(), b.encode())


async def _deny(send: Send, scope: Scope, status: int, message: str, as_json: bool) -> None:
    if scope["type"] == "websocket":
        await send({"type": "websocket.close", "code": 1008})
        return
    if as_json:
        body = json.dumps({"detail": message}).encode()
        ctype = b"application/json"
    else:
        body = (
            "<!doctype html><meta charset=utf-8><title>Yudus Chat</title>"
            "<body style='font:16px system-ui;background:#1F1F1E;color:#E3E2DE;padding:3rem'>"
            f"<p>{html.escape(message)}</p>"
        ).encode()
        ctype = b"text/html; charset=utf-8"
    await _respond(send, status, body, [(b"content-type", ctype), (b"cache-control", b"no-store")])


async def _respond(
    send: Send, status: int, body: bytes, headers: list[tuple[bytes, bytes]]
) -> None:
    headers = [*headers, (b"content-length", str(len(body)).encode())]
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": body})
