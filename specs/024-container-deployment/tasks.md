---

description: "Task list for spec 024, per-developer container deployment"
---

# Tasks: Per-developer container deployment

**Input**: Design documents from `specs/024-container-deployment/`

**Prerequisites**: plan.md, spec.md, research.md, data-model.md, contracts/, quickstart.md

**Tests**: requested. plan.md § Testing lists the suites. In each story, write the tests first and see them
fail before implementing.

**Organization**: grouped by user story. US1 to US3 run in the same main container, so US2 and US3 build on
US1's entry point, readiness server, `compose.yaml` and container-test harness. Each story's checkpoint can
still be tested on its own. US4 is the last phase, and no task in US1 to US3 depends on it (first critique,
P1).

**Rules for every task** (repo `CLAUDE.md`, `AGENTS.md`):
- Run everything with `uv run`.
- Upstream HTTP is mocked with `respx`; tests never call Anthropic or Privatemode.
- Never log a body, header value, query string, detected value, the mapping, the Privatemode key or the shim
  token.
- Any scrubbing failure rejects the request (fail closed).
- Never ask for, read or store a real Privatemode key: tests use a dummy key, `test-key-` plus 32 random hex
  characters.
- Never put the operator lists' content in an image or a log.
- `uv run ruff check src tests scripts && uv run ruff format --check src tests scripts` passes after each task.

## Format: `[ID] [P?] [Story] Description`

- **[P]**: can run in parallel (different files, no dependency on an unfinished task)
- **[Story]**: US1 to US4, from spec.md

---

## Phase 1: Setup

- [X] T001 Create and switch to the git branch `024-container-deployment` from `main` in the repository root
  (no commit, no push).
- [X] T002 [P] In `pyproject.toml` `[tool.pytest.ini_options]`, add the marker `"container: tests against the
  built image through docker compose (run with -m container)"`, and set `addopts = "-m 'not benchmark and
  not container'"`.
- [X] T003 [P] Create `.dockerignore` excluding `.git`, `.venv`, `.tools`, `specs`, `tests`, `scripts/e2e`,
  `**/__pycache__`, `.env` and `**/.env` (plan § Image).

---

## Phase 2: Foundational (blocks every story)

- [X] T004 [P] Write `tests/unit/test_logs.py` against contracts/logs.md:
  - every record is one JSON object per line on stderr, with `time` (UTC, ISO 8601 with milliseconds and
    `Z`), `level`, `logger` and `msg`;
  - a record with an exception has `exc_type` and `stack` (file, line, function per frame), and the
    exception's message never appears (raise with the text `secret-in-message` and assert it is absent from
    the output);
  - keys passed with `extra=` are kept;
  - `refuse("text")` writes one record whose `msg` is `text`, and exits with status 2;
  - inside `refuse_on_startup_error()`, each startup error type of T005 becomes a refusal with its text, an
    `OSError` becomes one with its `strerror` and `filename`, and any other exception passes through;
  - an uncaught exception after `configure()`, run in a subprocess, writes one record with `exc_type` and
    `stack`, and its message (`secret-in-message`) is absent.
- [X] T005 Create `src/llm_pii_proxy/logs.py` (research R15, contracts/logs.md):
  - a JSON formatter writing the keys above;
  - `configure()`, which replaces the root logger's handlers with one stderr handler at `INFO` using the
    formatter, and sets `sys.excepthook` to log an uncaught exception as an `ERROR` record with `exc_info`
    (so `exc_type` and `stack` only, contracts/logs.md § Rules);
  - `refuse(message: str) -> NoReturn`, which logs `message` as an `ERROR` record and calls `sys.exit(2)`;
  - `refuse_on_startup_error()`, a context manager and the one place every entry point turns a startup error
    into a refusal (T008, T022, T048): `pydantic.ValidationError`, `OperatorListsError`, `TraceDirError` and
    `PdfRendererMissing` → `refuse(str(e))`; `OSError` → `refuse(f"{e.strerror}: {e.filename}")`.

  Make T004 pass.
- [X] T006 [P] Extend `tests/unit/test_config.py`:
  - the new fields and their defaults (T007);
  - `confidential_url` defaults to `http://127.0.0.1:8081`;
  - the validator refuses `confidential_enabled`, `media_enabled` or tracing on while both detectors are
    off, and its message names each switched-on setting and both detector settings;
  - the derived properties.
- [X] T007 Edit `src/llm_pii_proxy/config.py` (data-model.md § Settings). Add these fields:
  - `pii_detection_enabled: bool = True`;
  - `secret_detection_enabled: bool = True`;
  - `shim_enabled: bool = False`;
  - `shim_port: int = Field(8080, ge=1, le=65535)` ("1–65535");
  - `shim_token: SecretStr | None = None`: "never logged, never shown in an error". Its length rule belongs
    to the shim's start check (T047), not here.
  - `trace_max_mb: int = Field(1024, gt=0)` ("> 0").

  Then:
  - change the `confidential_url` default to `"http://127.0.0.1:8081"`;
  - add a model validator: "`confidential_enabled`, `media_enabled` or tracing on while both detectors are
    off → error naming the switched-on settings and the two detector settings", using env names such as
    `PII_PROXY_CONFIDENTIAL_ENABLED` and `PII_PROXY_PII_DETECTION_ENABLED`;
  - add read-only properties `tracing_on` (`trace_legs` not empty), `proxy_served`
    (`pii_detection_enabled or secret_detection_enabled`), `viewer_served` (`proxy_served and tracing_on`)
    and `needs_privatemode` (`confidential_enabled or media_enabled or shim_enabled`).

  Make T006 pass.
- [X] T008 Switch both checkout entry points to `logs.configure()`, replacing `logging.basicConfig`:
  - In `src/llm_pii_proxy/viewer/__main__.py`, the start `print` becomes an `INFO` record, and the
    missing-directory `SystemExit` becomes `logs.refuse(...)`.
  - In `src/llm_pii_proxy/__main__.py`, `main()` runs `Settings()` and `build_app` inside
    `logs.refuse_on_startup_error()`.
  - Update the existing tests that assert on the old log or print output.

**Checkpoint**: settings and JSON logs are ready; `uv run pytest` passes.

---

## Phase 3: User Story 1 - Run the scrubbing proxy as a container (Priority: P1) 🎯 MVP

**Goal**: one command starts the main container. It publishes on `127.0.0.1` only, restarts with Docker,
reports readiness and scrubs exactly as a checkout run does. Each local detector can be switched off. Traces
stay in a Docker volume with a size cap.

**Independent Test**: start the repository's `compose.yaml` with default settings and no sidecar.
- The readiness report says ready, and `HEAD /api/hello` through the proxy is 200.
- A request holding a made-up email, phone number and key reaches the stub upstream with placeholders only.
- The published port answers on `127.0.0.1` only.

### Tests for User Story 1

- [X] T009 [P] [US1] In `tests/integration/test_secret_detector.py`, test this (research R4): a `detect` call
  cancelled between its write and its read kills the detector process and leaves no process held. To cancel
  at that point, patch the process's `stdout.readline` to block, then cancel the task. The next `detect`
  starts a new process and returns the right findings.
- [X] T010 [P] [US1] In `tests/unit/test_presidio_detector.py`, monkeypatch `socket.socket.connect` to record
  each call and raise, run `build_engine()`, then analyse `"mail jane.doe@example.co.uk"`. It finds
  `EMAIL_ADDRESS`, and no connect was attempted (research R8). The second assertion is the one that counts:
  tldextract falls back to its bundled list when a fetch fails, so finding the email alone proves nothing.
- [X] T011 [P] [US1] In `tests/unit/test_file_tap.py`, test the size cap:
  - after the TTL pass, `sweep` deletes trace files oldest first by `st_mtime` until their total `st_size` is
    under the cap, and keeps the newer ones;
  - a single file larger than the cap is deleted too;
  - the TTL tests still pass unchanged.
- [X] T012 [P] [US1] In `tests/integration/test_main.py`:
  - With `pii_detection_enabled=False`, `main()` never calls `build_engine` (monkeypatch it to fail), and a
    request's key is still scrubbed.
  - With `secret_detection_enabled=False`, no detector process starts, and email and phone are still
    scrubbed.
  - With both off, `main()` exits 2 and names both settings.
  - With a missing detector path, the lifespan logs one `ERROR` record whose `msg` is the
    `SecretDetectorStartupError` text (`cannot run …`), then fails startup.
- [X] T013 [P] [US1] Create `tests/unit/test_startup_decision.py` covering rows 1, 2, 3, 5, 7 and 8 of
  data-model.md § Startup decision, each with its message. The first refusal wins.
  1. The marker is missing: "not running in the llm-pii-proxy image".
  2. Invalid settings: pydantic's message, naming the field, the rule and the value set.
  3. Proxy not served and `shim_enabled` false: no component is on.
  5. Two served ports are equal, or one equals 8790: the message names the settings. Served ports are the
     proxy's, the viewer's and the shim's, each only when served; include a case with the shim's.
  7. `/config/lists.toml` is unreadable: the message gives the path, `PII_DEPLOY_LISTS_FILE`, and "mode
     `0644` inside an owner-only (`0700`) folder".
  8. Anything else `build_app` refuses: today's message.
- [X] T014 [P] [US1] Create `tests/integration/test_readiness.py`, using a fake secret detector and the US1
  components:
  - The report lists every component in data-model.md's order.
  - `ok` and `reason` appear only when a component is on, and `reason` only when it is not ok; `ready` is
    true only when every component that is on is ok.
  - Servers: `starting`, then ok, then `exited`.
  - The secret-detection probe: ok, then `not answering` when the fake raises.
  - `GET /live` is 200 `{"live": true}`; `GET /ready` is 200 or 503 with the report; any other route is 404.
  - A state change logs exactly one record, with component, from, to and reason.
- [X] T015 [P] [US1] Create `tests/integration/test_container_entry.py` (research R1, plan § Not yet
  executed). Patch the marker path, the readiness port and the served ports to free ports, then check:
  - servers start per switch (proxy only; proxy and viewer with tracing on);
  - one record reads `components on: …`;
  - SIGTERM stops every server and exits 0;
  - one server failing stops the others and exits 1.

### Implementation for User Story 1

- [X] T016 [P] [US1] Fix cancellation in `SecretDetector._call` in `src/llm_pii_proxy/detection/gitleaks.py`.
  On `asyncio.CancelledError` during the write and read: set `self._process = None`, await
  `kill_process(process)`, and re-raise. The next call then starts a new process instead of reading a stale
  answer. Make T009 pass.
- [X] T017 [P] [US1] Stop the public-suffix download in `src/llm_pii_proxy/detection/presidio.py`
  (research R8):
  - In `build_engine()`, set `tldextract.tldextract.TLD_EXTRACTOR = TLDExtract(suffix_list_urls=(),
    cache_dir=None)`, with a comment: the bundled suffix list, no fetch, no cache.
  - Add `tldextract` to `[project].dependencies` in `pyproject.toml`. It is already locked through
    presidio-analyzer; `uv lock` must not change its version.

  Make T010 pass.
- [X] T018 [US1] Add the size cap in `src/llm_pii_proxy/tracing/file_tap.py` and `src/llm_pii_proxy/__main__.py`:
  - `FileTap.open(directory, ttl_s, uid, max_bytes)` and `__init__` keep `max_bytes`.
  - `sweep(now)` deletes expired files, then the oldest by `st_mtime` until the total `st_size` is under
    `max_bytes`, with the same per-file `OSError` handling as today. Update the docstrings.
  - In `__main__.py`, set `TRACE_SWEEP_INTERVAL_S = 300` and pass `settings.trace_max_mb * 1024 * 1024`
    (FR-021, research R9).

  Make T011 pass.
- [X] T019 [US1] Add the detector switches in `src/llm_pii_proxy/__main__.py`:
  - `build_app(settings, engine: AnalyzerEngine | None)` adds `PresidioDetector` only when
    `pii_detection_enabled`, and `SecretDetector` only when `secret_detection_enabled`. The lifespan starts and
    closes the detector only then, and its path isn't checked when it's off.
  - When `secrets.start()` raises `SecretDetectorStartupError`, the lifespan logs `str(e)` as an `ERROR` record
    and re-raises. The formatter drops exception messages, and this text is the repository's own (path, exit
    code, versions, the detector's stderr before it was ready). The proxy server then fails to start:
    uvicorn exits 3 from a checkout, and the container exits 1 (contracts/container.md § Startup and exit).
  - `main()` calls `build_engine()` only with personal-data detection on.
  - `main()` calls `logs.refuse` naming `PII_PROXY_PII_DETECTION_ENABLED` and
    `PII_PROXY_SECRET_DETECTION_ENABLED` when `proxy_served` is false.

  Make T012 pass.
- [X] T020 [US1] Create `src/llm_pii_proxy/readiness.py` (contracts/readiness.md, research R4):
  - One background task keeps the latest report. A Starlette app serves `GET /live`, `GET /ready` and 404 for
    anything else; `/ready` does no work itself.
  - Components, in this order: `proxy`, `pii_detection`, `secret_detection`, `confidential_pass`,
    `media_conversion`, `tracing`, `viewer`, `shim`, `sidecar`.
  - Checks for this story:
    - each served `uvicorn.Server`: `started` and not `should_exit`, every 2 s;
    - `pii_detection`: the engine was built;
    - `secret_detection`: `detect(["readiness probe"])` every 10 s, with no timeout of its own;
    - `tracing`: the trace directory was opened.
  - Reasons come only from data-model.md's fixed set. Log one record per state change.
  - Leave the `sidecar`, `confidential_pass`, `media_conversion` and `shim` checks for T037 and T049, but
    report their `on` flags from the settings now.

  Make T014 pass.
- [X] T021 [P] [US1] Create `src/llm_pii_proxy/health.py`: `python -m llm_pii_proxy.health [--report]` reads
  `http://127.0.0.1:8790/ready` with `urllib` and a 2 s timeout. It exits 0 when ready, and 1 when not ready
  or when it can't connect. `--report` prints the report to stdout (contracts/readiness.md § Health command).
- [X] T022 [US1] Create `src/llm_pii_proxy/container.py`, part 1: the startup decision (data-model.md
  § Startup decision, rows 1, 2, 3, 5, 7 and 8, in that order; the first refusal wins).
  - `IMAGE_MARKER = Path("/etc/llm-pii-proxy/image")` and `READINESS_PORT = 8790`, as module constants.
  - Each refusal goes through `logs.refuse` (exit 2). Rows 2 and 8 run `Settings()` and `build_app` inside
    `logs.refuse_on_startup_error()`.
  - Row 5: served ports are `port` with the proxy served, `viewer_port` with the viewer served, and
    `shim_port` with `shim_enabled`.
  - Row 7: a `PermissionError` from `operator_lists.load(settings.lists_path)` refuses with the path,
    `PII_DEPLOY_LISTS_FILE`, and "mode `0644` inside an owner-only (`0700`) folder".

  Make T013 pass.
- [X] T023 [US1] `src/llm_pii_proxy/container.py`, part 2: serving (research R1, contracts/container.md
  § Startup and exit).
  - One asyncio loop holds one `uvicorn.Server` subclass per served server. `capture_signals` is a null
    context, and `log_config=None`.
  - The proxy (`build_app`) binds `0.0.0.0:<port>`, and the viewer (`create_viewer_app(settings.trace_dir,
    settings.viewer_port)`) binds `0.0.0.0:<viewer_port>`. The `0.0.0.0` bind happens only after the row 1
    marker check passed. The readiness app binds `127.0.0.1:8790`.
  - Log one record `components on: …` (FR-003).
  - SIGTERM and SIGINT set `should_exit` on every server, and the process exits 0. Any server ending on its
    own stops the others, and the process exits 1. The secret detector process ends in both cases.
  - `main()` calls `logs.configure()` first. Add `if __name__ == "__main__"`.

  Make T015 pass.
- [X] T024 [US1] Create the `Dockerfile` (plan § Image, contracts/container.md § Main image, research R5 and
  R7) with three stages, every base pinned by digest. Look each digest up with
  `docker buildx imagetools inspect` and pin it with the tag in a comment.
  1. `ghcr.io/astral-sh/uv:0.9.1@sha256:…`.
  2. `build` from `python:3.13-slim-trixie@sha256:…`:
     - `ARG DEBIAN_SNAPSHOT=<YYYYMMDDTHHMMSSZ>` on a line of its own, then
       `apt-get -o APT::Snapshot=${DEBIAN_SNAPSHOT} update` and install `curl` and `ca-certificates`;
     - run `scripts/build-secret-detector.sh` with `CGO_ENABLED=0`;
     - `uv sync --frozen --no-dev --compile-bytecode` into `/app/.venv`, then the project itself,
       non-editable.
  3. `run` from the same base digest:
     - `poppler-utils` from the same snapshot;
     - copy `/app/.venv`, and the detector to `/opt/llm-pii-proxy/gitleaks-sidecar`, both root-owned;
     - write `/etc/llm-pii-proxy/image`; create `/traces` owned by `10001:10001`, mode `0700`;
     - `USER 10001:10001`;
     - `ENV PATH=/app/.venv/bin:$PATH HOME=/tmp PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
       PII_PROXY_SECRET_DETECTOR_PATH=/opt/llm-pii-proxy/gitleaks-sidecar`;
     - labels `org.opencontainers.image.source`, `.revision`, `.version` and `.licenses`, the middle two from
       build args;
     - `HEALTHCHECK --interval=10s --start-period=60s --start-interval=1s --timeout=3s --retries=3 CMD
       ["python", "-m", "llm_pii_proxy.health"]`;
     - `ENTRYPOINT ["python", "-m", "llm_pii_proxy.container"]`.

  Verify with `docker build -t llm-pii-proxy:dev .`.
- [X] T025 [US1] Create `compose.yaml` and `.env.example` (contracts/container.md, data-model.md § Deployment
  variables, research R16). In `compose.yaml`:
  - `name: llm-pii-proxy`.
  - Service `main`:
    - `build: .` on one line of its own (T052's script replaces it in a release);
    - `user: "10001:10001"`, `read_only: true`, `cap_drop: [ALL]`,
      `security_opt: ["no-new-privileges:true"]`, `tmpfs: [/tmp]`, `init: true`,
      `restart: unless-stopped`;
    - `env_file: [{path: .env, required: false}]`;
    - `environment`: `PII_PROXY_CONFIDENTIAL_URL: http://privatemode:8080`,
      `PII_PROXY_LISTS_PATH: /config/lists.toml`, `PII_PROXY_TRACE_DIR: /traces` and
      `COMPOSE_PROFILES: ${COMPOSE_PROFILES:-}`;
    - `ports`: `127.0.0.1:${PII_PROXY_PORT:-8787}:${PII_PROXY_PORT:-8787}`, and the same form for
      `PII_PROXY_SHIM_PORT` (8080) and `PII_PROXY_VIEWER_PORT` (8765);
    - `volumes`: a bind of
      `${PII_DEPLOY_LISTS_FILE:-${HOME}/.config/llm-pii-proxy/lists.toml}` to `/config/lists.toml`
      (`read_only: true`, `bind: {create_host_path: false}`), and the volume `traces` at `/traces`.
  - Top-level `volumes: {traces: {}}`.

  `.env.example`: every variable, commented out, with its default and a one-line meaning.
- [X] T026 [P] [US1] Create `tests/container/stubs.py`, run as `python stubs.py anthropic <port>` with the
  main image's Python (Starlette and uvicorn are in it).
  - The stub Anthropic answers `POST /v1/messages` with 200 and a minimal message, and records each forwarded
    body.
  - It answers `HEAD /api/hello` with 200.
  - `GET /recorded` returns the recorded bodies. The stubs publish no port, so tests read it from inside the
    stub's container (T027).
- [X] T027 [US1] Create `tests/container/conftest.py` and `tests/container/compose.test.yaml` (research R13).
  - Every item under `tests/container/` gets the `container` marker. Skip all of them when
    `PII_PROXY_IMAGE` is unset.
  - Each test run uses its own project: `docker compose -p llm-pii-proxy-test-<random hex> -f compose.yaml
    -f tests/container/compose.test.yaml --env-file <tmp>/.env`. The temp `.env` sets free host ports.
  - Isolation: start with `up -d --no-build --wait --wait-timeout 90`, and tear down with `down -v` of that
    project only. A deployment already running and its trace volume must stay untouched.
  - `main` reads only the temp `.env`, never the checkout's: `compose.test.yaml` sets
    `env_file: !override [{path: "${PII_TEST_ENV_FILE}"}]`, and the conftest sets `PII_TEST_ENV_FILE` to the
    temp file's absolute path. Without this, Compose loads the developer's own `.env` from the repository
    root, because `--env-file` only fills in `${…}` values.
  - The lists file sits in a `0700` temp folder, mode `0644`.
  - `compose.test.yaml` sets `main`'s image to `${PII_PROXY_IMAGE}`, and adds a `stub-anthropic` service:
    - image `${PII_PROXY_IMAGE}`;
    - `entrypoint: ["python", "/stubs/stubs.py"]`, `command: ["anthropic", "9000"]`;
    - `stubs.py` mounted read-only;
    - `healthcheck: {disable: true}`: otherwise it inherits the image's check, never turns healthy, and
      `--wait` fails.
  - `PII_PROXY_UPSTREAM_URL=http://stub-anthropic:9000`.
  - A `recorded(service, port)` helper reads a stub's `/recorded` with `docker compose exec <service> python
    -c` and `urllib`.
  - After every `up`, assert that every port in `docker compose config --format json` has `host_ip`
    `127.0.0.1`. That covers SC-002 for each switch combination the tests start.
- [X] T028 [P] [US1] Create `tests/container/test_start.py` (quickstart V1, SC-001, SC-002):
  - ready in under 60 s;
  - `health --report` shows `proxy`, `pii_detection` and `secret_detection` on and ok;
  - the V1 request reaches the stub with placeholders only, and its `x-pii-proxy-scrubbed` header counts
    EMAIL_ADDRESS, PHONE_NUMBER and a secret;
  - `HEAD /api/hello` through the proxy answers 200;
  - `docker compose logs main` is JSON lines only, with none of the request's values;
  - every published port's `HostIp` is `127.0.0.1`, and a connection to the runner's non-loopback address
    gets no answer;
  - FR-014, from `docker inspect` of main: `Config.User` is `10001:10001`, `HostConfig.ReadonlyRootfs` is
    true, `CapDrop` is `["ALL"]`, `SecurityOpt` holds `no-new-privileges:true`, and the only writable mounts
    are the `/tmp` tmpfs and the `traces` volume;
  - FR-015: `docker run --network none` of the image, defaults only, turns ready within 60 s (checked with
    `docker exec … python -m llm_pii_proxy.health`).
- [X] T029 [P] [US1] Create `tests/container/test_switches.py`, covering quickstart V2's rows without the
  sidecar:
  - each detector off: ready, with the other still scrubbing;
  - both off with the shim off: exit 2, naming the settings;
  - both off with `PII_PROXY_TRACE_LEGS=upstream_out`: exit 2, naming tracing and both detector settings.
- [X] T030 [P] [US1] Create `tests/container/test_refusals.py`, covering quickstart V4's US1 rows:
  - a host port already in use: `docker compose up` fails, naming the port;
  - on Linux only (`sys.platform == "linux"`), research R9: a lists file at mode `0600` makes main exit 2
    with `Permission denied: '/config/lists.toml'`, naming `PII_DEPLOY_LISTS_FILE` and the `0644` fix;
  - on Linux only, the same file at `0644` inside a `0700` folder is read.
- [X] T031 [P] [US1] Create `tests/container/test_traces.py` (quickstart V11, FR-021):
  - with `PII_PROXY_TRACE_LEGS=upstream_out`, the V1 request shows up in the viewer's `/traces`;
  - the project's `traces` volume exists;
  - the trace is still listed after `docker compose restart main`;
  - with `PII_PROXY_TRACE_MAX_MB=1` and more than 1 MB of requests, the oldest files are gone after
    `docker compose restart main` (the startup sweep; no test-only setting for the 5-minute interval).
- [X] T032 [P] [US1] Create `tests/container/test_parity.py` (SC-003). Send the scrub cases of
  `tests/integration/` to both the container and an in-process `build_app` with the same settings, and
  assert that both forward identical bodies. The container's come from the stub's `/recorded`; the
  in-process ones from respx, as in `tests/integration/`.

**Checkpoint**: US1 works. `docker compose up -d --build --wait` serves a scrubbing proxy on
`127.0.0.1:8787`.

---

## Phase 4: User Story 2 - Switch the Privatemode sidecar on or off (Priority: P2)

**Goal**: with `COMPOSE_PROFILES=privatemode`, the vendor sidecar starts with the key from a file. The
confidential pass and media conversion work through it, and the key is visible nowhere else.

**Independent Test**: turn on the sidecar (replaced by the stub in tests) and the confidential pass.
- The made-up identifying description is replaced.
- The dummy key appears nowhere outside the sidecar's secret file.
- The sidecar has no host port.

### Tests for User Story 2

- [X] T033 [P] [US2] In `tests/unit/test_startup_decision.py`, add row 4: a feature that needs Privatemode
  while `privatemode` is not in `COMPOSE_PROFILES.split(",")`. The message names each switched-on feature's
  setting and `COMPOSE_PROFILES=privatemode` (FR-012).
- [X] T034 [P] [US2] In `tests/integration/test_readiness.py`, add the sidecar checks, with respx for
  `GET /v1/models` and an injectable TCP-connect function:
  - every transition in data-model.md § Sidecar check states;
  - the models call's timing: every 2 s until it first succeeds, then every 60 s, and again at once after
    the sidecar was unreachable;
  - `confidential_pass` and `media_conversion` are ok only with the sidecar ok and their models listed;
  - the reasons `unreachable`, `status <n>`, `not answering`, `model missing: <id>`, `sidecar unreachable`
    and `sidecar not ready`;
  - not ready within 3 s of the connect failing.

### Implementation for User Story 2

- [X] T035 [US2] In `src/llm_pii_proxy/container.py`, add the startup decision's row 4. The sidecar counts as
  on when `"privatemode" in os.environ.get("COMPOSE_PROFILES", "").split(",")` (research R3). Make T033 pass.
- [X] T036 [P] [US2] Add the `privatemode` service to `compose.yaml` (contracts/sidecar.md,
  contracts/container.md § Services):
  - `profiles: [privatemode]`;
  - image `ghcr.io/edgelesssys/privatemode/privatemode-proxy@sha256:cf046abd3f6cbccccc69cc742533607235b756cb497f8d23d4b02f42fc223334`;
  - `user: "10001:10001"`, `read_only: true`, `cap_drop: [ALL]`, `security_opt: ["no-new-privileges:true"]`,
    `restart: unless-stopped`;
  - `tmpfs: ["/workspace:uid=10001,gid=10001,mode=0700"]`;
  - `secrets: [privatemode_api_key]`;
  - no `ports` and no `env_file`;
  - `command`: every argument in contracts/sidecar.md § Arguments, in order.

  Also:
  - top-level `secrets: {privatemode_api_key: {file:
    "${PII_DEPLOY_PRIVATEMODE_KEY_FILE:-${HOME}/.config/privatemode/api-key}"}}`;
  - on `main`: `depends_on: {privatemode: {condition: service_started, required: false}}`;
  - in `.env.example`: `COMPOSE_PROFILES` and `PII_DEPLOY_PRIVATEMODE_KEY_FILE`, saying the key file is
    mode `0644` inside a `0700` folder.
- [X] T037 [US2] Add the sidecar checks to `src/llm_pii_proxy/readiness.py` (research R4 and R17,
  data-model.md § Sidecar check states):
  - a TCP connect to the host and port of `confidential_url`, 1 s timeout, every 2 s;
  - `GET /v1/models` on the schedule in T034;
  - the expected models come from `confidential_model`, `media_ocr_model` and `media_vision_model`, for the
    features that are on;
  - `confidential_pass` and `media_conversion` are ok as in T034.

  Make T034 pass.
- [X] T038 [P] [US2] Add the stub Privatemode to `tests/container/stubs.py` (`python stubs.py privatemode
  8080`):
  - `GET /v1/models` lists `gpt-oss-120b`, `deepseek-ocr-2` and `glm-5.3-flash` as `data[].id`;
  - `POST /v1/chat/completions` answers a confidential-pass response that marks the made-up description;
  - `POST /v1/messages` records whether `thinking` was set, for US3;
  - `GET /recorded` lists the requests it saw.
- [X] T039 [US2] In `tests/container/compose.test.yaml`, override `privatemode`:
  - image `${PII_PROXY_IMAGE}`;
  - `entrypoint: ["python", "/stubs/stubs.py"]`, `command: ["privatemode", "8080"]`, which replaces the
    vendor arguments;
  - `stubs.py` mounted read-only;
  - `healthcheck: {disable: true}`;
  - its secret keeps the deployment's form, from a dummy key file the conftest writes;
  - its user, read-only root, capabilities and `/workspace` tmpfs stay as `compose.yaml` sets them.
- [X] T040 [P] [US2] Create `tests/container/test_sidecar.py`:
  - quickstart V3: `sidecar` and `confidential_pass` are ok; the goalkeeper request answers with
    `x-pii-proxy-scrubbed: CONTEXT=1`; `docker compose port privatemode 8080` fails;
  - quickstart V4: the confidential pass on without the profile makes main exit 2, naming both settings; a
    missing key file fails `up` with `bind source path does not exist`;
  - quickstart V6 (SC-005): `stop privatemode` turns `/ready` not ready within 10 s; the request gets 503
    with `retry-after: 5`; the stub Anthropic recorded nothing; after `start`, ready within 60 s;
  - FR-014, from `docker inspect` of `privatemode`: user `10001:10001`, read-only root, `CapDrop`
    `["ALL"]`, `no-new-privileges:true`, and `/workspace` a tmpfs with `uid=10001,gid=10001,mode=0700`.
- [X] T041 [P] [US2] Create `tests/container/test_key_absent.py` (quickstart V5, SC-004). Search for the dummy
  key in:
  - `docker inspect` of both containers;
  - `docker compose config`;
  - both containers' environment and logs;
  - `docker export` of main;
  - `docker save` of the image.

  Expect 0 hits.
- [X] T042 [P] [US2] Create `tests/container/test_sidecar_args.py` (research R13, contracts/sidecar.md).
  - Read the vendor image digest and the `command` from `compose.yaml`; don't duplicate them in the test.
  - Run the image with `--network none`, user `10001:10001`, read-only, all capabilities dropped, the
    workspace on tmpfs, and the dummy key mounted at `/run/secrets/privatemode_api_key`.
  - Pass: the log has `"msg":"Starting proxy"` and no `unknown flag`.
  - A key file at mode `0000` makes it exit with
    `failed to read API key file "/run/secrets/privatemode_api_key"`.

**Checkpoint**: US1 and US2 work. The confidential pass runs through the sidecar with no hand-run container.

---

## Phase 5: User Story 3 - Run Claude Code on Privatemode's models through the shim (Priority: P3)

**Goal**: the shim serves on its own port. It admits only clients holding the shim token, adds thinking
disabled where the request leaves thinking unset, and forwards to the sidecar without scrubbing.

**Independent Test**: with the shim and the sidecar on and Privatemode mocked:
- a messages request without `thinking` reaches Privatemode with thinking disabled;
- a request that sets `thinking` passes unchanged;
- a request without the token gets 401 and reaches nothing.

### Tests for User Story 3

- [X] T043 [P] [US3] Create `tests/integration/test_shim.py` against contracts/shim.md, with respx as
  Privatemode:
  - token: a missing or wrong token gets 401 (`authentication_error`, cause `shim token missing or wrong`),
    checked before the route, with nothing forwarded; with the right token, the forwarded request carries no
    `authorization` and no `x-api-key`;
  - the route table, row by row (POST `/v1/messages` with thinking absent or `null` → `"thinking":
    {"type": "disabled"}` added; thinking set, not JSON, not an object, or `content-encoding` set →
    unchanged; `count_tokens` and `GET /v1/models` unchanged; anything else → 404 `RouteNotFound`, cause
    `route not supported: <METHOD>`);
  - the query string is kept, hop-by-hop headers are dropped, and the rewrite uses `ensure_ascii=False`;
  - SSE is streamed back byte for byte;
  - a connect error or timeout gets 503 with `retry-after: 5` and `PrivatemodeUnavailable`, cause
    `Privatemode unreachable (<exception type>)`;
  - one log record per request at the answer's end: `method`, `path`, `status`, `headers_s`, `total_s` and
    `thinking_disabled`; no `headers_s` on the shim's own 401, 404 and 503; the token, any header value and
    any body never appear in the logs;
  - the start check: `python -m llm_pii_proxy.shim` exits 2 naming `PII_PROXY_SHIM_TOKEN` when the token is
    unset, and when it is shorter than 32 characters.
- [X] T044 [P] [US3] In `tests/unit/test_startup_decision.py`, add row 6: `shim_enabled` with `shim_token`
  unset or shorter than 32 characters refuses, naming `PII_PROXY_SHIM_TOKEN`, and the message never holds
  the value.
- [X] T045 [P] [US3] In `tests/unit/test_errors.py`, test `ShimUnauthorized`: status 401, type
  `authentication_error`.

### Implementation for User Story 3

- [X] T046 [P] [US3] In `src/llm_pii_proxy/errors.py`, add `class ShimUnauthorized(ProxyError)` with
  `status = 401` and `error_type = "authentication_error"`. Make T045 pass.
- [X] T047 [US3] Create `src/llm_pii_proxy/shim/__init__.py` (contracts/shim.md; the hand-run
  `privatemode-shim/shim.py` outside this repository did the rewrite, and the contract is the full spec).
  - `require_token(settings) -> str`: the shim's start check, shared by both entry points. With
    `shim_token` unset or shorter than 32 characters, call `logs.refuse` naming `PII_PROXY_SHIM_TOKEN`, never
    the value.
  - `create_shim_app(upstream_url: str, token: str) -> Starlette`:
    - compare `Authorization: Bearer <token>` with `hmac.compare_digest` before anything else;
    - remove `authorization` and `x-api-key` before forwarding;
    - the route table and the `thinking` rewrite;
    - drop hop-by-hop headers, keep the query string, stream the answer back raw;
    - `httpx` timeouts: connect 10 s, read 600 s;
    - answer its own errors with `ProxyError` classes;
    - one log record per request when the answer ends, with `extra` holding the fields above.

  Make T043 pass, except the entry-point case.
- [X] T048 [US3] Create `src/llm_pii_proxy/shim/__main__.py`: `logs.configure()`, `Settings()` inside
  `logs.refuse_on_startup_error()`, `require_token`, then `uvicorn.run(create_shim_app(settings.confidential_url, token),
  host=settings.host, port=settings.shim_port, log_config=None)`. `PII_PROXY_SHIM_ENABLED` is not read here.
  Make T043 pass fully.
- [X] T049 [US3] Wire the shim into `src/llm_pii_proxy/container.py` and `src/llm_pii_proxy/readiness.py`:
  - add the startup decision's row 6 by calling `require_token`;
  - serve `create_shim_app(settings.confidential_url, token)` on `0.0.0.0:<shim_port>` when `shim_enabled`
    (in the container, `confidential_url` is `http://privatemode:8080`);
  - readiness: `shim` is ok when its server runs and the sidecar is ok (data-model.md § Readiness report).

  Make T044 pass, and extend T015 and T014 with the shim server.
- [X] T050 [P] [US3] In `.env.example`, add `PII_PROXY_SHIM_ENABLED` and `PII_PROXY_SHIM_TOKEN`: generate it
  with `openssl rand -hex 32`; Claude Code sends it as `ANTHROPIC_AUTH_TOKEN`.
- [X] T051 [P] [US3] Create `tests/container/test_shim.py`, covering quickstart V7 over the network with the
  stub Privatemode:
  - no `thinking`: the stub saw `{"type": "disabled"}`, and the shim's record has
    `"thinking_disabled": true`;
  - `"thinking": {"type": "adaptive"}`: unchanged;
  - `GET /props`: 404, and nothing recorded by the stub;
  - no token, or a wrong one: 401, and nothing recorded;
  - shim off: an empty reply on its port;
  - shim on without a token: main exits 2, naming `PII_PROXY_SHIM_TOKEN`;
  - both detectors off, with the shim and the sidecar on (quickstart V2, last row; US1 scenario 4): ready;
    the proxy port gives an empty reply; the shim answers;
  - FR-020: the dummy shim token is found in none of: the sidecar's `docker inspect` and environment, both
    containers' logs, `docker export` of main, `docker save` of the image. Main's `docker inspect` and
    environment hold it, as research R18 accepts.

  Depends on T038 and T039.

**Checkpoint**: US1 to US3 work. A Claude Code project pointed at `127.0.0.1:8080` with `ANTHROPIC_AUTH_TOKEN`
runs on Privatemode's models.

---

## Phase 6: User Story 4 - Trust the image (Priority: P4)

**Goal**: CI lints, tests, builds both architectures, scans, and runs the container tests. A version tag
publishes the image with signed provenance and an SBOM, plus a `compose.yaml` pinned to its digest.

**Independent Test**: two builds of one commit list the same packages, and `gh attestation verify` passes
for the published digest that the release's `compose.yaml` names.

- [X] T052 [P] [US4] Create `scripts/release_compose.py` and `tests/unit/test_release_compose.py`. Usage:
  `release_compose.py <compose.yaml> <sha256:digest> <out>`.
  - Replace the one line whose stripped text is `build: .` with
    `image: ghcr.io/analitiq-ai/llm-pii-proxy@sha256:<64 hex>`, keeping its indentation.
  - Exit non-zero unless exactly one line matched, or when the digest isn't `sha256:` plus 64 lowercase
    hex characters.
- [X] T053 [US4] Create `.github/workflows/ci.yml` (research R11, contracts/release.md § Triggers):
  - Triggers: pull requests and pushes to `main`. `permissions: contents: read`. Every third-party action
    pinned by full commit SHA, with its version in a comment.
  - Job `test` (ubuntu-24.04): uv 0.9.1, Node 22, `poppler-utils`, `scripts/build-secret-detector.sh`, the
    ruff commands, and `uv run pytest`.
  - Job `image`: a matrix of `ubuntu-24.04` (amd64) and `ubuntu-24.04-arm` (arm64).
    - Build with buildx: `SOURCE_DATE_EPOCH` set to the commit time, `rewrite-timestamp=true`, the
      `REVISION`/`VERSION` build args, loaded locally, never pushed.
    - Scan with `trivy image --severity HIGH,CRITICAL --ignore-unfixed --exit-code 1`.
    - Run `uv sync` and `scripts/build-secret-detector.sh` (T032's in-process half needs both), then
      `PII_PROXY_IMAGE=<tag> uv run pytest -m container`.
  - Callable with `workflow_call`, for `snapshot.yml`.
- [X] T054 [US4] Create `.github/workflows/release.yml` (contracts/release.md § A release). Trigger: tags
  `v*.*.*`. Each step runs only after the one before passed:
  1. Refuse a tag whose commit is not an ancestor of `origin/main`.
  2. Build both architectures natively, as in `ci.yml`.
  3. Scan as `ci.yml` does.
  4. Generate an SPDX JSON SBOM with `anchore/sbom-action`. Rebuild without cache, and fail unless its
     package name and version pairs equal the SBOM's (SC-007).
  5. Push both by digest to `ghcr.io/analitiq-ai/llm-pii-proxy`, and merge a manifest list tagged
     `v<version>`.
  6. Attest build provenance and the SBOM with `actions/attest` on the digest.
  7. Write the release's `compose.yaml` with `scripts/release_compose.py`.
  8. Create a draft GitHub release with `compose.yaml`, `.env.example` (as `env.example`) and the SBOM,
     then publish it.

  Permissions: `contents: write`, `packages: write`, `id-token: write`, `attestations: write`.
- [X] T055 [P] [US4] Create `.github/workflows/snapshot.yml`. It runs weekly and on `workflow_dispatch`:
  - move the Dockerfile's `DEBIAN_SNAPSHOT` to the current day;
  - build and scan by calling `ci.yml` with `workflow_call`;
  - open a pull request when the package list changed.

  Permissions: `contents: write`, `pull-requests: write`, `actions: read`.
- [X] T056 [P] [US4] Create `.github/workflows/rescan.yml`. It runs weekly and on `workflow_dispatch`:
  - scan the latest release's image by digest with the same Trivy settings;
  - open an issue on a high or critical finding that has a fixed version.

  Permissions: `contents: read`, `issues: write`.
- [X] T057 [P] [US4] Create `.github/dependabot.yml` with weekly updates, one pull request per ecosystem:
  `uv` (`/`), `docker` (`/`, Dockerfile), `docker-compose` (`/`, the sidecar digest), `gomod`
  (`/sidecar/gitleaks`) and `github-actions` (`/`) (research R12).

**Checkpoint**: a pull request runs CI green. The first tag produces a verifiable release (quickstart V10,
after the admin settings in contracts/release.md § One-time repository settings).

---

## Phase 7: Polish & Cross-Cutting Concerns

- [X] T058 [P] Update `README.md`, following plan § Other changes, README item:
  - Install: lead with the release's `compose.yaml` and `.env`. Start with
    `docker compose up -d --wait --wait-timeout 90`, and say to run `docker compose logs main` when that
    fails. Keep the checkout install.
  - Setup: the lists and key files as `0644` inside owner-only folders; traces in the deployment's volume,
    read in the viewer; the shim token generated into `.env`, put in a Claude Code project's
    `ANTHROPIC_AUTH_TOKEN`, and exported in the shell for a checkout run.
  - Upgrade and roll back, as in quickstart.md.
  - Privatemode section: the sidecar replaces the hand-run `docker run`; from a checkout, a hand-run
    Privatemode container uses `127.0.0.1:8081:8080`.
  - Mermaid chart: the sidecar inside the deployment with no host port, and the shim with its token beside
    the proxy.
  - Configuration: the new settings and the `PII_DEPLOY_*` variables.
  - Features § Loopback only: the container's guarantee and its Docker requirement (Docker Engine 28.3.3 or
    later on Linux, SELinux labelling off).
  - Troubleshooting: the sidecar logging `failed to read API key file` means the key file is not mode `0644`
    inside a `0700` folder.
  - Limits: the shim path is not scrubbed.
  - Development: `uv run pytest -m container`.
- [X] T059 [P] In the repository's `CLAUDE.md`, add the container test command
  (`docker build -t llm-pii-proxy:dev . && PII_PROXY_IMAGE=llm-pii-proxy:dev uv run pytest -m container`),
  and the rule that the shim never scrubs.
- [X] T060 [P] In `specs/001-pii-scrubbing-proxy/quickstart.md`'s settings table, set the
  `PII_PROXY_CONFIDENTIAL_URL` default to `http://127.0.0.1:8081`.
- [X] T061 Record in `specs/024-container-deployment/research.md` the result of each plan § Not yet executed
  item as it was executed:
  - R1's signal test;
  - R5's snapshot build twice, a day apart;
  - R9's Linux `0644` read;
  - SC-001's image size, resident memory and time to ready on arm64 macOS;
  - R11 and R12 after the first pull request and release;
  - whether the sidecar's `GET /v1/models` fails when its attestation fails, the first time that happens.

  Mark each one **Verified** or write what failed.
- [X] T062 Run `uv run ruff check src tests scripts`, `uv run ruff format --check src tests scripts`,
  `uv run pytest`, and `docker build -t llm-pii-proxy:dev . && PII_PROXY_IMAGE=llm-pii-proxy:dev uv run
  pytest -m container`. All must pass.
- [X] T063 Hand the manual quickstart checks to the developer; they need the real key, Claude Code or a
  release, and the agent never reads the key:
  - V3 and V6 with the real sidecar;
  - V7 with a Claude Code project for a day (SC-006 on `total_s`);
  - V8 (restart Docker);
  - V10 after the first release.

---

## Dependencies & Execution Order

### Phase Dependencies

- Setup (T001–T003): none.
- Foundational (T004–T008): after Setup. Blocks every story.
- US1 (T009–T032): after Foundational.
- US2 (T033–T042): after US1. It extends `container.py`, `readiness.py`, `compose.yaml` and the container-test
  harness.
- US3 (T043–T051): after US1. Its in-process tasks (T043–T050) don't need US2; its container test (T051) needs
  US2's stub Privatemode (T038, T039).
- US4 (T052–T057): after US1 (it builds the Dockerfile and runs the container tests). Nothing in US1 to US3
  depends on it.
- Polish (T058–T063): after the stories it documents.

### Within Each Story

- Tests first; they fail before implementation.
- Same-file tasks run in ID order:
  - `__main__.py`: T008 → T018 → T019;
  - `container.py`: T022 → T023 → T035 → T049;
  - `readiness.py`: T020 → T037 → T049;
  - `compose.yaml`: T025 → T036;
  - `.env.example`: T025 → T036 → T050;
  - `stubs.py`: T026 → T038;
  - `compose.test.yaml`: T027 → T039;
  - `test_startup_decision.py`: T013 → T033 → T044;
  - `test_readiness.py`: T014 → T034.

### Parallel Opportunities

- Setup: T002 and T003.
- Foundational: T004 and T006, then T005 and T007.
- US1 tests: T009–T015 together. Then T016, T017 and T021 together, while T018 → T019 and T020 → T022 → T023
  run in order. The container tests T028–T032 run together after T027.
- US2: T033 and T034, then T036 and T038, then T040–T042.
- US3: T043–T045 together, then T046 and T050.
- US4: T052, T055, T056 and T057 together; T053 before T054.
- Polish: T058–T060 together.

---

## Parallel Example: User Story 1

```bash
# Tests first, together:
Task: "T009 cancellation test in tests/integration/test_secret_detector.py"
Task: "T010 offline email test in tests/unit/test_presidio_detector.py"
Task: "T011 size-cap tests in tests/unit/test_file_tap.py"
Task: "T013 startup decision tests in tests/unit/test_startup_decision.py"
Task: "T014 readiness tests in tests/integration/test_readiness.py"

# Then independent fixes, together:
Task: "T016 cancellation fix in src/llm_pii_proxy/detection/gitleaks.py"
Task: "T017 offline suffix list in src/llm_pii_proxy/detection/presidio.py"
Task: "T021 health command in src/llm_pii_proxy/health.py"
```

---

## Implementation Strategy

### MVP First (User Story 1)

1. Phases 1 and 2.
2. Phase 3 (US1): the repository's `compose.yaml` (`build: .`) runs the scrubbing proxy in a container,
   replacing the hand-started proxy and viewer.
3. Stop and validate: quickstart V1, V2, V4 (US1 rows) and V11.

### Incremental Delivery

1. US1: the proxy in a container (MVP).
2. US2: the sidecar replaces the hand-run Privatemode container.
3. US3: the shim replaces the hand-run shim; the Claude Code project gets `ANTHROPIC_AUTH_TOKEN`.
4. US4: CI and releases; a developer then needs no checkout.

---

## Notes

- `[P]` tasks touch different files and depend on no unfinished task.
- Each task cites the contract or research entry that holds its full rule. Read it before starting.
- Commit only when the user asks.
