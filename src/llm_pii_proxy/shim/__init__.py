"""The shim (contracts/shim.md): Claude Code on Privatemode's own models. It admits only clients
holding the shim token and adds `"thinking": {"type": "disabled"}` to a messages request that leaves
thinking unset, so GLM answers instead of thinking until `max_tokens`. It never scrubs and never
restores: what it forwards goes to Privatemode as the client sent it.
"""

import hmac
import json
import logging
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
from starlette.applications import Starlette
from starlette.datastructures import Headers
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from llm_pii_proxy import logs
from llm_pii_proxy.config import Settings
from llm_pii_proxy.errors import (
    PrivatemodeUnavailable,
    ProxyError,
    RouteNotFound,
    ShimUnauthorized,
)

log = logging.getLogger("llm_pii_proxy.shim")

MIN_TOKEN_LENGTH = 32
TIMEOUT = httpx.Timeout(connect=10.0, read=600.0, write=60.0, pool=10.0)
DISABLED = {"type": "disabled"}
_HOP_BY_HOP = frozenset(
    {
        "host",
        "content-length",
        "connection",
        "keep-alive",
        "proxy-connection",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
    }
)
# The sidecar adds the developer's key; the client's credentials stop here.
_NOT_FORWARDED_REQUEST = _HOP_BY_HOP | {"authorization", "x-api-key"}
_RECORD = "llm_pii_proxy.shim"


def require_token(settings: Settings) -> str:
    """The shim's start check, the same in the container and from a checkout."""
    token = settings.shim_token.get_secret_value() if settings.shim_token else ""
    if len(token) < MIN_TOKEN_LENGTH:
        logs.refuse(
            f"PII_PROXY_SHIM_TOKEN must be set, at least {MIN_TOKEN_LENGTH} characters "
            "(openssl rand -hex 32): the shim admits only clients holding it"
        )
    return token


def create_shim_app(upstream_url: str, token: str) -> Starlette:
    client = httpx.AsyncClient(base_url=upstream_url, timeout=TIMEOUT)

    @asynccontextmanager
    async def lifespan(_: Starlette) -> AsyncIterator[None]:
        try:
            yield
        finally:
            await client.aclose()

    async def forward(request: Request, content: bytes | None = None) -> Response:
        if content is None:
            content = await request.body()
        url = httpx.URL(path=request.url.path, query=request.scope["query_string"])
        headers = [(k, v) for k, v in request.headers.items() if k not in _NOT_FORWARDED_REQUEST]
        outbound = client.build_request(request.method, url, headers=headers, content=content)
        try:
            upstream = await client.send(outbound, stream=True)
        except httpx.TransportError as e:
            raise PrivatemodeUnavailable(f"Privatemode unreachable ({type(e).__name__})") from e
        record = request.scope[_RECORD]
        record["headers_s"] = round(time.monotonic() - record["began"], 3)
        return _RawAnswer(upstream)

    async def messages(request: Request) -> Response:
        content = _with_thinking_disabled(await request.body(), request.headers)
        request.scope[_RECORD]["thinking_disabled"] = content is not None
        return await forward(request, content)

    app = Starlette(
        routes=[
            Route("/v1/messages", messages, methods=["POST"]),
            Route("/v1/messages/count_tokens", forward, methods=["POST"]),
            Route("/v1/models", forward, methods=["GET"]),
        ],
        lifespan=lifespan,
        middleware=[Middleware(_TokenAndLog, expected=f"Bearer {token}".encode())],
        exception_handlers={404: _not_found, 405: _not_found, ProxyError: _proxy_error},
    )
    return app


def _with_thinking_disabled(body: bytes, headers: Headers) -> bytes | None:
    """The body with thinking disabled, or None when it passes unchanged: thinking set, not a JSON
    object, or compressed."""
    if headers.get("content-encoding"):
        return None
    try:
        parsed = json.loads(body)
    except ValueError:
        return None
    if not isinstance(parsed, dict) or parsed.get("thinking") is not None:
        return None
    parsed["thinking"] = DISABLED
    return json.dumps(parsed, ensure_ascii=False).encode()


class _RawAnswer(StreamingResponse):
    """Privatemode's answer as it sent it: status, headers but hop-by-hop ones, and raw bytes, so
    SSE and compressed answers pass through. The upstream response is closed once the answer ends,
    however it ends."""

    def __init__(self, upstream: httpx.Response) -> None:
        super().__init__(upstream.aiter_raw(), upstream.status_code)
        self.raw_headers = [
            (k, v)
            for k, v in upstream.headers.raw
            if k.decode("latin-1").lower() not in _HOP_BY_HOP
        ]
        self._upstream = upstream

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            await self._upstream.aclose()


class _TokenAndLog:
    """Admits a request only with the shim token, before any route is matched, and logs one record
    per request when its answer ends. The record holds no header value, body or query string."""

    def __init__(self, app: ASGIApp, expected: bytes) -> None:
        self._app = app
        self._expected = expected

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        record: dict[str, Any] = {"began": time.monotonic(), "thinking_disabled": False}
        scope[_RECORD] = record
        status = 500

        async def send_tracked(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        try:
            if self._admitted(scope):
                await self._app(scope, receive, send_tracked)
            else:
                refusal = ShimUnauthorized("shim token missing or wrong")
                await _error_response(refusal)(scope, receive, send_tracked)
        finally:
            began = record.pop("began")
            log.info(
                "shim request",
                extra={
                    "method": scope["method"],
                    "path": scope["path"],
                    "status": status,
                    **record,
                    "total_s": round(time.monotonic() - began, 3),
                },
            )

    def _admitted(self, scope: Scope) -> bool:
        given = next((v for k, v in scope["headers"] if k == b"authorization"), b"")
        return hmac.compare_digest(given, self._expected)


def _error_response(exc: ProxyError) -> Response:
    return JSONResponse(exc.body(), exc.status, exc.headers())


async def _not_found(request: Request, exc: Exception) -> Response:
    return _error_response(RouteNotFound(f"route not supported: {request.method}"))


async def _proxy_error(request: Request, exc: Exception) -> Response:
    assert isinstance(exc, ProxyError)
    return _error_response(exc)
