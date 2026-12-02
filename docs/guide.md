# llm-pii-proxy guide

The full reference: what the proxy guarantees, how to install and run it, every option and setting, tracing,
upgrades and troubleshooting. The [README](../README.md) is the short overview, and holds the
[Limits](../README.md#limits).

## Guarantees

- **Local detection**, nothing sent anywhere to decide what is sensitive:
  - personal data with Presidio and spaCy NER: names, emails, phone numbers, postal addresses, payment
    cards, IBANs, national IDs, IP addresses;
  - secrets with a gitleaks sidecar: API keys, tokens, private keys, credentials in `.env` files.
- **Reversible and stable.** One value keeps one placeholder for the whole session, so Claude can tell
  entities apart across turns and Anthropic's prompt cache keeps working.
- **Everything that carries content is scrubbed:** the system prompt, messages, tool results, and tool
  inputs replayed in history.
- **Everything Claude Code acts on is restored:** text, and tool inputs such as file writes and edits, so
  files on disk get the real values.
- **Streaming-safe.** A placeholder split across stream events is buffered and never emitted half-restored.
- **Fail closed.** If a request can't be scrubbed it is rejected, never forwarded raw. Unknown API routes
  are refused for the same reason.
- **Your own lists.** Values that must always be scrubbed (your name, username, email) and words that must
  never be (`Django`, `Paris`), in a file kept outside any repo.
- **Optional confidential pass.** A model running in [Privatemode](https://www.privatemode.ai)'s confidential
  computing environment finds identifying descriptions no pattern can, such as "the only left-handed
  cardiologist in Tralee". It sees only text the local pass already scrubbed. Off by default.
- **Images and PDFs become text before they leave.** Base64 images and PDFs are converted to text on
  Privatemode: each PDF page is read to Markdown by an OCR model, and each image is described by a vision
  model and, if it is a document, read to Markdown as well. The text is then scrubbed like any other, and
  Anthropic gets only that text. Without conversion such a request is refused. Off by default.
- **Works with Claude Code's own features:** subscription (OAuth) and API-key logins, extended thinking
  across turns, prompt caching. Claude is told placeholders stand in for real values, so it doesn't refuse
  tasks that involve them.
- **Mapping stays local.** It lives in memory only, per session, and is never logged. Each response carries
  an `x-pii-proxy-scrubbed` header with counts per category, never values.
- **Optional payload tracing.** Writes what each Messages and token-count request sent to Anthropic and what
  came back to local JSON Lines files, one per session, to show what the proxy changed. These legs hold
  what Anthropic saw: placeholders where the proxy scrubbed, and real values in anything it does not scrub
  (see [Limits](../README.md#limits)). The client legs, what Claude Code sent and what it got back, hold real values and
  need a second opt-in; with both sides on, comparing them shows what was scrubbed and what was restored.
  Owner-only files outside any git repository, or in the deployment's own volume; a session's file is
  deleted once it has gone unwritten for the retention period (24 hours by default), and the oldest go first
  past a size cap (1024 MB by default). Tracing never changes or fails a request. Off by default.
- **Optional shim.** Claude Code can also run on Privatemode's own models through the shim, on its own port
  and only for clients holding its token. That path is not scrubbed (see [Limits](../README.md#limits)). Off by default.
- **One container, switch by switch.** The image holds the proxy, both detectors, the shim and the trace
  viewer; `.env` switches each on or off, and the Privatemode proxy runs beside it as a sidecar. Releases are
  built for amd64 and arm64, scanned, checked to rebuild with the same packages, and attested.
- **Loopback only.** From a checkout, the proxy listens only on a loopback IP address (`127.0.0.0/8` or
  `::1`). Host names, `localhost` included, are rejected: a name can resolve to a non-loopback address. In the
  container it has to listen on the container's own network, so the guarantee moves to Docker:
  `compose.yaml` publishes every port on the host's `127.0.0.1` only, and the sidecar publishes none. That
  holds with Docker Desktop, or with Docker Engine 28.3.3 or later on Linux with its default firewall rules
  (`DOCKER_INSECURE_NO_IPTABLES_RAW` unset) and SELinux labelling off (Docker CE's default). Older engines let
  other machines on the network reach the containers.

## How a request flows

```mermaid
sequenceDiagram
    participant CC as Claude Code
    participant P as llm-pii-proxy<br/>127.0.0.1:8787
    participant PM as Privatemode proxy<br/>sidecar, no host port
    participant A as api.anthropic.com
    CC->>P: request with real values
    opt image and PDF conversion
        P->>PM: images, PDF pages
        PM-->>P: text
    end
    Note over P: local detection: Presidio + spaCy, gitleaks, your lists<br/>each value gets a placeholder in the session vault
    opt confidential pass
        P->>PM: text already scrubbed locally
        PM-->>P: identifying descriptions
    end
    P->>A: placeholders only
    A-->>P: reply with placeholders, JSON or stream
    Note over P: placeholders restored from the vault
    P-->>CC: reply with real values
```

The `opt` steps run only when enabled. If any step fails, the request is rejected, never forwarded raw.

The deployment, with everything on:

```mermaid
flowchart LR
    CC[Claude Code] -->|127.0.0.1:8787| P
    CG[Claude Code project<br/>on Privatemode's models] -->|127.0.0.1:8080<br/>shim token| S
    B[browser] -->|127.0.0.1:8765| V
    subgraph D[docker compose]
        subgraph M[main container]
            P[proxy<br/>Presidio, gitleaks]
            S[shim<br/>not scrubbed]
            V[trace viewer]
        end
        PM[Privatemode proxy<br/>sidecar, no host port<br/>holds the API key]
        T[(traces volume)]
    end
    P -->|placeholders only| A[api.anthropic.com]
    P -->|confidential pass, media| PM
    S --> PM
    PM --> PC[Privatemode]
    P --> T
    V --> T
```

## Install

Every step is a command; an agent can run them top to bottom. Linux or macOS, x86-64 or ARM.

1. Prerequisites: Docker Desktop (macOS), or Docker Engine 28.3.3 or later with Compose 2.38 or later
   (Linux; see [Loopback only](#guarantees)), and the [GitHub CLI](https://cli.github.com) (`gh`).

2. Download the latest release's `compose.yaml` and `.env.example` into a folder of their own, and check that
   `compose.yaml` is the file the release published: it names the image by digest. GitHub renames an asset
   whose name starts with a dot, so the second is published as `env.example`:

   ```bash
   mkdir -p ~/llm-pii-proxy && cd ~/llm-pii-proxy
   gh release download --repo analitiq-ai/llm-pii-proxy --pattern compose.yaml
   gh release download --repo analitiq-ai/llm-pii-proxy --pattern env.example --output .env.example
   gh release verify-asset --repo analitiq-ai/llm-pii-proxy compose.yaml
   ```

3. Create `.env` with a shim token, and the lists file. `.env` holds the settings; `.env.example` lists them
   all, commented, with their defaults. The lists file holds your own identifiers: NER can't know that your
   OS username in `/home/<user>/…` paths is a person. Keep it outside any repository. It is readable by all
   inside a folder only you can open: the container runs as a fixed user (uid 10001) and reads the file
   through the first, and the folder keeps other users on the machine out. This writes a template only if
   the file doesn't exist yet:

   ```bash
   [ -f .env ] || install -m 0600 .env.example .env
   grep -q '^PII_PROXY_SHIM_TOKEN=' .env || echo "PII_PROXY_SHIM_TOKEN=$(openssl rand -hex 32)" >> .env
   mkdir -p ~/.config/llm-pii-proxy && chmod 0700 ~/.config/llm-pii-proxy
   [ -e ~/.config/llm-pii-proxy/lists.toml ] || cat > ~/.config/llm-pii-proxy/lists.toml <<'EOF'
   never_scrub = []

   [always_scrub]
   PERSON = ["<your name>", "<your OS username>"]
   EMAIL = ["<your git email>"]
   EOF
   chmod 0644 ~/.config/llm-pii-proxy/lists.toml
   ```

   Replace each `<…>` with the real value; an agent asks the user for them rather than guessing. An
   invalid file stops the proxy at startup. The deployment needs the file to exist; empty means empty lists.

4. Start it. Docker pulls the image and waits until the proxy is ready, within a minute (the NER model
   loads first):

   ```bash
   docker compose up -d --wait --wait-timeout 90
   ```

   If that fails, `docker compose logs main` says why: a setting the proxy refuses makes it exit with a log
   record naming the setting and the fix. Plain `up -d` exits 0 even then. The containers come back by
   themselves when Docker restarts.

5. Check it. The second request goes through the proxy to Anthropic:

   ```bash
   docker compose exec main python -m llm_pii_proxy.health --report               # "ready": true
   curl -sI -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8787/api/hello    # expect 200
   ```

6. Point Claude Code at it. For one shell:

   ```bash
   export ANTHROPIC_BASE_URL=http://127.0.0.1:8787
   export CLAUDE_CODE_ATTRIBUTION_HEADER=0
   claude
   ```

   For every session, add the same two variables to the `env` block of `~/.claude/settings.json`:

   ```json
   {
     "env": {
       "ANTHROPIC_BASE_URL": "http://127.0.0.1:8787",
       "CLAUDE_CODE_ATTRIBUTION_HEADER": "0"
     }
   }
   ```

   Claude Code then can't reach Anthropic while the proxy is stopped. That is the point: nothing bypasses
   it. `CLAUDE_CODE_ATTRIBUTION_HEADER=0` stops Claude Code putting an attribution block first in the system
   prompt. Anthropic strips that block only when it arrives unchanged, and scrubbing could change it.

### From a checkout

The same deployment, built from source. Create `.env` and the lists file as in step 3, inside the checkout,
then start with `--build`:

```bash
git clone https://github.com/analitiq-ai/llm-pii-proxy.git
cd llm-pii-proxy
docker compose up -d --build --wait --wait-timeout 90
```

Or without Docker. Settings are then `PII_PROXY_*` environment variables of the shell, not `.env`, and a
missing lists file means empty lists.

1. Prerequisites: `git`, `curl`, `tar`, and [uv](https://docs.astral.sh/uv/) (`uv --version`). uv installs
   Python 3.13 itself if needed. The build step downloads a pinned, checksum-verified Go toolchain into
   `.tools/`; nothing is installed system-wide.

2. Install dependencies (includes the spaCy NER model, several hundred MB) and build the secret detector:

   ```bash
   uv sync
   scripts/build-secret-detector.sh
   ```

3. Start the proxy from the repo root (it finds `.tools/gitleaks-sidecar` relative to it) and leave it
   running, in its own terminal or a `tmux` session. Its log lines are JSON records:

   ```bash
   uv run python -m llm_pii_proxy      # listens on 127.0.0.1:8787
   ```

4. Check it with the `curl` of step 5 above, and point Claude Code at it as in step 6.

### Optional: confidential pass

Needs a Privatemode API key. It goes in a file that only the Privatemode sidecar mounts; llm-pii-proxy
never sees it. Create the file, then write the key into it with an editor (never paste it into a chat or a
command line):

```bash
mkdir -p ~/.config/privatemode && chmod 0700 ~/.config/privatemode
install -m 0644 /dev/null ~/.config/privatemode/api-key
```

Mode `0644` inside a `0700` folder, as the lists file: the sidecar runs as uid 10001 too. Then set in `.env`:

```
COMPOSE_PROFILES=privatemode
PII_PROXY_CONFIDENTIAL_ENABLED=true
```

and start again. The sidecar has no host port; only the main container reaches it, and the proxy reports
not ready until the sidecar answers.

From a checkout, run Privatemode's proxy by hand instead, pinned by digest, on loopback port 8081 (port
8080 is the shim's):

```bash
docker run -d -p 127.0.0.1:8081:8080 \
  ghcr.io/edgelesssys/privatemode/privatemode-proxy@sha256:cf046abd3f6cbccccc69cc742533607235b756cb497f8d23d4b02f42fc223334 \
  --api-key <key>
```

Then start llm-pii-proxy with the pass on:

```bash
PII_PROXY_CONFIDENTIAL_ENABLED=true uv run python -m llm_pii_proxy
```

If Privatemode is down or rate-limited, requests fail with `503` rather than skip the pass.

### Optional: image and PDF conversion

Uses the same Privatemode proxy, with the key file above. In the deployment, set in `.env`:

```
COMPOSE_PROFILES=privatemode
PII_PROXY_MEDIA_ENABLED=true
```

From a checkout it also needs `pdftoppm` (`poppler-utils` on Debian and Ubuntu, `poppler` on Homebrew; the
image has it) to render PDF pages; the proxy refuses to start without it.

```bash
PII_PROXY_MEDIA_ENABLED=true uv run python -m llm_pii_proxy
```

A converted block is replaced in place by a text block that says it was converted. The text is kept in
memory (the most recent `PII_PROXY_MEDIA_CACHE_ENTRIES`), so a conversation that replays an image or PDF
gets the same text without converting it again, and keeps Anthropic's prompt cache. Images and PDFs given by URL or file id are refused, as are media types other than PNG, JPEG, GIF,
WebP and PDF. If Privatemode is down, requests fail with `503`.

| Variable | Default | Meaning |
|---|---|---|
| `PII_PROXY_MEDIA_ENABLED` | `false` | convert images and PDFs; when off, a request holding one is refused with `400` |
| `PII_PROXY_MEDIA_OCR_MODEL` | `deepseek-ocr-2` | reads PDF pages and document images to Markdown |
| `PII_PROXY_MEDIA_VISION_MODEL` | `glm-5.3-flash` | describes images and tells whether one is a document |
| `PII_PROXY_MEDIA_CONCURRENCY` | `4` | Privatemode calls in flight for conversion |
| `PII_PROXY_MEDIA_CACHE_ENTRIES` | `256` | converted images and PDFs kept in memory |

The URL and timeout are `PII_PROXY_CONFIDENTIAL_URL` and `PII_PROXY_CONFIDENTIAL_TIMEOUT_S`.

### Optional: Claude Code on Privatemode's models (the shim)

For work that must not reach Anthropic at all, a Claude Code project can run on Privatemode's own models
through the shim. It adds `"thinking": {"type": "disabled"}` to a Messages request that sets no thinking
(Claude Code's auto-mode classifier sends those, and the model would otherwise think until it runs out of
tokens) and passes everything else to Privatemode unchanged. It does not scrub (see [Limits](../README.md#limits)). It
listens on its own port, 8080, answers only clients holding its token, and serves only
`POST /v1/messages`, `POST /v1/messages/count_tokens` and `GET /v1/models`.

It needs the key file of the confidential pass. Set in `.env` (the token is there from step 3):

```
COMPOSE_PROFILES=privatemode
PII_PROXY_SHIM_ENABLED=true
```

Start again, then point the project at it in its `.claude/settings.local.json` (not committed):

```json
{
  "env": {
    "ANTHROPIC_BASE_URL": "http://127.0.0.1:8080",
    "ANTHROPIC_AUTH_TOKEN": "<PII_PROXY_SHIM_TOKEN from .env>"
  }
}
```

Claude Code's model settings (`ANTHROPIC_MODEL` and the like) must name models Privatemode serves;
`GET /v1/models` through the shim lists them. With both detectors off and the shim on, the deployment serves
the shim alone.

From a checkout, with Privatemode run by hand on `127.0.0.1:8081` as above, export the token in the shell and
start the shim:

```bash
export PII_PROXY_SHIM_TOKEN=<the token>
uv run python -m llm_pii_proxy.shim      # listens on 127.0.0.1:8080
```

## Configuration

In the deployment, settings go in `.env` next to `compose.yaml`; `.env.example` lists them, commented, with
their defaults, and a change takes effect at the next `docker compose up -d`. From a checkout they are
`PII_PROXY_*` environment variables. Invalid values stop the proxy at startup. The full list of the proxy's
settings with defaults is in [quickstart.md](../specs/001-pii-scrubbing-proxy/quickstart.md#configuration-environment);
the container deployment added these:

| Variable | Default | Meaning |
|---|---|---|
| `PII_PROXY_PII_DETECTION_ENABLED` | `true` | Presidio and spaCy; off, the NER model is never loaded |
| `PII_PROXY_SECRET_DETECTION_ENABLED` | `true` | gitleaks; at least one detector stays on while the proxy serves, and the confidential pass, media conversion and tracing each need one |
| `PII_PROXY_SHIM_ENABLED` | `false` | the shim, in the deployment; from a checkout, start it instead |
| `PII_PROXY_SHIM_PORT` | `8080` | the shim's port |
| `PII_PROXY_SHIM_TOKEN` | none | at least 32 characters (`openssl rand -hex 32`); needed with the shim on |
| `PII_PROXY_CONFIDENTIAL_URL` | `http://127.0.0.1:8081` | Privatemode; the deployment fixes it to the sidecar |

Read by Compose only:

| Variable | Default | Meaning |
|---|---|---|
| `COMPOSE_PROFILES` | empty | `privatemode` starts the sidecar, which the confidential pass, media conversion and the shim need |
| `PII_DEPLOY_LISTS_FILE` | `~/.config/llm-pii-proxy/lists.toml` | the lists file, mounted read-only |
| `PII_DEPLOY_PRIVATEMODE_KEY_FILE` | `~/.config/privatemode/api-key` | the key file, mounted into the sidecar only |

In the deployment, `PII_PROXY_PORT`, `PII_PROXY_SHIM_PORT` and `PII_PROXY_VIEWER_PORT` set both the host and
the container port, and `compose.yaml` fixes `PII_PROXY_CONFIDENTIAL_URL`, `PII_PROXY_LISTS_PATH` and
`PII_PROXY_TRACE_DIR` over `.env`.

Payload tracing:

| Variable | Default | Meaning |
|---|---|---|
| `PII_PROXY_TRACE_LEGS` | empty: tracing off | comma-separated legs to record: `client_in` (sent by Claude Code), `upstream_out` (sent to Anthropic), `upstream_in` (Anthropic's response), `client_out` (returned to Claude Code); streamed responses are assembled into one message |
| `PII_PROXY_TRACE_RAW` | `false` | must be `true` to record `client_in` or `client_out`, which hold real values; without it the proxy refuses to start |
| `PII_PROXY_TRACE_DIR` | `~/.local/state/llm-pii-proxy/traces` | from a checkout: must be outside any git working tree, mode 0700 and yours; created if missing. The deployment writes to its `traces` volume |
| `PII_PROXY_TRACE_TTL_H` | `24` | hours a trace file is kept after its last write |
| `PII_PROXY_TRACE_MAX_MB` | `1024` | past this total, the oldest trace files are deleted; checked every 5 minutes |

Each line is one leg of one request: `time`, `session_id`, `request_id` (shared by the legs of a request),
`leg`, `route`, `status`, `complete` (false for a stream that ended early or with an error), `payload`.
`status` is what the client got on the client legs, and Anthropic's on the others, or the proxy's own 502
when Anthropic was unreachable. A Messages or token-count request the proxy rejects before forwarding writes
at most `client_in`; one with no session id goes to `_no-session.jsonl`. Every startup with tracing on logs
a warning naming the legs and the directory, and saying so when real values are written to disk.

### Trace viewer

In the deployment it runs whenever tracing is on: open http://127.0.0.1:8765. The traces stay in the
deployment's volume, and the viewer is how you read them. From a checkout, run it with the proxy's
environment (`PII_PROXY_VIEWER_PORT` changes the port):

```bash
uv run python -m llm_pii_proxy.viewer
```

It reads `PII_PROXY_TRACE_DIR`. The page lists its requests, newest first; select one to see two
side-by-side comparisons: Sent (`client_in` against `upstream_out`: the replaced values and the notice the
proxy adds to `system`) and Received (`upstream_in` against `client_out`: what was restored). A leg that
was not recorded is labelled so, an incomplete one is flagged, and lines that are not trace records are
counted per file. Reload the page to see new records. The viewer listens on 127.0.0.1 only and answers only
requests addressed to `127.0.0.1:<port>` or `localhost:<port>`, so a website open in the same browser cannot
read the traces. The page writes trace content into the page only as text.

## Upgrade and roll back

Download the new release's two files as in step 2, with `--clobber` to replace the old ones, add any new
variables from `.env.example` to `.env`, verify `compose.yaml` as in step 2, and start again. Compose replaces
the main container, so the mapping is lost: a Claude Code conversation in progress needs a new one. Traces
stay in their volume. To roll back, do the same with the previous release's tag
(`gh release download v<version> …`). In a checkout: `git pull` (or check out a tag), then start with
`--build`.

## Troubleshooting

- `docker compose up --wait` fails: `docker compose logs main` names the setting and the fix.
- The sidecar logs `failed to read API key file`: the key file is not mode `0644` inside a `0700` folder. On
  macOS the same mistake makes `docker compose up` fail with `permission denied`.
- `Permission denied: '/config/lists.toml'`: the lists file is not mode `0644` inside an owner-only folder.
- `bind source path does not exist`: the lists file or the key file is missing.
- A port already in use: stop a proxy or shim started by hand, or set another port in `.env`.

## Development

See [CLAUDE.md](../CLAUDE.md). The container tests run against a built image:

```bash
docker build -t llm-pii-proxy:dev . && PII_PROXY_IMAGE=llm-pii-proxy:dev uv run pytest -m container
```

The design specs, validation scenarios and research notes are in
[specs/001-pii-scrubbing-proxy](../specs/001-pii-scrubbing-proxy/) and
[specs/024-container-deployment](../specs/024-container-deployment/).
