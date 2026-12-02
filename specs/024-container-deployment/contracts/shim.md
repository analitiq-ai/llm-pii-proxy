# Contract: the shim

`src/llm_pii_proxy/shim/`, moved from the hand-run `privatemode-shim/shim.py`, restricted to Claude Code's
routes and to clients holding the shim token (FR-007, FR-020). It never scrubs and never restores. Upstream:
`confidential_url` (`http://privatemode:8080` in the container; from a checkout, `http://127.0.0.1:8081`, a
hand-run Privatemode container).

## Token

Every request must carry `Authorization: Bearer <token>`, where the token is the value of `shim_token`
(`PII_PROXY_SHIM_TOKEN`), compared in constant time (`hmac.compare_digest`). The check runs first, so a caller
without the token learns nothing about routes. The shim removes `authorization` and `x-api-key` before
forwarding; the sidecar adds the developer's key (`--api-key-fallback always`). Claude Code sends the token
with `ANTHROPIC_AUTH_TOKEN`, which it puts in `Authorization: Bearer` (Claude Code docs, LLM gateway). Settings
are read at start, so a new token needs a restart.

## Routes

| Request | Forwarded as |
|---|---|
| `POST /v1/messages`, no `content-encoding`, JSON object body whose `thinking` is absent or `null` | the body with `"thinking": {"type": "disabled"}` added |
| `POST /v1/messages`, any other body (sets `thinking`, not JSON, not an object, compressed) | unchanged |
| `POST /v1/messages/count_tokens` | unchanged |
| `GET /v1/models` | unchanged |
| any other method or path | not forwarded; 404 `RouteNotFound` |

The query string is kept. Request and response headers are passed through except hop-by-hop headers (`host`,
`content-length`, `connection`, `keep-alive`, `proxy-connection`, `te`, `trailer`, `transfer-encoding`,
`upgrade`). The response is streamed back as raw bytes, status and headers unchanged, so SSE and compressed
answers pass through as Privatemode sent them. The rewritten body is serialised with `ensure_ascii=False`.

## Errors it answers itself

Same body shape and classes as the proxy (spec 001 contracts/http-interface.md, `errors.py`); the cause names
no content.

| Case | Status | Class | Cause |
|---|---|---|---|
| token missing or wrong | 401 | `ShimUnauthorized` (`authentication_error`) | `shim token missing or wrong` |
| route not in the table | 404 | `RouteNotFound` | `route not supported: <METHOD>` |
| connect error or timeout before headers | 503, `retry-after: 5` | `PrivatemodeUnavailable` | `Privatemode unreachable (<exception type>)` |

The hand-run shim answered 502 with the exception's text; 503 matches the proxy's answer when Privatemode is
down, and the client retries it.

## Timeouts

Connect 10 s, read 600 s, as the hand-run shim (a streamed answer can pause while the model thinks).

## Log

One record per request, when the answer ends: its last byte sent, or the client gone (contracts/logs.md).
`headers_s` is the time to the upstream's headers, `total_s` the time to that end; SC-006 is measured on
`total_s`. `{"msg": "shim request", "method": "POST", "path": "/v1/messages", "status": 200, "headers_s": 1.2,
"total_s": 3.4, "thinking_disabled": true}`. An answer the shim gives itself (401, 404, 503) has no
`headers_s`. Never a body, a header value or a query string.

## Run from a checkout

`uv run python -m llm_pii_proxy.shim` serves it on `PII_PROXY_HOST:PII_PROXY_SHIM_PORT` (loopback only, as the
proxy), with the token from `PII_PROXY_SHIM_TOKEN`. `PII_PROXY_SHIM_ENABLED` is not read there: starting
the command is switching it on. It runs the same start check as the container: with the token unset or
shorter than 32 characters it exits 2, naming `PII_PROXY_SHIM_TOKEN` (data-model.md § Startup decision, row
6). A checkout reads no `.env`, so the token is set in the shell's environment.
