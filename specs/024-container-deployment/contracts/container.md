# Contract: the deployment (`compose.yaml`) and the main image

What a developer configures and observes. Settings and variables: data-model.md.

## Main image

| Property | Value |
|---|---|
| Name | `ghcr.io/analitiq-ai/llm-pii-proxy`, tag `v<version>`, addressed by digest in a release |
| Platforms | `linux/amd64`, `linux/arm64` |
| Entry point | `python -m llm_pii_proxy.container` (exec form, no shell) |
| Health check | `python -m llm_pii_proxy.health`, interval 10 s, start period 60 s, start interval 1 s, timeout 3 s, retries 3 |
| User | `10001:10001`; files root-owned and world-readable; `/traces` owned by `10001`, mode `0700`, so a new trace volume starts with that owner and mode (research R9); `HOME=/tmp` |
| Holds | the package and its locked dependencies, `en_core_web_lg` 3.8.0, `/opt/llm-pii-proxy/gitleaks-sidecar` (gitleaks v8.30.1), `pdftoppm`, `/etc/llm-pii-proxy/image` |
| Labels | `org.opencontainers.image.source`, `.revision` (commit), `.version`, `.licenses` |
| Network at start | none; it reaches Anthropic and the sidecar only when serving (research R8) |

## Services

| | `main` | `privatemode` (sidecar) |
|---|---|---|
| Image | `build: .` in the repository; by digest in a release | vendor image by digest (contracts/sidecar.md) |
| Switched on by | always started | `COMPOSE_PROFILES=privatemode` |
| User | `10001:10001` | the same |
| Root filesystem | read-only | read-only |
| Capabilities | all dropped; `no-new-privileges` | the same |
| Writable | `/tmp` (tmpfs), `/traces` (volume `traces`) | `/workspace` (tmpfs, `uid=10001`, `gid=10001`, `mode=0700`) |
| Restart | `unless-stopped`; `init: true` | `unless-stopped` |
| Reads | `.env` (`env_file`, optional) | nothing from `.env` |
| Mounts | lists file → `/config/lists.toml` (read-only, `create_host_path: false`); volume `traces` → `/traces` | key file → `/run/secrets/privatemode_api_key` (Compose secret) |
| Depends on | `privatemode`, `service_started`, `required: false` | — |

The project is named `llm-pii-proxy` in `compose.yaml` (`name:`), so the trace volume is
`llm-pii-proxy_traces` whatever directory the deployment runs from, and an upgrade keeps it. No host folder is
mounted (FR-021).

## Published ports

Every port is published as `127.0.0.1:<host>:<container>`. No other form appears in either file (SC-002).

| Port | Default | Inside | Answers |
|---|---|---|---|
| proxy | `PII_PROXY_PORT`, 8787 | the same number | when a local detector is on |
| shim | `PII_PROXY_SHIM_PORT`, 8080 | the same number | when `PII_PROXY_SHIM_ENABLED=true` |
| viewer | `PII_PROXY_VIEWER_PORT`, 8765 | the same number | when tracing is on |

On Linux this holds only with Docker Engine 28.3.3 or later and its default firewall rules (research R2).
The sidecar publishes no port (FR-008). A main-container port whose server is off accepts a connection and
closes it without an answer (research R14).
The main container's ports are held while it runs, whatever its switches.

## Inside the main container

| Address | Server |
|---|---|
| `0.0.0.0:<proxy port>` | scrubbing proxy, unchanged routes (spec 001 contracts/http-interface.md) |
| `0.0.0.0:<shim port>` | shim (contracts/shim.md) |
| `0.0.0.0:<viewer port>` | trace viewer, unchanged |
| `127.0.0.1:8790` | readiness (contracts/readiness.md), never published |

The entry point binds `0.0.0.0` only when `/etc/llm-pii-proxy/image` exists. `PII_PROXY_HOST` keeps its
loopback-only rule and is not used for binding in the container.

## Startup and exit

- Startup checks, in order, and their messages: data-model.md § Startup decision. A refusal logs one record
  and exits 2.
- The startup log lists which components are on, one record: `components on: proxy, pii_detection,
  secret_detection, shim` (FR-003).
- SIGTERM or SIGINT: every server stops taking connections, in-flight requests finish within uvicorn's
  graceful timeout, the secret detector process is ended, exit 0.
- Any server ending on its own: the others are stopped, exit 1, and Docker restarts the container.

## The developer's files

| File | Must exist | Owner and mode |
|---|---|---|
| lists file | yes (an empty file is valid) | the developer; `0644` inside a `0700` folder |
| key file | only with the sidecar on | the developer; `0644` inside a `0700` folder |
| `.env` | no (every value has a default, except the shim token when the shim is on) | the developer, `0600` |

The containers run as `10001`, not as the developer, so they read the two files through the permission for
all users; the folder keeps other users on the machine out (research R9). A lists file the main container
can't read refuses startup, naming the file, `PII_DEPLOY_LISTS_FILE` and the fix (data-model.md § Startup
decision).

## Traces

Kept in the volume `llm-pii-proxy_traces`, across restarts and upgrades; `docker compose down -v` deletes it.
The viewer reads it; traces never leave the volume. Retention: files older than
`PII_PROXY_TRACE_TTL_H` (24 h) and, past `PII_PROXY_TRACE_MAX_MB` (1024) in total, the oldest files are
deleted by the sweep, every 5 minutes. A trace write that fails is dropped and never fails the request
(`tracing/record.py`).
