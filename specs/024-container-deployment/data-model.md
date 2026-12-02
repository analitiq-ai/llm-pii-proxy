# Data model: Per-developer container deployment

No stored data is added. The entities are settings, the startup decision they drive, the readiness report,
and the deployment files.

## Settings (`Settings`, prefix `PII_PROXY_`)

New and changed fields. Every other field is unchanged (spec 001, 023).

| Field | Default | Rule |
|---|---|---|
| `pii_detection_enabled` | `true` | false: `build_engine()` is not called, so spaCy is never loaded |
| `secret_detection_enabled` | `true` | false: the detector process is not started and its path is not checked |
| `shim_enabled` | `false` | read by the container entry point; a checkout runs the shim by starting it (plan § Entry points) |
| `shim_port` | `8080` | 1–65535 |
| `shim_token` | none (`SecretStr`) | checked by the shim's own start check, run by both shim entry points (container and checkout): set and at least 32 characters, else refuse naming `PII_PROXY_SHIM_TOKEN` (startup decision row 6); never logged, never shown in an error |
| `trace_max_mb` | `1024` | > 0; the retention sweep deletes the oldest trace files until their total is under it |
| `confidential_url` | `http://127.0.0.1:8081` (was `:8080`) | the one Privatemode address: confidential pass, media conversion and the shim's upstream |

Derived, never set:

| Name | Value |
|---|---|
| tracing on | `trace_legs` is not empty |
| proxy served | `pii_detection_enabled or secret_detection_enabled` |
| viewer served | proxy served and tracing on |
| needs Privatemode | `confidential_enabled or media_enabled or shim_enabled` |

Validation in `Settings` (checkout and container alike): `confidential_enabled`, `media_enabled` or tracing on
while both detectors are off → error naming the switched-on settings and the two detector settings (spec
§ Edge Cases). The proxy entry point, `python -m llm_pii_proxy`, refuses to start when proxy served is false.

## Container-only input

| Input | Source | Meaning |
|---|---|---|
| sidecar on | `"privatemode" in COMPOSE_PROFILES.split(",")` | the deployment started the sidecar (research R3) |
| in the image | `/etc/llm-pii-proxy/image` exists | the entry point may bind `0.0.0.0` (research R2) |

## Startup decision (container entry point)

Checked in this order; the first refusal wins. A refusal exits 2 with one log record naming the settings and,
for a file, its path and the error (contracts/logs.md), nothing else; Docker's restart policy then retries, and `docker compose logs` shows why.

| # | Condition | Outcome |
|---|---|---|
| 1 | `/etc/llm-pii-proxy/image` missing | refuse: "not running in the llm-pii-proxy image" |
| 2 | `Settings()` invalid | refuse with pydantic's message: the field, the rule and the value set |
| 3 | proxy not served and `shim_enabled` false | refuse: no component is on |
| 4 | needs Privatemode and sidecar off | refuse naming each switched-on feature and `COMPOSE_PROFILES=privatemode` (FR-012) |
| 5 | two served ports equal, or one equals 8790 | refuse naming the settings |
| 6 | `shim_enabled` and `shim_token` unset or shorter than 32 characters (the shim's start check, the same one a checkout run uses) | refuse naming `PII_PROXY_SHIM_TOKEN`, never its value |
| 7 | `/config/lists.toml` unreadable | refuse with the error (the path), naming `PII_DEPLOY_LISTS_FILE` and the fix: mode `0644` inside an owner-only (`0700`) folder |
| 8 | anything else `build_app` refuses today (lists file content, trace directory, `pdftoppm`) | refuse with today's message |
| — | otherwise | serve: proxy if served, shim if on, viewer if served, readiness always |

The secret detector starts with the proxy server, after this decision. If it fails, the proxy's startup logs
why (contracts/logs.md) and its server ends, so the container exits 1 and Docker restarts it
(contracts/container.md § Startup and exit).

## Readiness report

Served at `GET /ready` (contracts/readiness.md). Status 200 when `ready`, else 503.

```json
{
  "ready": false,
  "components": {
    "proxy":             {"on": true,  "ok": true},
    "pii_detection":     {"on": true,  "ok": true},
    "secret_detection":  {"on": true,  "ok": true},
    "confidential_pass": {"on": true,  "ok": false, "reason": "sidecar unreachable"},
    "media_conversion":  {"on": false},
    "tracing":           {"on": false},
    "viewer":            {"on": false},
    "shim":              {"on": false},
    "sidecar":           {"on": true,  "ok": false, "reason": "unreachable"}
  }
}
```

- Every component is listed, in this order. `ok` and `reason` appear only when `on`; `reason` only when not ok.
- `ready` is true when every component that is on is ok.
- `reason` comes from a fixed set: `starting`, `not checked yet`, `not answering`, `exited`, `unreachable`,
  `status <HTTP status>`, `model missing: <model id>`, `sidecar unreachable`, `sidecar not ready`. Model ids
  come from the settings. Nothing from a request appears.
- A feature that needs Privatemode (confidential pass, media conversion, shim) is ok when the sidecar is ok
  and, for the first two, every model it uses is listed.

### Sidecar check states

| From | Event | To |
|---|---|---|
| `not checked yet` | TCP connect fails | `unreachable` |
| any | TCP connect fails (every 2 s) | `unreachable` |
| `unreachable` | TCP connect succeeds | keeps the last models result, or `not checked yet` |
| any reachable | models call: 200 with every needed model | ok |
| any reachable | models call: other status, timeout, or a model missing | `status <n>`, `not answering`, `model missing: <id>` |

The models call runs every 2 s until it first succeeds, then every 60 s, and again at once after the sidecar
was unreachable (research R4).

## Deployment variables (`.env`, read by Compose)

`PII_PROXY_*` settings go in the same file and reach the main container through `env_file` (research R16).

| Variable | Default | Used for |
|---|---|---|
| `COMPOSE_PROFILES` | empty | `privatemode` switches the sidecar on |
| `PII_PROXY_PORT` | `8787` | proxy, host and container port |
| `PII_PROXY_SHIM_PORT` | `8080` | shim, host and container port |
| `PII_PROXY_VIEWER_PORT` | `8765` | viewer, host and container port |
| `PII_PROXY_SHIM_TOKEN` | none | the shim token (`openssl rand -hex 32`); needed with the shim on |
| `PII_DEPLOY_LISTS_FILE` | `${HOME}/.config/llm-pii-proxy/lists.toml` | host lists file, mounted read-only; mode `0644` inside an owner-only (`0700`) folder |
| `PII_DEPLOY_PRIVATEMODE_KEY_FILE` | `${HOME}/.config/privatemode/api-key` | the key, mounted into the sidecar only; mode `0644` inside an owner-only (`0700`) folder |

Fixed by `compose.yaml`, overriding `.env`: `PII_PROXY_CONFIDENTIAL_URL=http://privatemode:8080`,
`PII_PROXY_LISTS_PATH=/config/lists.toml`, `PII_PROXY_TRACE_DIR=/traces` (the trace volume),
`COMPOSE_PROFILES` (interpolated).
Fixed by the image: `PII_PROXY_SECRET_DETECTOR_PATH=/opt/llm-pii-proxy/gitleaks-sidecar`.

## Deployment files

| File | In the repository | In a release |
|---|---|---|
| `compose.yaml` | `build: .` (builds the checkout) | `image: ghcr.io/analitiq-ai/llm-pii-proxy@sha256:<digest>`, no `build` |
| `.env.example` | every variable above, commented, with its default | the same file, as the asset `env.example` |

The release's `compose.yaml` is the repository's with the `build` key replaced by `image`, written by the
release workflow; nothing else differs (contracts/release.md).
