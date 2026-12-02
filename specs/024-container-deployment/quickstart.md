# Quickstart and validation: Per-developer container deployment

Every scenario uses made-up content. None needs a real Privatemode key except V3, V6 and V7, which use the
developer's own key file and never print it.

## Prerequisites

- Docker Desktop (macOS), or Docker Engine 28.3.3 or later (Linux) with its default firewall rules
  (`DOCKER_INSECURE_NO_IPTABLES_RAW` unset) and SELinux labelling off (Docker CE's default); Compose 2.38 or later; amd64
  or arm64. Older engines let other machines on
  the network reach the containers (spec Assumptions).
- For a release: its `compose.yaml` and `.env.example` in one directory. GitHub renames an asset whose name
  starts with a dot, so the second is downloaded as `env.example`:

  ```
  gh release download v<version> --repo analitiq-ai/llm-pii-proxy --pattern compose.yaml
  gh release download v<version> --repo analitiq-ai/llm-pii-proxy --pattern env.example --output .env.example
  ```

  For development: the checkout, where `compose.yaml` builds the image.
- Nothing else listening on 127.0.0.1:8787, 8080 or 8765. Stop a proxy or shim started by hand first; a
  hand-run Privatemode container is not needed with the sidecar.

## Setup (once)

```
mkdir -p ~/.config/llm-pii-proxy && chmod 0700 ~/.config/llm-pii-proxy
touch ~/.config/llm-pii-proxy/lists.toml && chmod 0644 ~/.config/llm-pii-proxy/lists.toml
[ -f .env ] || install -m 0600 .env.example .env
grep -q '^PII_PROXY_SHIM_TOKEN=' .env || echo "PII_PROXY_SHIM_TOKEN=$(openssl rand -hex 32)" >> .env
```

The lists file is readable by all, its folder only by you: the containers run as a fixed user and read the
file through the first, and the folder keeps other users on the machine out. The same on macOS and Linux.
Traces need no setup: they go to the deployment's Docker volume.

For the sidecar, put the key in its file (the developer does this; never paste the key into a chat or a
command line):

```
mkdir -p ~/.config/privatemode && chmod 0700 ~/.config/privatemode
install -m 0644 /dev/null ~/.config/privatemode/api-key   # then write the key into it with an editor
```

## Automated checks

| Command | Covers |
|---|---|
| `uv run pytest` | settings, switches, startup decision, readiness, shim, JSON logs (in process, respx) |
| `docker build -t llm-pii-proxy:dev . && PII_PROXY_IMAGE=llm-pii-proxy:dev uv run pytest -m container` | SC-001, SC-002, SC-004, SC-005, refusals, shim routes, parity with the checkout, against the image with stub upstreams |

## Starting

Every start below is `docker compose up -d --wait --wait-timeout 90` (in the checkout, add `--build`). It
fails when a container is unhealthy or keeps restarting, which is how a refusal shows (exit 2, then Docker
restarts it); `docker compose logs main` says why. Plain `up -d` exits 0 even then.

## V1: default start (US1, SC-001, SC-002)

```
docker compose up -d --wait --wait-timeout 90
docker compose ps               # main: "healthy" within 60 s
docker compose exec main python -m llm_pii_proxy.health --report
```

Expect `ready: true` with `proxy`, `pii_detection`, `secret_detection` on and ok, everything else off. Then the
runbook's end-to-end check (no auth, made-up content):

```
curl -s -m 90 -D - -o /dev/null http://127.0.0.1:8787/v1/messages \
  -H 'content-type: application/json' -H 'anthropic-version: 2023-06-01' \
  -H 'x-claude-code-session-id: healthcheck-00000000-0000-0000-0000-000000000001' \
  -d '{"model":"claude-haiku-5-5","max_tokens":10,"messages":[{"role":"user","content":"Mail jane.doe@example.com or call +1 202 555 0143, key AKIAABCDEFGHIJKLMNOP"}]}'
```

Expect `401` from Anthropic and `x-pii-proxy-scrubbed` counting EMAIL_ADDRESS, PHONE_NUMBER and a secret.
`docker compose logs main` holds JSON records only, with counts and no values.

Loopback only: `docker compose port main 8787` prints `127.0.0.1:8787`; from another machine on the network,
or `curl http://<this machine's LAN address>:8787/` here, the connection is refused.

## V2: detector switches (US1 scenarios 2–4, FR-004)

| `.env` | Expect after starting |
|---|---|
| `PII_PROXY_PII_DETECTION_ENABLED=false` | ready; `pii_detection` off; the V1 request reports the secret only |
| `PII_PROXY_SECRET_DETECTION_ENABLED=false` | ready; `secret_detection` off; the V1 request reports email and phone only |
| both false, shim off | main exits 2; `docker compose logs main`: no component is on, naming the settings |
| both false, `PII_PROXY_TRACE_LEGS=upstream_out` | main exits 2, naming tracing and the two detector settings |
| both false, shim and sidecar on | ready; `curl http://127.0.0.1:8787/` gets an empty reply; the shim answers |

## V3: sidecar and confidential pass (US2 scenario 1)

`.env`: `COMPOSE_PROFILES=privatemode`, `PII_PROXY_CONFIDENTIAL_ENABLED=true`. After starting, the report
shows `sidecar` and `confidential_pass` ok. The runbook's check (the 1998 village goalkeeper) answers
`401` with `x-pii-proxy-scrubbed: CONTEXT=1`. `docker compose port privatemode 8080` fails: the sidecar has no
host port.

## V4: refusals (US2 scenarios 2 and 4, FR-012)

| Setup | Expect |
|---|---|
| `PII_PROXY_CONFIDENTIAL_ENABLED=true`, no `COMPOSE_PROFILES` | main exits 2 naming `PII_PROXY_CONFIDENTIAL_ENABLED` and `COMPOSE_PROFILES=privatemode` |
| sidecar on, `PII_DEPLOY_PRIVATEMODE_KEY_FILE=/nonexistent` | `docker compose up` fails: `bind source path does not exist: /nonexistent` |
| Linux: sidecar on, key file mode `0000` | `docker compose logs privatemode`: `failed to read API key file "/run/secrets/privatemode_api_key"`; main stays not ready |
| macOS: sidecar on, key file mode `0000` | `docker compose up` fails: `permission denied`, naming the key file |
| Linux: sidecar on, key file mode `0600` | the same; the fix is mode `0644` inside a `0700` folder (docs/guide.md § Troubleshooting) |
| a port already in use | `docker compose up` fails naming the port |
| Linux: lists file mode `0600` | main exits 2: `Permission denied: '/config/lists.toml'`, naming `PII_DEPLOY_LISTS_FILE` and mode `0644` inside an owner-only folder |
| `PII_PROXY_SHIM_ENABLED=true`, no `PII_PROXY_SHIM_TOKEN` | main exits 2 naming `PII_PROXY_SHIM_TOKEN` |
| checkout: `uv run python -m llm_pii_proxy.shim` with no `PII_PROXY_SHIM_TOKEN` | exits 2 naming `PII_PROXY_SHIM_TOKEN` |

## V5: the key appears nowhere else (SC-004)

Run by `pytest -m container` with a dummy key (`test-key-` plus 32 random hex characters): the string is
searched in `docker inspect` of both containers, `docker compose config`, both containers' environment and
logs, the main container's filesystem (`docker export`), and every layer of the image (`docker save`).
Expected: 0 hits. Never run this search with the real key.

## V6: sidecar stops (US2 scenario 3, SC-005)

With V3 running: `docker compose stop privatemode`. Within 10 s the report shows `sidecar: unreachable` and
`ready: false`. A request with text the session has not sent before answers `503` with `retry-after: 5`
and nothing reaches Anthropic (`x-pii-proxy-scrubbed: none`). Resending the V3 request's text proves
nothing: the session's scrub cache already holds it, so it is forwarded scrubbed without the pass.
`docker compose start privatemode`: ready again within 60 s.

## V7: shim (US3, SC-006)

`.env`: `COMPOSE_PROFILES=privatemode`, `PII_PROXY_SHIM_ENABLED=true`. A Claude Code project uses it with
`ANTHROPIC_BASE_URL=http://127.0.0.1:8080` and `ANTHROPIC_AUTH_TOKEN=<PII_PROXY_SHIM_TOKEN from .env>` in the
`env` block of `.claude/settings.local.json` (not committed), as the Finance project uses the hand-run shim
today.

| Request to 127.0.0.1:8080 | Expect |
|---|---|
| `POST /v1/messages` without `thinking` | answered; the log record has `"thinking_disabled": true` |
| `POST /v1/messages` with `"thinking": {"type": "adaptive"}` | answered; `"thinking_disabled": false` |
| `GET /props` | `404`, nothing in the sidecar's log |
| `POST /v1/messages` without the token, or with a wrong one | `401`, nothing in the sidecar's log |

SC-006: over a day of auto mode, take the shim's records for `POST /v1/messages` with `thinking_disabled: true`
and status 200; 95% have `total_s` under 5. Records with status 429 or 5xx are counted separately.
`thinking_disabled: true` stands in for an auto-mode check: it marks every `POST /v1/messages` that set no
thinking, so any other such request is counted too.

## V8: restart (US1 scenario 5, FR-017)

Quit and restart Docker Desktop (or `sudo systemctl restart docker`). Both containers come back and the
report turns ready without a command. A Claude Code conversation that was in progress needs a new one.

## V9: from a checkout (FR-018, FR-013)

With the deployment down: docs/guide.md's `uv run python -m llm_pii_proxy` still works; its log lines are JSON;
with `PII_PROXY_CONFIDENTIAL_ENABLED=true` it calls Privatemode at `127.0.0.1:8081` by default.
`uv run python -m llm_pii_proxy.shim` serves the shim on `127.0.0.1:8080`.

## Upgrade and roll back

Upgrade: download the new release's two files as in Prerequisites, with `--clobber` to replace the old ones,
add any new variables from its `.env.example` to
`.env`, check the file with `gh release verify-asset v<version> compose.yaml --repo analitiq-ai/llm-pii-proxy`,
and start. Compose replaces the main container, so the mapping is lost: Claude Code conversations in progress
need a new one. Traces stay: the volume is kept. Roll back: the same with the previous release's `compose.yaml`. In the checkout: `git pull`
(or check out a tag), then start with `--build`.

## V10: a release (US4, SC-007, FR-019)

```
gh attestation verify oci://ghcr.io/analitiq-ai/llm-pii-proxy@sha256:<digest> --repo analitiq-ai/llm-pii-proxy
```

passes, and the release's `compose.yaml` names that digest. In a directory holding only the release's
`compose.yaml` and a `.env`, `docker compose up -d` pulls the image and V1 passes. The release job's
reproducibility step compared a no-cache rebuild's package list with the SBOM (contracts/release.md).

## V11: trace storage (FR-021)

`.env`: `PII_PROXY_TRACE_LEGS=upstream_out`. Send the V1 request; the viewer at `127.0.0.1:8765` lists it, and
`docker volume ls` shows `llm-pii-proxy_traces`. `docker compose restart main`: the trace is still listed.
With `PII_PROXY_TRACE_MAX_MB=1` and requests adding more than 1 MB, the oldest trace files are gone within
5 minutes. `docker compose down -v` deletes the volume.
