# Feature Specification: Per-developer container deployment

**Feature Branch**: none yet (no issue: the codeworks planner is not set up in this repo)

**Created**: 2026-12-02

**Status**: Draft

**Input**: User description: "Run llm-pii-proxy as a per-developer container. One main image holds the
scrubbing proxy with Presidio and the gitleaks secret detector, plus the Privatemode thinking shim; each can be
switched on or off. The Privatemode proxy runs as an optional sidecar that can also be switched on or off."

Decided with the user (2026-12-02): one deployment per developer machine; a shared or team proxy stays out of
scope. The session id is chosen by the client, so on a shared proxy one user could have another user's
placeholders restored to real values.

Today the proxy, the shim and the trace viewer run as processes started by hand, and stop when the shell or
session that started them ends. The Privatemode proxy is a container started by hand, with its API key in its
command line and no restart policy. The shim is a script outside this repository.

## Clarifications

### Session 2026-12-02

- Q: Which repository holds the source, runs CI and publishes the image? → A: `analitiq-ai/llm-pii-proxy`,
  this repository; images go to `ghcr.io/analitiq-ai/llm-pii-proxy` (replaces the earlier choice of
  `kirill-andr/llm-pii-proxy`).
- Q: When is an image published? → A: Only for a version tag (for example `v1.4.0`); every other commit is
  built and scanned, not published.
- Q: How strict is the sidecar about NVIDIA attestation certificates? → A: Reject a revoked certificate at
  once (no grace period); still accept one when NVIDIA's revocation service can't be reached. Other sidecar
  options stay as today.
- Q: Does the trace viewer get its own switch? → A: No; it runs whenever tracing is on.
- Q: Add a metrics endpoint? → A: No; counts stay in the logs, the scrub header and the readiness report.
- Q: How does a developer get the deployment? → A: Each release carries a deployment file pinned to that
  release's image digest; no checkout needed. The repository's copy builds from the checkout, for development.
- Q: Does SC-006 count Privatemode's own failures (429, 502)? → A: No; it measures the checks Privatemode
  answers, and its failures are reported separately.
- Q: Does the proxy's default Privatemode address change from 8080 to 8081? → A: Yes; the default becomes
  `127.0.0.1:8081`, where the README's hand-run Privatemode container listens, and the README matches.
- Q: Are logs JSON when the proxy runs from a checkout too? → A: Yes; JSON everywhere, one format.
- Q: (planning) With the shim in the main container, its host port stays reserved when it is off. Keep two
  containers? → A: Yes; the shim is switched by a plain setting, and a port whose server is off answers
  nothing.
- Q: (critique) Publish the sidecar on `127.0.0.1:8081` for other local tools? → A: No. A web page can reach a
  published loopback port by DNS rebinding and spend the developer's Privatemode key. The sidecar publishes no
  port, and the shim requires a token that only the developer's clients hold.
- Q: (critique) Mount host folders into the containers? → A: No. Traces stay in Docker's own storage with a
  size cap, the shim token is a setting in `.env`, and the lists and key files are mounted as single
  read-only files, readable by all inside an owner-only folder. The containers then need no per-developer
  user number on any OS.

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Run the scrubbing proxy as a container (Priority: P1)

A developer starts the proxy with one command and points Claude Code at `127.0.0.1:8787`, as today. The
container restarts with Docker, reports whether it is ready, and scrubs exactly as the proxy run from a
checkout does. Local personal-data detection and secret detection are each on by default and can each be
switched off.

**Why this priority**: it removes the hand-started processes that stop with the session that started them,
and every other story runs in this container.

**Independent Test**: start the main container with default settings and no sidecar. The readiness report
says ready, and Claude Code's health check (`HEAD /api/hello`) through the proxy returns 200; a messages request holding a made-up email, phone number and API key reaches a
mocked upstream with placeholders only; the published port answers on `127.0.0.1` and on no other host
address.

**Acceptance Scenarios**:

1. **Given** default settings, **When** the developer starts the deployment, **Then** the proxy listens on
   host `127.0.0.1:8787` only and reports ready once the secret detector runs and the detection model is
   loaded.
2. **Given** personal-data detection switched off, **When** the container starts, **Then** the detection
   model is not loaded, the readiness report and the startup log say it is off, and secrets are still
   scrubbed.
3. **Given** secret detection switched off, **When** the container starts, **Then** the secret detector
   process is not started, the readiness report and the startup log say it is off, and personal data is still
   scrubbed.
4. **Given** both local detectors switched off, **When** the container starts, **Then** the proxy is not
   served, and its port answers nothing; the container runs the shim if it is on, and refuses to
   start, naming the settings, if no component is on.
5. **Given** a running deployment, **When** Docker or the machine restarts, **Then** the containers come back
   without manual steps, and a conversation in progress needs a new conversation (the mapping is lost, as
   today).
6. **Given** the operator lists file on the host, **When** the container starts, **Then** it reads the lists
   from that file without being able to change it. With tracing on, traces go to the deployment's own
   storage inside Docker, are kept across restarts and upgrades, and are read in the viewer.

---

### User Story 2 - Switch the Privatemode sidecar on or off (Priority: P2)

A developer who has a Privatemode API key switches the sidecar on and puts the key in a file. The
confidential pass and media conversion then work without starting anything by hand. The key is never visible
outside the sidecar.

**Why this priority**: the confidential pass, media conversion and the shim all need Privatemode; today it is
a container started by hand, and its key can be read from its configuration.

**Independent Test**: switch the sidecar and the confidential pass on, with a key file. A request with a
made-up identifying description has that description replaced; inspecting both containers' configuration,
environment and logs finds no key; the sidecar has no host port.

**Acceptance Scenarios**:

1. **Given** the sidecar switched on with a key file, **When** the deployment starts, **Then** the main
   container reports ready only when the sidecar answers and serves the models the switched-on features use.
2. **Given** the confidential pass, media conversion or the shim switched on and the sidecar switched off,
   **When** the deployment starts, **Then** the main container refuses to start with a message naming the
   feature and the sidecar setting.
3. **Given** the sidecar stops while the deployment runs, **When** a request needs Privatemode, **Then** it
   fails with 503 and nothing is forwarded, and the readiness report turns not ready.
4. **Given** the key file is missing or unreadable, **When** the deployment starts, **Then** the sidecar exits
   with a message naming the file, never its content, and the main container does not become ready.

---

### User Story 3 - Run Claude Code on Privatemode's models through the shim (Priority: P3)

A developer points a Claude Code project at the shim (`127.0.0.1:8080`) to use Privatemode's open-weights
models as the working model, including for auto mode's safety checks. The shim adds "thinking disabled" to
messages requests that leave thinking unset, so the model answers the check instead of spending its whole
token budget thinking. This path does not scrub: the content goes to Privatemode's confidential environment
as it is. Only a client that sends the developer's shim token can use it.

**Why this priority**: it is in daily use today (690 requests in one day through the hand-started shim), and
it fails whenever the shim's session ends.

**Independent Test**: with the shim and the sidecar on and Privatemode mocked, a messages request without a
thinking field reaches Privatemode with thinking disabled; a request that sets thinking reaches it unchanged;
a request without the token gets 401 and reaches nothing; the shim's port is not the scrubbing proxy's port.

**Acceptance Scenarios**:

1. **Given** the shim switched on, **When** a messages request arrives with no thinking field, **Then** it is
   forwarded with thinking disabled, and the log line says so.
2. **Given** a messages request that sets thinking, a body that is not JSON, or a compressed body, **When** it
   arrives, **Then** it is forwarded unchanged.
3. **Given** a request to a route Claude Code does not use, **When** it arrives, **Then** the shim answers 404
   and forwards nothing.
4. **Given** the shim switched off, **When** the deployment starts, **Then** the shim is not started, and its
   port answers nothing.
5. **Given** a request without the shim token or with a wrong one, **When** it arrives, **Then** the shim
   answers 401 and forwards nothing; its log line has the route and status, never the token.

---

### User Story 4 - Trust the image (Priority: P4)

A developer, or a reviewer at their company, can tell what the image contains and that it was built from this
repository's reviewed sources.

**Why this priority**: the proxy sees every prompt in plain text; an image nobody can verify defeats the
point. It follows the stories that make the image useful.

**Independent Test**: build the image twice from the same commit and compare their dependency lists; check
the published image's signature and dependency list against the commit it names.

**Acceptance Scenarios**:

1. **Given** a pull request or a commit on the default branch, **When** CI runs, **Then** it lints, runs the
   test suite, builds the image for amd64 and arm64 and scans it for known vulnerabilities; it publishes
   nothing.
2. **Given** a scan finding of high or critical severity that has a fixed version, **When** CI runs, **Then**
   the build fails.
3. **Given** the image, **When** it starts, **Then** it downloads nothing: the detection model, the secret
   detector and all dependencies are in the image at pinned versions.
4. **Given** a version tag (for example `v1.4.0`) on a commit of the default branch, **When** CI runs,
   **Then** the image is published under that version as a public package of
   `github.com/analitiq-ai/llm-pii-proxy` (`ghcr.io/analitiq-ai/llm-pii-proxy`), addressed by digest, with its
   signature and dependency list, and the release carries a deployment file pinned to that digest. No other
   build is published.

### Edge Cases

- The confidential pass, media conversion or tracing switched on with both local detectors off: they work
  only inside the scrubbing proxy, so the container refuses to start, naming the settings.
- A host port already in use: the deployment fails to start, naming the port.
- Run from a checkout, a trace directory not owned by the developer: the proxy refuses to start, as today,
  naming the directory and the owner it requires.
- The trace storage reaches its size limit: the oldest trace files are deleted first.
- The Privatemode image changes a default (the help text says the API key fallback default "will change to
  never"): the deployment sets every behaviour it depends on explicitly, so an image update does not change it.
- The sidecar's attestation fails: requests through it fail, and features that need it are not ready.
- The proxy from a checkout and the container are both started: the second fails on the port, naming it.
- A developer upgrades the image while a conversation is in progress: the mapping is lost, as on any restart.
- The shim switched on, or started from a checkout, with no shim token or one shorter than 32 characters: it
  refuses to start, naming the setting.
- The main container can't read the lists file (on Linux, a file only its owner can read): it refuses to
  start, naming the file, the setting that points to it, and the fix.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: One main image provides the scrubbing proxy, the trace viewer and the shim. The Privatemode
  proxy runs as a separate sidecar from the vendor's image, pinned by digest.
- **FR-002**: Each of these is switched on or off by its own setting: personal-data detection (default on),
  secret detection (default on), the shim (default off), the sidecar (default off), plus the existing
  confidential pass, media conversion and tracing settings (default off). The trace viewer has no switch of
  its own: it runs whenever tracing is on.
- **FR-003**: A component switched off is not loaded or started. The startup log and the readiness report
  list which components are on.
- **FR-004**: The proxy never forwards a request that no local detector has scrubbed. With both local
  detectors off, the scrubbing proxy is not served: its port answers nothing. The container still runs the
  shim if it is on, and refuses to start when no component is on.
- **FR-005**: Every port the deployment publishes binds to `127.0.0.1` on the host. Nothing listens on another
  host address, whatever the settings. Run from a checkout, the proxy keeps accepting only a loopback bind
  address, as today; only in the container may it bind the container's own interface.
- **FR-006**: The scrubbing proxy and the shim never share a port. The shim never scrubs, and the scrubbing
  proxy never sends the working conversation to Privatemode. The scrubbing proxy reaches the sidecar
  directly, never through the shim: its calls (`POST /v1/chat/completions`) are not a route the shim forwards.
- **FR-007**: The shim forwards a request only when it carries the shim token (`Authorization: Bearer
  <token>`); any other gets 401 and is not forwarded. It forwards only the routes Claude Code uses:
  `POST /v1/messages`, `POST /v1/messages/count_tokens` and `GET /v1/models`. Any other request gets 404 and
  is not forwarded. It removes the token before forwarding. It adds `thinking: disabled` only to
  `POST /v1/messages` requests with an uncompressed JSON body that sets no thinking, and forwards the rest
  unchanged. It logs one line per request, when the answer ends: method, path, status, time to headers, total
  duration, and whether it changed the request; never a body or the token.
- **FR-008**: The sidecar publishes no host port: only the main container reaches it. Every request to
  Privatemode in the deployment comes from the scrubbing proxy or from the token-checked shim.
- **FR-009**: The Privatemode API key is read by the sidecar from a secret file. It never appears in either
  container's command line, environment or logs, in the main container's filesystem, or in an image.
- **FR-010**: The sidecar sets every option the deployment relies on explicitly: it always adds the key to
  forwarded requests; it keeps a prompt cache, with a new salt at each start; it rejects a revoked NVIDIA
  attestation certificate at once, and accepts a certificate whose status NVIDIA's revocation service can't
  give; it logs one JSON record per line. Request dumping is never on.
- **FR-011**: The main container reports liveness and readiness without contacting Anthropic. Ready means every
  switched-on component works: the secret detector runs, the detection model is loaded, and the sidecar
  answers with the models the switched-on features use.
- **FR-012**: The main container refuses to start when a switched-on feature needs the sidecar and the sidecar
  is switched off, naming both settings.
- **FR-013**: The proxy, the shim and the viewer log one JSON record per line, in the container and when run
  from a checkout alike. Logs carry counts, categories, routes, statuses and durations only: never a body, a
  detected value, the mapping or the key. There is no metrics endpoint.
- **FR-014**: The containers run as a non-root user, with a read-only root filesystem, no added privileges and
  no privilege escalation. Only the trace storage, the sidecar's workspace (where it records the manifests
  it verified) and temporary space are writable.
- **FR-015**: The image is built from pinned inputs only: base images by digest, Python dependencies from the
  lock file, the detection model at a fixed version, the secret detector from pinned toolchain and module
  versions. It downloads nothing at startup.
- **FR-016**: On every pull request and default-branch commit, CI lints, runs the tests, builds the image for
  amd64 and arm64 and scans it, and fails on a high or critical finding that has a fixed version. Only a
  version tag on a default-branch commit publishes an image, signed and with its dependency list. Dependency
  updates for the lock file, the base images and the Privatemode digest arrive as automated pull requests.
- **FR-017**: The deployment restarts its containers when Docker starts, unless the developer stopped them.
- **FR-018**: Running the proxy from a checkout (README § Install) stays supported, with the same settings,
  except that its default Privatemode address becomes `127.0.0.1:8081`, and the README's instructions for a
  hand-run Privatemode container use that port. The shim keeps 8080, takes its token from the same setting, and refuses to start without it.
- **FR-019**: Each release carries a deployment file that pins the release's image by digest. With that file
  and the developer's settings, one command starts the deployment, without a checkout. The deployment file in
  the repository builds the image from the checkout instead, for development.
- **FR-020**: The shim token is a random value the developer generates once and sets in the deployment's
  settings file, from which it reaches the main container only. It never appears in a command line, log,
  image or the deployment file, and never reaches Privatemode.
- **FR-021**: No host folder is mounted into either container. In the container, traces are kept in storage
  Docker manages for the deployment: they survive restarts and upgrades, and are deleted with the
  deployment's data. Trace storage has a size limit (default 1 GB), checked at least every 5 minutes, beyond
  which the oldest trace files are deleted, in the container and from a checkout alike. The lists file and the
  key file are each mounted as a single read-only file, and the containers run as a fixed user.

### Key Entities

- **Component switch**: a setting that turns one component on or off: personal-data detection, secret
  detection, the shim, the sidecar, the confidential pass, media conversion, tracing.
- **Main container**: runs the scrubbing proxy when a local detector is on, the shim when it is on, and the
  trace viewer when tracing is on.
- **Sidecar**: the Privatemode proxy; the only holder of the API key. Not the gitleaks process README calls a
  sidecar: here that is the secret detector, inside the main container.
- **Readiness report**: which components are on, and whether each works; no content.
- **Shim token**: a random secret the developer sets once in the deployment's settings file; the shim's
  clients send it, and the shim removes it before forwarding.
- **Trace storage**: where the container keeps trace files; Docker manages it, the viewer reads it, and its
  size limit and age limit delete old files.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: With the image present, the deployment is ready to scrub within 60 s of the start command, in
  every switch combination.
- **SC-002**: For every switch combination CI tests, no published port answers on a host address other than
  `127.0.0.1`.
- **SC-003**: The existing test suite and the end-to-end check pass against the container with the same
  results as against the proxy run from a checkout.
- **SC-004**: The API key is found in 0 places outside the sidecar's secret file: either container's
  configuration, environment, logs or filesystem, or an image layer.
- **SC-005**: With a feature that needs Privatemode on and the sidecar stopped, 0 requests needing Privatemode
  are forwarded, and the readiness report says not ready within 10 s.
- **SC-006**: Through the shim, 95% of the auto-mode safety checks Privatemode answers get a verdict in under
  5 s, from the shim receiving the check to the end of the answer, on sessions with transcripts up to 250 KB. Without it they took 18 to 28 s and timed out. Checks
  Privatemode refuses or fails (429, 5xx) are reported separately and not counted.
- **SC-007**: Two builds of the same commit list the same dependencies at the same versions.

## Assumptions

- **Amends spec 001.** Spec 001 assumes "Claude remains the working model" and puts running Claude Code on
  Privatemode's own models out of scope. This spec adds that path through the shim only, without scrubbing:
  the content reaches Privatemode's confidential environment as it is. The scrubbing endpoint still serves
  Claude only, and Privatemode stays a detection service for it.
- **Changes how "loopback only" holds.** README § Features requires the proxy to listen only on a loopback
  address. In the container, the guarantee comes from publishing ports on `127.0.0.1` only (FR-005), checked
  in CI (SC-002).
- One developer per deployment; a shared or team deployment stays out of scope (see Input).
- Docker Desktop on macOS, or Docker Engine 28.3.3 or later on Linux with its default firewall rules
  (`DOCKER_INSECURE_NO_IPTABLES_RAW` unset, no `nat-unprotected` gateway mode) and its SELinux labelling off (Docker CE's default; with it on, a mounted home file can't be read whatever its mode); Compose 2.38 or later;
  amd64 or arm64.
  Older engines let hosts on the local network reach a container's servers by its address, published or not,
  and 28.2.0 to 28.3.2 could expose ports published on `127.0.0.1`. Docker Desktop keeps its containers in a
  VM and is not affected.
- The Privatemode proxy image stays the vendor's build, pinned by digest; this repository does not build it.
  It has no shell and no health check of its own, and runs as root unless told otherwise (checked
  2026-12-02, v1.64.0). So the main container's readiness is what tells whether it answers, and the
  deployment sets its user (FR-014).
- This repository (`github.com/analitiq-ai/llm-pii-proxy`) holds the source, runs CI and publishes the image,
  so CI publishes and signs with the repository's own credentials, and no other account's token is needed.
  It has no CI today.
- Default host ports stay 8787 (proxy), 8080 (shim) and 8765 (viewer), each configurable. The sidecar
  publishes none.
- Two containers: the main one (proxy, shim, viewer) and the sidecar. Docker keeps a container's published
  host ports reserved while it runs, so the main container holds 8787, 8080 and 8765 even when the proxy, the
  shim or the viewer is off. A port whose server is off closes each connection without an answer (checked on
  Docker Desktop 29.9). Decided with the user
  (2026-12-02), over a separate shim container or an extra deployment file per switch.
- The sidecar has no host port and the shim needs the shim token, so neither a local program nor a web page
  (by DNS rebinding) can spend the developer's Privatemode key without that token. Tools other than Claude
  Code lose the direct Privatemode access a hand-run container on 8081 gave them. Decided with the user
  (2026-12-02); the shim stays restricted to Claude Code's routes.
- The mapping lives in memory only; losing it on restart stays acceptable (spec 001).
- The containers run as a fixed user and read the developer's two files (lists, key) through permission for
  all users: each file is readable by all (`0644`) inside a folder only the developer can open (`0700`), so
  other users on the machine are kept out by the folder. This works the same on macOS and Linux, with no
  per-developer user setting. Decided with the user (2026-12-02), over mounting host folders, putting the lists
  in a setting (`.env` treats ` #` as a comment and cut a value in a test) or building them into an image (the
  image is public).
