"""The shim (contracts/shim.md), with respx as Privatemode."""

import gzip
import json
import logging
import os
import secrets
import subprocess
import sys

import httpx
import pytest
import respx

from llm_pii_proxy.shim import create_shim_app
from tests.integration.test_streaming import UpstreamBody

PRIVATEMODE = "http://privatemode.test:8080"
TOKEN = secrets.token_hex(32)
AUTH = {"authorization": f"Bearer {TOKEN}"}
DISABLED = {"type": "disabled"}


@pytest.fixture
def privatemode():
    with respx.mock(base_url=PRIVATEMODE, assert_all_called=False) as router:
        yield router


@pytest.fixture
async def shim():
    app = create_shim_app(PRIVATEMODE, TOKEN)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://shim") as client:
            yield client


def forwarded(route, i: int = -1) -> httpx.Request:
    return route.calls[i].request


def assert_error(r: httpx.Response, status: int, error_type: str, cause: str) -> None:
    assert r.status_code == status
    assert r.json() == {
        "type": "error",
        "error": {"type": error_type, "message": f"pii-proxy: {cause}"},
    }


# Token


@pytest.mark.parametrize(
    "headers",
    [{}, {"authorization": "Bearer " + "0" * 64}, {"authorization": TOKEN}, {"x-api-key": TOKEN}],
    ids=["missing", "wrong", "no-bearer", "x-api-key"],
)
@pytest.mark.parametrize("path", ["/v1/messages", "/props"])
async def test_token_missing_or_wrong_is_401_before_the_route(shim, privatemode, headers, path):
    route = privatemode.route().respond(200)
    r = await shim.post(path, json={"messages": []}, headers=headers)
    assert_error(r, 401, "authentication_error", "shim token missing or wrong")
    assert not route.called


async def test_credentials_are_not_forwarded(shim, privatemode):
    route = privatemode.post("/v1/messages").respond(200, json={})
    r = await shim.post("/v1/messages", json={}, headers=AUTH | {"x-api-key": "client-key"})
    assert r.status_code == 200
    sent = forwarded(route)
    assert "authorization" not in sent.headers
    assert "x-api-key" not in sent.headers


# Route table


@pytest.mark.parametrize("body", [{"model": "m"}, {"model": "m", "thinking": None}])
async def test_messages_without_thinking_get_it_disabled(shim, privatemode, body):
    route = privatemode.post("/v1/messages").respond(200, json={})
    await shim.post("/v1/messages", json=body, headers=AUTH)
    assert json.loads(forwarded(route).content) == {"model": "m", "thinking": DISABLED}


@pytest.mark.parametrize(
    "content,headers",
    [
        (json.dumps({"model": "m", "thinking": {"type": "adaptive"}}).encode(), {}),
        (b"not json", {}),
        (b'["an", "array"]', {}),
        (gzip.compress(b'{"model": "m"}'), {"content-encoding": "gzip"}),
    ],
    ids=["thinking-set", "not-json", "not-an-object", "compressed"],
)
async def test_other_messages_bodies_pass_unchanged(shim, privatemode, content, headers):
    route = privatemode.post("/v1/messages").respond(200, json={})
    await shim.post("/v1/messages", content=content, headers=AUTH | headers)
    assert forwarded(route).content == content


async def test_count_tokens_passes_unchanged(shim, privatemode):
    route = privatemode.post("/v1/messages/count_tokens").respond(200, json={"input_tokens": 3})
    content = b'{"model": "m", "messages": []}'
    r = await shim.post("/v1/messages/count_tokens", content=content, headers=AUTH)
    assert r.json() == {"input_tokens": 3}
    assert forwarded(route).content == content


async def test_models_passes_unchanged(shim, privatemode):
    models = {"object": "list", "data": [{"id": "glm-5.3-flash"}]}
    privatemode.get("/v1/models").respond(200, json=models)
    r = await shim.get("/v1/models", headers=AUTH)
    assert r.status_code == 200
    assert r.json() == models


@pytest.mark.parametrize(
    "method,path",
    [("GET", "/v1/messages"), ("POST", "/props"), ("DELETE", "/v1/models"), ("GET", "/")],
)
async def test_other_routes_are_404_and_not_forwarded(shim, privatemode, method, path):
    route = privatemode.route().respond(200)
    r = await shim.request(method, path, headers=AUTH)
    assert_error(r, 404, "not_found_error", f"route not supported: {method}")
    assert not route.called


# Passing through


async def test_query_string_is_kept_as_sent(shim, privatemode):
    route = privatemode.post("/v1/messages").respond(200, json={})
    await shim.post("/v1/messages?beta=true&x=a%20b", json={}, headers=AUTH)
    assert forwarded(route).url.query == b"beta=true&x=a%20b"


async def test_hop_by_hop_headers_are_dropped_both_ways(shim, privatemode):
    route = privatemode.post("/v1/messages").respond(
        200, json={}, headers={"keep-alive": "timeout=5", "x-request-id": "req_1"}
    )
    hop = {"keep-alive": "timeout=5", "proxy-connection": "keep-alive", "te": "trailers"}
    hop |= {"trailer": "x-checksum", "upgrade": "h2c"}
    r = await shim.post("/v1/messages", json={}, headers=AUTH | hop | {"x-custom": "kept"})
    sent = forwarded(route)
    for name in hop:
        assert name not in sent.headers, name
    assert sent.headers["x-custom"] == "kept"
    assert sent.headers["host"] == "privatemode.test:8080"
    assert "keep-alive" not in r.headers
    assert r.headers["x-request-id"] == "req_1"


async def test_rewrite_keeps_non_ascii_text(shim, privatemode):
    route = privatemode.post("/v1/messages").respond(200, json={})
    await shim.post("/v1/messages", json={"system": "Grüße, Zoë"}, headers=AUTH)
    assert "Grüße, Zoë".encode() in forwarded(route).content


async def test_sse_streams_back_byte_for_byte(shim, privatemode):
    chunks = [b"event: message_start\ndata: {}\n\n", b"event: ping\nda", b"ta: {}\n\n"]
    body = UpstreamBody(*chunks)
    privatemode.post("/v1/messages").respond(
        200, stream=body, headers={"content-type": "text/event-stream"}
    )
    async with shim.stream("POST", "/v1/messages", json={}, headers=AUTH) as r:
        received = b"".join([chunk async for chunk in r.aiter_raw()])
    assert received == b"".join(chunks)
    assert r.headers["content-type"] == "text/event-stream"
    assert body.closed


async def test_compressed_answer_passes_raw(shim, privatemode):
    compressed = gzip.compress(b'{"ok": true}')
    privatemode.post("/v1/messages").respond(
        200, content=compressed, headers={"content-encoding": "gzip"}
    )
    async with shim.stream("POST", "/v1/messages", json={}, headers=AUTH) as r:
        received = b"".join([chunk async for chunk in r.aiter_raw()])
    assert received == compressed
    assert r.headers["content-encoding"] == "gzip"


@pytest.mark.parametrize(
    "failure", [httpx.ConnectError("refused"), httpx.ConnectTimeout("slow"), httpx.ReadTimeout("x")]
)
async def test_privatemode_unreachable_is_503(shim, privatemode, failure):
    privatemode.post("/v1/messages").mock(side_effect=failure)
    r = await shim.post("/v1/messages", json={}, headers=AUTH)
    cause = f"Privatemode unreachable ({type(failure).__name__})"
    assert_error(r, 503, "api_error", cause)
    assert r.headers["retry-after"] == "5"


# Log


def shim_records(caplog) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.getMessage() == "shim request"]


async def test_one_record_per_request_when_the_answer_ends(shim, privatemode, caplog):
    privatemode.post("/v1/messages").respond(200, json={})
    with caplog.at_level(logging.INFO):
        await shim.post("/v1/messages?q=hidden-query", json={"model": "m"}, headers=AUTH)
    [record] = shim_records(caplog)
    assert (record.method, record.path, record.status) == ("POST", "/v1/messages", 200)
    assert record.thinking_disabled is True
    assert 0 <= record.headers_s <= record.total_s


@pytest.mark.parametrize(
    "path,headers,status",
    [("/v1/messages", {}, 401), ("/props", AUTH, 404), ("/v1/messages", AUTH, 503)],
)
async def test_own_answers_have_no_headers_s(shim, privatemode, caplog, path, headers, status):
    privatemode.post("/v1/messages").mock(side_effect=httpx.ConnectError("refused"))
    with caplog.at_level(logging.INFO):
        r = await shim.post(path, json={}, headers=headers)
    assert r.status_code == status
    [record] = shim_records(caplog)
    assert record.status == status
    assert not hasattr(record, "headers_s")
    assert record.total_s >= 0


async def test_logs_hold_no_token_header_value_or_body(shim, privatemode, caplog):
    privatemode.post("/v1/messages").respond(200, json={"content": "answer-text-7731"})
    with caplog.at_level(logging.DEBUG):
        await shim.post(
            "/v1/messages?q=query-value-5512",
            json={"messages": [{"role": "user", "content": "body-text-9921"}]},
            headers=AUTH | {"x-custom": "header-value-3381"},
        )
        await shim.post("/v1/messages", json={}, headers={"authorization": "Bearer wrong-4417"})
    # httpx's own request line is kept out by logs.configure() (test_logs), not by the shim.
    ours = [r for r in caplog.records if r.name != "httpx"]
    logged = "\n".join(f"{r.getMessage()} {r.__dict__}" for r in ours)
    for value in (TOKEN, "wrong-4417", "header-value-3381", "body-text-9921", "answer-text-7731"):
        assert value not in logged
    assert "query-value-5512" not in logged


# Start check of `python -m llm_pii_proxy.shim`


@pytest.mark.parametrize("token", [None, "short-token-value"])
def test_entry_point_refuses_without_a_long_enough_token(token):
    env = {k: v for k, v in os.environ.items() if not k.startswith("PII_PROXY_")}
    if token is not None:
        env["PII_PROXY_SHIM_TOKEN"] = token
    result = subprocess.run(
        [sys.executable, "-m", "llm_pii_proxy.shim"],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 2
    [record] = [json.loads(line) for line in result.stderr.splitlines()]
    assert record["level"] == "ERROR"
    assert "PII_PROXY_SHIM_TOKEN" in record["msg"]
    if token is not None:
        assert token not in result.stderr
