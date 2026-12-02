# Implementation Plan: Per-developer container deployment

**Branch**: `024-container-deployment` (none created yet) | **Date**: 2026-12-02 | **Spec**: [spec.md](spec.md)

## Summary

One image, `ghcr.io/analitiq-ai/llm-pii-proxy`, runs the scrubbing proxy, the shim and the trace viewer in one
process, each served only when switched on. The Privatemode proxy runs beside it as a Compose service behind
the `privatemode` profile, from the vendor's image by digest, holding the key as a Compose secret and
publishing no port; the shim admits only clients holding the developer's shim token. No host folder is
mounted: traces stay in a Docker volume with a size cap, and both containers run as a fixed user. Every port is published
on `127.0.0.1` only; inside the container the servers bind `0.0.0.0`, which only the image's
entry point may do. A readiness server inside the container drives Docker's health check. Logs become JSON
everywhere. CI in this repository lints, tests, builds both architectures and scans; a version tag publishes
the image with signed provenance and SBOM, and a `compose.yaml` pinned to its digest.

Research: [research.md](research.md). Entities and the startup decision: [data-model.md](data-model.md).
Interfaces: [contracts/](contracts/). Validation: [quickstart.md](quickstart.md).

## Technical Context

**Language/Version**: Python 3.13 (uv); Go 1.27.4 for the secret detector, unchanged; Dockerfile (BuildKit),
Compose 2.38 or later (CI pins 2.38.2), GitHub Actions.

**Primary Dependencies**: unchanged at run time (Starlette, uvicorn 0.54, httpx, Presidio, spaCy
`en_core_web_lg` 3.8.0, gitleaks v8.30.1, `pdftoppm`); no new Python package (`tldextract`, already locked
through Presidio, becomes a direct dependency: research R8). Build and CI: `python:3.13-slim-trixie`
and `ghcr.io/astral-sh/uv` by digest, Debian snapshot archive, Trivy, syft (`anchore/sbom-action`),
`actions/attest`, Dependabot.

**Storage**: none added. In the container, traces go to a Docker volume (from a checkout, the host directory
as today); the mapping stays in memory.

**Testing**: pytest with respx, as today; a new `container` marker (excluded by default) drives
`docker compose` against a built image with stub upstreams.

**Target Platform**: Docker Desktop on macOS, or Docker Engine 28.3.3 or later on Linux with its default firewall
rules and SELinux labelling off (spec Assumptions); `linux/amd64` and `linux/arm64`.

**Project Type**: local reverse proxy shipped as a container image and a Compose file.

**Performance Goals**: ready within 60 s of start (SC-001); `/ready` turns not ready within 10 s of the sidecar
stopping (SC-005); the shim's auto-mode checks complete in under 5 s at p95, on `total_s` (SC-006). Request latency
through the proxy unchanged.

**Constraints**: loopback-only publishing (FR-005); non-root, read-only root filesystem, no capabilities
(FR-014); nothing downloaded at start (FR-015); the key only in the sidecar (FR-009); fail closed (spec 001).

**Scale/Scope**: one developer per deployment.

## Constitution Check

*GATE: Must pass before Phase 0 research. Re-check after Phase 1 design.*

`.specify/memory/constitution.md` is still the unfilled template, so it imposes no gates. The binding rules come
from the repository's `CLAUDE.md` and `AGENTS.md`, README § Features and § Limits, and the coding principles
spec 001's plan applied.

| Gate | Pre-research | Post-design |
|---|---|---|
| Fail closed (CLAUDE.md) | PASS | PASS: with both detectors off the proxy is not served (FR-004); a feature that needs the sidecar refuses to start without it; a stopped sidecar still gives 503 before forwarding (data-model.md § Startup decision, contracts/readiness.md) |
| Never log bodies or the mapping (CLAUDE.md) | PASS | PASS: exception messages are never written, except a startup refusal's, written before any request exists and naming paths, UIDs and settings only (contracts/logs.md); the shim logs no body, header value or query; the sidecar runs with dumping off and logs no body (research R6) |
| Tests never call the real API; `scripts/e2e/` stays manual (CLAUDE.md) | PASS | PASS: container tests use stub upstreams for Anthropic and Privatemode; the sidecar-arguments test starts the vendor image with a dummy key and no network (research R13) |
| Loopback only (README § Features) | Amended by the spec | PASS: `Settings.host` keeps its rule; the `0.0.0.0` bind is gated by the image marker (research R2); every port is published on `127.0.0.1`, asserted in CI (SC-002) |
| Local detection, nothing sent to decide (README § Features) | PASS | PASS, and fixes a breach found in research R8: Presidio's email recognizer fetched the public suffix list from the internet |
| Never ask for, read or store the Privatemode key (AGENTS.md) | PASS | PASS: the developer writes the key file; SC-004 is tested with a dummy key only (quickstart V5) |
| Define once, reuse everywhere | n/a | PASS: the shim answers with the proxy's `ProxyError` classes; one `confidential_url` for every Privatemode caller; one log formatter for every entry point; one script builds the detector for the checkout and the image; the release's `compose.yaml` is derived from the repository's |
| No hand-rolled reimplementation | n/a | PASS: Compose profiles, secrets and health checks; Sigstore through GitHub attestations; Trivy, syft, Dependabot. Several `uvicorn.Server`s in one loop instead of a supervisor (research R1) |
| Contract-first | n/a | PASS: contracts/ |
| Never assert unexecuted behaviour | n/a | PASS with caveat: research marks what was executed; the rest is listed in § Not yet executed, each with the task that executes it |
| No backwards compatibility | n/a | PASS: the default Privatemode address moves to 8081 with no fallback; the hand-run shim is replaced, not wrapped |
| Smallest change / YAGNI | n/a | PASS: no metrics endpoint, no supervisor, no team mode, readiness not published, no per-port deployment files |

No violations, so Complexity Tracking is empty.

## Not yet executed

Each is executed by the first task that depends on it, and research.md is updated with the result.

| Item | Pass condition |
|---|---|
| Several `uvicorn.Server`s in one loop, one signal handler (R1) | integration test: SIGTERM stops every server and exits 0; one server failing stops the others and exits 1 |
| Debian snapshot install of `poppler-utils` (R5) | the Dockerfile builds twice, a day apart, with the same package list |
| A `0644` file in a `0700` folder, mounted alone, is readable by a container user other than its owner on Linux (R9) | container test on the Linux runner |
| Image size, memory and time to ready on arm64 macOS (SC-001) | ready in under 60 s; size and resident memory recorded in research |
| Native arm64 runners, Trivy, attestations, immutable releases, Dependabot, scheduled workflows (R11, R12) | the first pull request's CI run; the first release, verified with `gh attestation verify` and `gh release verify-asset`; the first run of each scheduled workflow |
| The sidecar's `GET /v1/models` fails when its attestation fails, so readiness turns not ready (spec Edge Cases) | seen in the sidecar's log and the readiness report the first time attestation fails; can't be caused on demand. Requests fail closed either way |

## Entry points

| Command | Serves | Where |
|---|---|---|
| `python -m llm_pii_proxy` | proxy | checkout; refuses with both detectors off |
| `python -m llm_pii_proxy.viewer` | viewer | checkout |
| `python -m llm_pii_proxy.shim` | shim | checkout (new) |
| `python -m llm_pii_proxy.container` | proxy, shim, viewer as switched, readiness | image only (contracts/container.md) |
| `python -m llm_pii_proxy.health` | health command | image (contracts/readiness.md) |

`build_app` builds the detector list from the switches: `PresidioDetector` only with personal-data detection
on (and `build_engine()` is called only then), `SecretDetector` only with secret detection on. The scrub
pipeline is otherwise unchanged.

## Image

`Dockerfile`, three stages, every base by digest:

1. `uv`: `ghcr.io/astral-sh/uv:0.9.1@sha256:…`, the source of the `uv` binary.
2. `build` (`python:3.13-slim-trixie@sha256:…`): `curl` and `ca-certificates` from the snapshot archive;
   `scripts/build-secret-detector.sh` with `CGO_ENABLED=0`; `uv sync --frozen --no-dev --compile-bytecode`
   into `/app/.venv`, then the project itself, non-editable.
3. `run` (same base digest): `poppler-utils` from the snapshot archive; `/app/.venv` and the detector binary
   copied in, root-owned; `/etc/llm-pii-proxy/image` written; `/traces` created owned by `10001`, mode
   `0700`; `USER 10001:10001`; `ENV PATH=/app/.venv/bin:$PATH HOME=/tmp
   PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PII_PROXY_SECRET_DETECTOR_PATH=/opt/llm-pii-proxy/gitleaks-sidecar`;
   `HEALTHCHECK` and `ENTRYPOINT` as contracts/container.md.

`.dockerignore` keeps out `.git`, `.venv`, `.tools`, `specs`, `tests`, `scripts/e2e` and any `.env`.

## Deployment

`compose.yaml` (repository copy) and `.env.example` as contracts/container.md, contracts/sidecar.md and
data-model.md § Deployment variables; the project is named `llm-pii-proxy`, so the trace volume keeps its
name across directories and upgrades. `scripts/release_compose.py` writes the release copy: it replaces the
one `build: .` line with `image: ghcr.io/analitiq-ai/llm-pii-proxy@sha256:<digest>` and fails unless exactly
one line matched.

## Other changes

- `config.py`: the new fields and the validator (data-model.md § Settings); `confidential_url` default
  `http://127.0.0.1:8081`.
- `detection/presidio.py`: `build_engine()` installs the offline suffix-list extractor (research R8).
- `detection/gitleaks.py`: `_call` kills and drops the process when it is cancelled between its write and its
  read, then re-raises, so the next call starts a new process instead of reading a stale answer (research R4).
- `logs.py`: the formatter, `configure()` with its uncaught-exception hook, and `refuse_on_startup_error()`,
  the one place a startup error becomes a refusal (contracts/logs.md), used by every entry point; the
  viewer's start line becomes a record.
- `container.py`: checks the shim token; a lists file it can't read refuses naming `PII_DEPLOY_LISTS_FILE`
  and the fix, mode `0644` inside an owner-only folder (data-model.md § Startup decision).
- `tracing/file_tap.py`: `sweep` also deletes the oldest trace files until their total is under
  `trace_max_mb`; `__main__.py` sweeps every 5 minutes instead of hourly (research R9).
- `shim/`: the hand-run shim's rewrite logic moved in, with the token check, route table, `ProxyError`
  answers and log record of contracts/shim.md. One start check (token set, at least 32 characters) is called by
  both `shim/__main__.py` and `container.py`. `errors.py` gains `ShimUnauthorized` (401,
  `authentication_error`).
- `pyproject.toml`: marker `container`; `addopts = "-m 'not benchmark and not container'"`.
- `.github/`: `workflows/ci.yml`, `workflows/release.yml`, `workflows/snapshot.yml`, `workflows/rescan.yml`,
  `dependabot.yml` (contracts/release.md).
- README: Install leads with the release's `compose.yaml` and `.env`, started with
  `docker compose up -d --wait --wait-timeout 90` and `docker compose logs main` when that fails; the checkout
  install stays. Upgrade and roll back, as quickstart.md. Privatemode
  section: the sidecar replaces the hand-run `docker run`; from a checkout, a hand-run Privatemode uses
  `127.0.0.1:8081:8080`. Mermaid chart: the sidecar inside the deployment with no host port, the shim and its
  token beside the proxy. Setup: the lists and key files as `0644` in owner-only folders; traces in the
  deployment's volume, read in the viewer; the shim token generated into `.env` and put in a Claude Code project's
  `ANTHROPIC_AUTH_TOKEN`; for a checkout run, the token exported in the shell. Troubleshooting: the sidecar
  logging `failed to read API key file` means the key file is not mode `0644` inside a `0700` folder.
  Configuration: the new
  settings and the `PII_DEPLOY_*` variables. Features § Loopback only: the container's guarantee and its
  Docker requirement (Docker Engine 28.3.3 or later on Linux, SELinux labelling off). Limits: the
  shim path is not scrubbed. Development: `uv run pytest -m container`.
- `CLAUDE.md`: the container test command, and that the shim never scrubs.
- spec 001 `quickstart.md` settings table: `PII_PROXY_CONFIDENTIAL_URL` default `http://127.0.0.1:8081`.

## Testing

| Suite | What |
|---|---|
| `tests/unit/test_config.py` | new fields, defaults, the detector-off validator naming the settings |
| `tests/unit/test_logs.py` | one JSON object per record; `exc_type` and `stack` without the exception message; `extra` keys kept; startup errors become refusals; an uncaught exception's record has no message |
| `tests/unit/test_errors.py` | `ShimUnauthorized` is 401 `authentication_error` |
| `tests/unit/test_release_compose.py` | exactly one `build: .` line replaced by the digest; anything else fails |
| `tests/unit/test_file_tap.py` | the sweep deletes the oldest files until the total is under the cap, and the TTL as before |
| `tests/integration/test_secret_detector.py` | a call cancelled between its write and its read kills the process; the next call starts a new one and answers |
| `tests/unit/test_startup_decision.py` | every row of data-model.md § Startup decision, with the message it gives |
| `tests/unit/test_presidio_detector.py` | email detection with no connect attempted (research R8) |
| `tests/integration/test_main.py` | `build_app` with each detector off: the other still scrubs; `build_engine` not called when off |
| `tests/integration/test_shim.py` | the start check refuses an unset or short token, from both entry points; token missing, wrong and right, and removed before forwarding; contracts/shim.md route table against respx; streamed SSE passes through byte for byte; 503 on connect error |
| `tests/integration/test_readiness.py` | report shape and transitions with a fake detector and a respx sidecar; `/ready` 200 and 503 |
| `tests/integration/test_container_entry.py` | servers started per switch; SIGTERM; one server failing stops all (§ Not yet executed) |
| `tests/container/` (`-m container`) | each run under its own Compose project (`-p llm-pii-proxy-test-<random>`) on free host ports and its own `.env` (the checkout's is never read), torn down with only that project, so a running deployment and its trace volume are untouched; FR-014 hardening by `docker inspect`; the image ready under `docker run --network none` (FR-015); quickstart V1, V2, V4–V7 against the image with `stubs.py` standing in for Anthropic and Privatemode; SC-002 by `docker inspect` and a non-loopback connect; SC-004 with a dummy key over inspect, config, env, logs, `docker export` and `docker save`; on the Linux runner, the lists file read as `0644` in a `0700` folder and refused as `0600`; traces written to the volume and read by the viewer; SC-003 by sending the integration suite's scrub cases to both the container and an in-process `build_app` and comparing what each forwards; the sidecar's arguments against the pinned vendor image with no network (research R13) |

## Project Structure

### Documentation (this feature)

```text
specs/024-container-deployment/
├── plan.md
├── research.md
├── data-model.md
├── quickstart.md
├── contracts/
│   ├── container.md
│   ├── readiness.md
│   ├── shim.md
│   ├── sidecar.md
│   ├── logs.md
│   └── release.md
└── tasks.md             # /speckit-tasks, not created here
```

### Source Code (repository root)

```text
Dockerfile                       # new
.dockerignore                    # new
compose.yaml                     # new: repository copy, build: .
.env.example                     # new
.github/
├── dependabot.yml               # new
└── workflows/
    ├── ci.yml                   # new
    ├── release.yml              # new
    ├── snapshot.yml             # new: weekly Debian snapshot bump
    └── rescan.yml               # new: weekly scan of the latest release
scripts/
├── build-secret-detector.sh     # unchanged; also run by the Dockerfile
└── release_compose.py           # new
src/llm_pii_proxy/
├── __main__.py                  # detector switches, refusal, logs.configure()
├── config.py                    # new fields, default URL, validator
├── container.py                 # new: startup decision, servers, signals
├── errors.py                    # ShimUnauthorized
├── health.py                    # new
├── logs.py                      # new
├── readiness.py                 # new: checks, report, server
├── detection/gitleaks.py        # cancellation kills the process
├── detection/presidio.py        # offline suffix list
├── tracing/file_tap.py          # size cap in the sweep
├── shim/
│   ├── __init__.py              # new: Starlette app
│   └── __main__.py              # new: checkout entry point
└── viewer/__main__.py           # log record instead of print
tests/
├── unit/                        # test_config.py, test_errors.py, test_file_tap.py, test_logs.py (new), test_presidio_detector.py, test_release_compose.py (new), test_startup_decision.py (new)
├── integration/                 # test_main.py, test_secret_detector.py, test_shim.py (new), test_readiness.py (new), test_container_entry.py (new)
└── container/                   # new: conftest.py, compose.test.yaml, stubs.py, test_*.py
```

**Structure Decision**: the existing single package. The shim joins it as a subpackage like `viewer/`; the
container's own modules sit at the package root next to `__main__.py`.

## Complexity Tracking

None.
