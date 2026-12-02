# Research: Per-developer container deployment

"Verified" means executed on 2026-12-02 on this machine (Docker Desktop 29.9.3, linux/arm64 VM, Compose
v5.7.1). Everything else is from the cited documentation and is **not yet executed**; the tasks that build it
execute it.

## R1 — One process serves the proxy, the shim and the viewer

**Decision**: the image's entry point, `python -m llm_pii_proxy.container`, runs one asyncio loop holding one
`uvicorn.Server` per switched-on server (proxy, shim, viewer) plus the readiness server (R4). When any server
ends, the others are told to exit and the process exits non-zero, so Docker's restart policy restarts the
container whole. SIGTERM and SIGINT are handled once, by the entry point, and set `should_exit` on every
server: each server is a `uvicorn.Server` subclass whose `capture_signals` is a null context, since several
servers each installing handlers in one loop would leave only the last one stopped (uvicorn 0.54,
`server.py:332`). **Verified** by the entry point's tests (§ Execution record).

**Rationale**: the spec fixes two containers (main and sidecar) and a plain setting per switch (spec
Clarifications). One process keeps the main container's failure mode simple: it is up or it restarts.

**Alternatives**: a process supervisor (supervisord, s6) adds a dependency and a second failure model; one
container per server was offered and declined (spec Assumptions).

## R2 — Binding inside the container, loopback outside

**Decision**: `Settings.host` keeps its loopback-only validator, unchanged. The container entry point binds
`0.0.0.0` itself, not through `Settings`, and refuses to start unless `/etc/llm-pii-proxy/image` exists, a
marker the Dockerfile writes. The host side is closed by publishing every port as `127.0.0.1:<port>:<port>`
(FR-005). The same port number is used inside and outside, so the viewer's `Host` check
(`viewer/app.py`, `127.0.0.1:<port>` or `localhost:<port>`) keeps working when a port is changed.

**Rationale**: Docker forwards a published port to the container's interface, so a server bound to the
container's loopback is unreachable. Keeping the non-loopback bind out of `Settings` means a checkout run can't
be configured into it (FR-005).

**Docker requirement**: publishing on `127.0.0.1` keeps other machines out on Docker Desktop, whose containers
sit in a VM, and on Docker Engine 28.3.3 or later on Linux with its default firewall rules. Engines before 28
let a host on the local network route to a container's address and reach any of its ports, published or not;
28.2.0 to 28.3.2 could expose ports published on `127.0.0.1`; `DOCKER_INSECURE_NO_IPTABLES_RAW` or the
`nat-unprotected` gateway mode bring the old behaviour back (Docker Engine 28 release notes). Inside the
container every server binds `0.0.0.0` and the sidecar adds the key, so this is a stated prerequisite (spec
Assumptions, quickstart) rather than something the deployment can check.

**Alternatives**: a `PII_PROXY_IN_CONTAINER` setting: anyone can set an environment variable on a checkout run.

## R3 — The sidecar switch is a Compose profile

**Decision**: the sidecar service has `profiles: [privatemode]`; the developer switches it on with
`COMPOSE_PROFILES=privatemode` in `.env`. The main service gets the same value as `COMPOSE_PROFILES:
${COMPOSE_PROFILES:-}` in its `environment` and `depends_on: privatemode: {condition: service_started, required: false}`. The entry
point refuses to start when the confidential pass, media conversion or the shim is on and `privatemode` is not
in that list (FR-012), naming the feature's setting and `COMPOSE_PROFILES=privatemode`. A sidecar that is on but
not answering is a readiness matter (R4), never a refusal, because Docker restarts containers in no particular
order after a reboot.

**Verified**: with the profile off, the main service starts alone and `privatemode` does not resolve; with it
on, Compose starts the sidecar first and the name resolves; `${COMPOSE_PROFILES}` set in `.env` reaches the
main container's environment; with every service behind an inactive profile, `docker compose up` prints
`no service selected`.

**Limit**: a profile given only as `--profile privatemode` on the command line is not seen by the main
container, which then refuses to start. The quickstart uses `.env` only.

## R4 — Readiness

**Decision**: the entry point serves `GET /live` and `GET /ready` on `127.0.0.1:8790` inside the container,
never published (contracts/readiness.md). One background task runs the checks below and keeps the latest
result; `/ready` returns it and does no work itself. Docker's `HEALTHCHECK` runs `python -m
llm_pii_proxy.health`, which reads `/ready` with `urllib` and exits 0 or 1; `docker compose ps` shows the
result. Checks:

| Component | Check | Interval |
|---|---|---|
| personal-data detection | engine built at startup | once |
| secret detection | `SecretDetector.detect(["readiness probe"])` answers; no timeout of its own, the detector's call timeout (10 s) bounds it; like a request, it respawns a process that died | 10 s |
| each server | `uvicorn.Server.started` and not `should_exit` | 2 s |
| sidecar reachable | TCP connect to the sidecar's host and port, 1 s timeout | 2 s |
| sidecar serves the models | `GET /v1/models` through the sidecar lists every model a switched-on feature uses | 60 s, and every 2 s until it first passes |

**Rationale**: SC-005 asks for not-ready within 10 s of the sidecar stopping; a local TCP connect every 2 s
does that without traffic to Privatemode. The models call reaches Privatemode (the sidecar forwards it,
verified in R6), so it runs once a minute: attestation or key failures surface within a minute, and the
first-request path still fails closed with 503 (spec 001) in between.

The secret-detection probe has no timeout of its own. An outer timeout would cancel `SecretDetector._call`
between writing the probe and reading its answer (`CancelledError` is not among the errors it handles), so the
next real request would read the probe's answer, see the wrong id and fail with 503. `_call` now kills the
process when cancelled, which also covers shutdown (plan § Other changes). The probe waits for the detector's
lock like a request, so a long request delays it without failing it.

**Alternatives**: a health check in the sidecar: the vendor image has no shell (spec Assumptions); probing
`/v1/models` every 2 s: about 43,000 Privatemode calls a day for nothing.

## R5 — Base image, OS packages and reproducibility

**Decision**: `python:3.13-slim-trixie`, pinned by digest, for every stage. OS packages (`poppler-utils` at
run time; `curl` and `ca-certificates` in the build stage) come from `snapshot.debian.org` at a pinned
timestamp, through apt's snapshot support (`apt-get -o APT::Snapshot=<timestamp> update`). The build sets
`SOURCE_DATE_EPOCH` to the commit time and uses BuildKit's `rewrite-timestamp`, so layers do not carry build
time. SC-007 compares the package lists (SBOM name and version pairs) of two builds of one commit, not their
digests.

**Rationale**: with the base by digest, apt by snapshot, Python from `uv.lock` (hashes included, the spaCy
model wheel too: `uv.lock` line 313), and Go plus modules by checksum (R7), every input is pinned (FR-015).
Byte-identical images are not required by the spec and depend on BuildKit details outside this repository.

**Alternatives**: pinning `poppler-utils=<version>` against the live mirror breaks when Debian replaces it
after a point release; distroless Python has no `pdftoppm`.

**Cost**: a security fix in an OS package needs a snapshot bump by hand. The scan (R11) fails CI when one is
available, so the bump is prompted.

## R6 — Sidecar hardening

**Decision**: the sidecar runs as `10001:10001` (R9), read-only root filesystem, `cap_drop: [ALL]`,
`no-new-privileges`, workspace on a `tmpfs` owned by that user, and these arguments (FR-010):

```
--api-key @/run/secrets/privatemode_api_key   --api-key-fallback always
--disable-prompt-cache=false                  --prompt-cache-salt random
--nvidia-ocsp-allow-unknown=true              --nvidia-ocsp-revoked-grace-period 0
--log-format json                             --dump-requests=false
--workspace /workspace
```

**Verified** (image v1.64.0, no key): as UID 65532, read-only, all capabilities dropped, `no-new-privileges`,
workspace on tmpfs, it starts, serves `GET /v1/models` (401 upstream without a key) and logs JSON with method,
path and client address, no body. With `--api-key @<missing file>` it exits with `failed to read API key
file "<path>"`, never content. The help text documents each flag above; `--api-key-fallback` defaults to
`always` with a warning that the default will change to `never`, hence set explicitly.

**Decision on the workspace**: not persisted. It holds the manifests the sidecar verified; the sidecar fetches
and verifies them again at each start.

## R7 — Secret detector in the image

**Decision**: a build stage runs the existing `scripts/build-secret-detector.sh` (pinned Go 1.27.4 by SHA-256,
`GOFLAGS=-mod=readonly`, `-trimpath`) with `CGO_ENABLED=0`, and the run stage copies only the binary to
`/opt/llm-pii-proxy/gitleaks-sidecar`, with `PII_PROXY_SECRET_DETECTOR_PATH` pointing at it. The startup
version check (`PINNED_GITLEAKS_VERSION`) applies unchanged.

**Rationale**: one place pins the Go toolchain and its checksums, for checkout builds and the image alike. The
script already maps `Linux-x86_64` and `Linux-aarch64`.

## R8 — No network at run time (fold-in fix)

**Finding (verified)**: Presidio's email recognizer calls `tldextract.extract`, whose default extractor fetches
the public suffix list from the internet on first use and caches it under `~/.cache`; this machine has that
cache (`~/.cache/python-tldextract/…tldextract-5.4.0`). So the proxy already makes a network call outside
Anthropic and Privatemode today, and in a read-only container it would fail to cache and fetch again.

**Decision**: `build_engine()` sets `tldextract.tldextract.TLD_EXTRACTOR = TLDExtract(suffix_list_urls=(),
cache_dir=None)`: the suffix list bundled with the pinned `tldextract`, no fetch, no cache. **Verified** with
sockets blocked: `extract("mail.example.co.uk")` returns suffix `co.uk`. Applies to checkout runs too (FR-018),
and makes detection depend only on pinned inputs.

## R9 — No host folders; a fixed user

**Verified** (Docker Desktop for Mac, virtiofs): a bind-mounted host directory appears owned by whatever UID the
container runs as (UID 1000 and UID 501 each saw themselves as owner of the same `0700` directory). On Linux,
ownership is the host's numeric UID, so a container running as anyone but the developer can't read the
developer's `0600` files or pass the trace directory's owner check (`file_tap.py`, owner must equal the
process UID). Running as the developer would need a per-developer setting on Linux only.

**Decision** (with the user): both containers run as `10001:10001`, also the image's `USER`, and no host
folder is mounted (FR-021):
- Traces: the named volume `traces` at `/traces`. The image creates `/traces` owned by `10001`, mode `0700`,
  and Docker gives a new volume that owner and mode, so `FileTap.open` passes. **Verified** (Compose v5.7.1,
  Docker Desktop 29.9, read-only root filesystem, all capabilities dropped): `10001 10001 700 /traces`,
  writable. A volume lives inside Docker, so this holds on Linux too.
- Retention: the existing sweep (`trace_ttl_h`, 24 h) also deletes the oldest files, by modification time,
  until their total is under `trace_max_mb` (1024). It runs every 5 minutes instead of hourly, so the
  volume can't grow far past the cap. A trace write that fails is dropped and never fails a request
  (`tracing/record.py`), so a full disk costs traces, not requests.
- Lists file and key file: mounted read-only as single files, mode `0644` inside a `0700` folder. The
  container reads them through the permission for all users; on the host the folder keeps other users out.
  Only the file is mounted, so the folder's mode doesn't reach the container. **Not yet executed** on Linux
  (Docker Desktop maps ownership, so it can't show this): the container test on the Linux runner. With
  Docker's SELinux labelling on (`--selinux-enabled`, which some distribution packages set), a mounted home
  file is blocked whatever its mode; the spec assumes it off, Docker CE's default (Docker's documentation, not
  executed).
- Shim token: a setting in `.env` (R18).

**Alternatives**:
- Run as the developer (`PII_DEPLOY_UID`/`PII_DEPLOY_GID`): a setting every Linux developer must get right.
- Compose `configs` or `secrets` with inline `content` or an `environment` source, which Compose writes into
  the container: refused for a read-only container. **Verified**: ``cannot create config "…" in read-only
  service main: `file` is the sole supported option``, and the same for a secret.
- The lists in a setting: `.env` starts a comment at ` #`, and cut `["Acme Corp", "Widget #1"]` to
  `["Acme Corp", "Widget` (verified); single quotes can't hold a name like O'Brien.
- The lists built into an image: the image is public, and the lists hold personal data.
- Traces on a `tmpfs`: lost at every restart, and counted against memory.

## R10 — Mounts and the key

**Decision**:
- Lists file: bind-mounted read-only to `/config/lists.toml` with `create_host_path: false`; mode `0644` in a
  `0700` folder (R9). The container needs
  the file to exist (an empty template is fine); a checkout run still treats a missing file as empty lists. The
  directory is not mounted, so nothing else in it reaches the main container.
- Traces: the volume `traces` (R9); nothing on the host.
- Shim token: `PII_PROXY_SHIM_TOKEN` in `.env`, reaching the main container through `env_file` (R16, R18).
- Key: a Compose secret from `${PII_DEPLOY_PRIVATEMODE_KEY_FILE:-${HOME}/.config/privatemode/api-key}`, mounted
  only into the sidecar at `/run/secrets/privatemode_api_key`; mode `0644` in a `0700` folder (R9). It sits outside `~/.config/llm-pii-proxy`, so
  mounting the lists file never exposes it. The sidecar's command line holds the path, never the key (FR-009).

**Verified** (Compose v5.7.1): with the profile off, a missing key file does not stop the deployment; with it
on, the sidecar is not created and Compose prints `bind source path does not exist: <path>`, the path only. A
key file that exists but the sidecar's user can't read makes the sidecar exit with `failed to read API key
file "<path>"` (R6). A `tmpfs` entry `/workspace:uid=<n>,gid=<n>,mode=0700` gives the container's user a
private, writable workspace on a read-only root filesystem.

## R11 — CI, scanning and publishing

**Decision**: GitHub Actions in this repository; every third-party action pinned by commit SHA.

- `ci.yml` (pull requests and `main`): lint and the default test suite (uv 0.9.1, Node 22, `poppler-utils`,
  the detector built by the script); then the image built natively on `ubuntu-24.04` (amd64) and
  `ubuntu-24.04-arm` (arm64), scanned with Trivy (`--severity HIGH,CRITICAL --ignore-unfixed --exit-code 1`),
  and the container tests (`pytest -m container`, R13) run against it. Nothing is pushed.
- `release.yml` (tags `v*`), each step only after the one before passed, so nothing is public until every
  check has: refuses a tag whose commit is not on `main`; builds both architectures; scans them as CI does (a
  tag cut days after the last `main` run is scanned again); generates an SPDX SBOM (syft,
  `anchore/sbom-action`), rebuilds without cache and compares package lists with it (SC-007); pushes both by
  digest to `ghcr.io/analitiq-ai/llm-pii-proxy` and merges a manifest list tagged with the version; attaches
  build provenance and the SBOM as GitHub artifact attestations (`actions/attest`; the older
  `attest-build-provenance` and `attest-sbom` are now wrappers around it), Sigstore-signed with the workflow's OIDC identity, so no long-lived signing key
  exists; writes the release's `compose.yaml` with the image pinned by digest; creates the GitHub release as a
  draft with `compose.yaml`, `.env.example` (as `env.example`) and the SBOMs, then publishes it. Immutable releases are on, so
  publishing locks the assets and the tag, and GitHub attests the release (tag, commit and every asset).
- `snapshot.yml` (weekly): moves the Dockerfile's Debian snapshot timestamp to the current day, builds and
  scans by calling `ci.yml` (a pull request opened with the workflow's own token starts no workflow), and
  opens a pull request when the package list changed.
- `rescan.yml` (weekly): scans the latest release's image by digest with the same Trivy settings and opens an
  issue on a high or critical finding that has a fixed version.
- Permissions per job, least needed: `contents: read` by default; release adds `packages: write`,
  `id-token: write`, `attestations: write`, `contents: write`; `snapshot.yml` adds `contents: write`,
  `pull-requests: write`, and `actions: read` for the package lists of `main`'s last CI run; `rescan.yml` adds `issues: write`.

**Verification by a developer**: `gh attestation verify oci://ghcr.io/analitiq-ai/llm-pii-proxy@<digest>
--repo analitiq-ai/llm-pii-proxy` for the image, and `gh release verify-asset v<version> compose.yaml --repo
analitiq-ai/llm-pii-proxy` for the file that names its digest (contracts/release.md).

**One-time admin steps** (not automatable from the workflow): make the GHCR package public after the first
release; a tag ruleset so only admins create `v*` tags; immutable releases on.

**Alternatives**: cosign with a stored key (a long-lived secret to protect); Docker Scout (needs a Docker
account); QEMU for arm64 (much slower than native arm64 runners, which are free for public repositories); attesting
`compose.yaml` with `actions/attest` (immutable releases already attest every asset and the
tag); pushing first and checking reproducibility after (the image would be public before its checks passed).

## R12 — Dependency updates

**Decision**: Dependabot (`.github/dependabot.yml`), weekly: `uv` (lock file), `docker` (Dockerfile base
digests), `docker-compose` (the Privatemode digest in `compose.yaml`), `gomod` (`sidecar/gitleaks`),
`github-actions` (SHA pins). A gitleaks bump fails the startup version check until `PINNED_GITLEAKS_VERSION`
moves with it, so it can't land unnoticed. The Go toolchain (with its four checksums) has no Dependabot
ecosystem and is bumped by hand; the apt snapshot timestamp has none either and is bumped by `snapshot.yml`
(R11).

**Alternatives**: Renovate covers those two through regex managers, but needs an app installed on the
organization.

## R13 — Container tests

**Decision**: a `container` pytest marker, excluded by default like `benchmark`; `tests/container/` drives
`docker compose` against an image given by `PII_PROXY_IMAGE`. Each run uses its own project
(`-p llm-pii-proxy-test-<random>`) and free host ports, and tears down only that project: `compose.yaml` names
the project `llm-pii-proxy`, so without this a test run would replace a running deployment's containers and
`down -v` would delete its trace volume. The sidecar is replaced by a stub (a small
Starlette app run with the main image's Python, from `tests/container/stubs.py`, through a Compose
override), so CI needs no Privatemode key and sends no content to Privatemode. One test starts the pinned
vendor image with the contract's arguments, a dummy key and `--network none`, so a renamed flag fails CI and CI
never contacts Privatemode. It passes when the log has `"msg":"Starting proxy"` and no `unknown flag`
(verified 2026-12-02: with these arguments and no network the sidecar logs `Starting proxy`, then fails fetching
its manifest; a misspelt flag exits 1 at once with `Error: unknown flag: --…`). Covered: SC-001 (time to ready),
SC-002 (every published port's `HostIp` is `127.0.0.1`, and the runner's non-loopback address gets no answer),
SC-004 (a dummy key string is absent from both containers' inspect output, environment, logs and the main
container's filesystem, and from every image layer), SC-005 (stop the stub, not-ready within 10 s), the
startup refusals, on the Linux runner a lists file mode `0644` in a `0700` folder read and one mode `0600`
refused (R9), and the shim's route rules over the network.

## R14 — Published ports while a server is off

**Verified**: Docker Desktop holds a published port for as long as its container runs; with nothing listening
inside, a connection is accepted and closed with no answer (`curl: (52) Empty reply from server`). This is why
the spec says "its port answers nothing" for a switched-off proxy or shim (spec Clarifications).

## R15 — JSON logs

**Decision**: `llm_pii_proxy.logs.configure()`, called by every entry point (proxy, viewer, shim, container),
installs one stderr handler with a formatter writing one JSON object per line: `time` (UTC ISO 8601), `level`,
`logger`, `msg`, and, for a record with an exception, `exc_type` and `stack` (frames only). The exception's
message is never written: it can quote content (FR-013). Uvicorn runs with `log_config=None`, as today, so its
loggers reach the same handler. `print` calls in entry points become log records.

## R16 — Settings reach the main container through `.env`

**Decision**: one `.env` next to `compose.yaml` holds everything the developer sets. Compose reads it for
interpolation (`COMPOSE_PROFILES`, `PII_DEPLOY_*`, the three ports), and the main service also loads it with
`env_file: {path: .env, required: false}`, so every `PII_PROXY_*` setting reaches `Settings` without being
listed in `compose.yaml`. The sidecar loads nothing from it. Values the deployment depends on are set in the
main service's `environment`, which wins over `env_file`: `PII_PROXY_CONFIDENTIAL_URL=http://privatemode:8080`,
`PII_PROXY_LISTS_PATH=/config/lists.toml`, `PII_PROXY_TRACE_DIR=/traces`, `COMPOSE_PROFILES`. Variables Compose
alone uses are prefixed `PII_DEPLOY_`, so they are never mistaken for proxy settings.

**Verified**: pydantic-settings 2.16.3 ignores an environment variable with the `PII_PROXY_` prefix that names
no field (`PII_PROXY_NOT_A_FIELD=1` starts normally), so the `PII_DEPLOY_` variables `env_file` also passes are
harmless; a misspelt setting is ignored, as it is today from a checkout.

## R17 — Models the readiness check expects

**Verified** (`GET /v1/models` through the running sidecar): the list holds `gpt-oss-120b` (confidential
pass), `deepseek-ocr-2` and `glm-5.3-flash` (media conversion), as `data[].id`. Readiness expects the models
of the switched-on features, from the settings (`confidential_model`, `media_ocr_model`,
`media_vision_model`). The shim forwards whatever model the client names, so for the shim the check is that
the list answers 200.

## R18 — No sidecar port; a token on the shim

**Decision** (with the user, after the critique): the sidecar publishes no host port, and the shim forwards
only requests carrying the shim token as `Authorization: Bearer <token>`, removing it before forwarding
(contracts/shim.md). The token is 32 random bytes, hex, that the developer puts in `.env` once
(quickstart); it reaches the main container as `PII_PROXY_SHIM_TOKEN` through `env_file`, and the sidecar
loads nothing from `.env`. `.env` is the developer's own file, mode `0600`, never committed and kept out of the
image by `.dockerignore`. The token also shows in `docker inspect`, which needs the same access to Docker as
starting the deployment. Claude Code sends it with
`ANTHROPIC_AUTH_TOKEN`, which Claude Code's LLM-gateway documentation maps to `Authorization: Bearer`.

**Rationale**: a port published on `127.0.0.1` is reachable by any web page the developer opens, by DNS
rebinding, and the sidecar adds the developer's key to every request. A web page can't read the token from
the developer's files, so it can't use the shim; with no host port it can't reach the sidecar at all.

**Alternatives**:
- A `Host` check, as the viewer has: stops rebinding, but not a local program.
- A token-checked port in front of the sidecar for other local tools: kept the direct access, at the cost of a
  fourth port; declined, as no such tool is in use.
- The sidecar's `--api-key-fallback if-placeholder`: adds the key only when the request's key is the literal
  `placeholder`, which is not a secret.
- The token in a file mounted as a Compose secret: no stronger, since Claude Code's settings hold it in a plain
  file anyway, and it is one more file the container's user must be able to read (R9).

## Execution record

The items of plan § Not yet executed, as executed (T061).

| Item | Result |
|---|---|
| R1: several servers, one signal handler | **Verified** 2026-12-02: `tests/integration/test_container_entry.py` (`test_proxy_only_then_sigterm_exits_0`, `test_one_server_failing_stops_the_others_and_exits_1`) passes: SIGTERM stops every server and exits 0; one server failing stops the others and exits 1 |
| R5: the Dockerfile builds twice, a day apart, with the same package list | Not yet executed: needs a second day. CI's `packages-<arch>` artifacts of two runs on different days execute it, as does `snapshot.yml`'s comparison |
| R9: a `0644` file in a `0700` folder, mounted alone, read by another user on Linux | Not yet executed: the three tests that need it skip on macOS (`tests/container/test_refusals.py`, `test_sidecar_args.py`: "host file modes reach Linux only"); CI's `image` job runs them on Linux |
| SC-001: size, memory and time to ready on arm64 macOS | **Verified** 2026-12-02, image present, `docker run --network none`, default switches: ready (health command exit 0) 5.2 s after `docker run`, twice; resident memory 762 MiB idle when ready (`docker stats`, VM of 7.65 GiB); image 1.01 GB (linux/arm64, uncompressed) |
| R11, R12: runners, Trivy, attestations, immutable releases, Dependabot, scheduled workflows | Not yet executed: the first pull request, the first release and the first run of each scheduled workflow execute it. Executed so far: every workflow passes actionlint 1.7.12 with shellcheck 0.11.0; `docker buildx imagetools create` (buildx v0.38.1) merged two `oci-layout://<dir>@<digest>` sources into a manifest list in a local registry, keeping each platform's digest; the release job's package comparison, run on syft v1.33.0's SPDX of `alpine:3.20`, leaves the root package out (syft names it with a `DESCRIBES` relationship, not `documentDescribes`), passes for a copy with another root version and fails for a changed package version |
| The sidecar's `GET /v1/models` fails when its attestation fails | Not yet seen: can't be caused on demand |

Release job choices made while executing: `actions/attest` instead of `attest-build-provenance` and
`attest-sbom`, which are now wrappers around it; `create-storage-record: false`, since a storage record needs
the `artifact-metadata: write` permission and adds nothing to `gh attestation verify`; one SBOM per platform,
both attested on the manifest list's digest; `.env.example` published as `env.example`, since GitHub renames
an asset whose name starts with a dot.
