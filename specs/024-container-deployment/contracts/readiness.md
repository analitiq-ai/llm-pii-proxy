# Contract: liveness and readiness

Served by the container entry point on `127.0.0.1:8790` inside the main container. Not published, so only
`docker compose exec` and the image's health check reach it. Neither route contacts Anthropic (FR-011).

| Route | Status | Body |
|---|---|---|
| `GET /live` | 200 while the process serves | `{"live": true}` |
| `GET /ready` | 200 when ready, 503 otherwise | the readiness report (data-model.md § Readiness report) |
| any other | 404 | none |

`/ready` returns the latest result of the background checks; it does no check itself, so it answers at once.

## Checks

| Component | Ok when | Every |
|---|---|---|
| `proxy`, `shim`, `viewer` | its server has started and is not stopping | 2 s |
| `pii_detection` | the engine was built (startup fails otherwise) | — |
| `secret_detection` | a probe scan answers; no timeout of its own, the detector's call timeout (10 s) bounds it (research R4) | 10 s |
| `sidecar` | TCP connect to `privatemode:8080` within 1 s, and `GET /v1/models` answered 200 | 2 s; models: data-model.md § Sidecar check states |
| `confidential_pass` | sidecar ok and `confidential_model` listed | with the sidecar |
| `media_conversion` | sidecar ok and `media_ocr_model`, `media_vision_model` listed | with the sidecar |
| `tracing` | the trace directory was opened (startup fails otherwise) | — |

The checks log a record only when a component's state changes: component, from, to, reason.

## Health command

`python -m llm_pii_proxy.health [--report]`: reads `/ready` with a 2 s timeout. Exit 0 when ready, 1 when not
or when it can't connect. With `--report` it prints the report to stdout, for
`docker compose exec main python -m llm_pii_proxy.health --report`.

## Timing (SC-001, SC-005)

- Ready within 60 s of `docker compose up` with the image present, every switch combination.
- With the sidecar stopped, `/ready` turns 503 within 3 s (one TCP interval plus its timeout). Docker's own
  health status follows after up to three health-check intervals; SC-005 is measured on `/ready`.
