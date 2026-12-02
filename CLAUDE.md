# CLAUDE.md

Local proxy for Claude Code that pseudonymizes PII outbound and restores it inbound. docs/guide.md
§ Guarantees and README.md § Limits state the design constraints. They are requirements, not suggestions.
README.md is the short overview for people; docs/guide.md is the full reference.

- Python 3.13, managed with `uv`. Run everything through `uv run`.
- Layout: `src/llm_pii_proxy/`, tests in `tests/`.
- Upstream HTTP is mocked with `respx` in tests. Tests never call the real API.
- Never log request/response bodies or the PII mapping. Bodies are written only by payload tracing, off by
  default, to trace files and never to the log; legs holding real values need a second opt-in.
- Any scrubbing failure rejects the request (fail closed). Never forward unscrubbed content.
- The shim (`src/llm_pii_proxy/shim/`) never scrubs and never restores: it is Claude Code on Privatemode's
  own models, on its own port. Never route the proxy's traffic through it or add scrubbing to it.
- Build the secret detector once: `scripts/build-secret-detector.sh` (tests need `.tools/gitleaks-sidecar`).
- `uv run pytest` runs the default suite, including the trace viewer's Node tests, so it needs Node 22 or
  later. `uv run pytest -m benchmark` runs the recall (SC-003) and latency (SC-004) benchmarks.
- Container tests run against a built image: `docker build -t llm-pii-proxy:dev . &&
  PII_PROXY_IMAGE=llm-pii-proxy:dev uv run pytest -m container`.
- `uv run ruff check src tests scripts && uv run ruff format --check src tests scripts`.
- `scripts/e2e/` is manual: it calls the real Anthropic API and its captures hold real
  values. Never run it from tests.
