# Contract: the Privatemode sidecar

The vendor's image, run unchanged; this repository only configures it (FR-001, FR-010).

| Property | Value |
|---|---|
| Image | `ghcr.io/edgelesssys/privatemode/privatemode-proxy@sha256:cf046abd3f6cbccccc69cc742533607235b756cb497f8d23d4b02f42fc223334` (v1.64.0); Dependabot proposes updates |
| Service name | `privatemode`; the main container reaches it at `http://privatemode:8080` |
| Host port | none (FR-008): only the main container reaches it, on the Compose network |
| Key | Compose secret from `PII_DEPLOY_PRIVATEMODE_KEY_FILE`, at `/run/secrets/privatemode_api_key`; nothing else mounts it |
| Hardening | contracts/container.md § Services |

## Arguments

Every behaviour the deployment relies on is set, so an image update can't change it.

| Argument | Why |
|---|---|
| `--api-key @/run/secrets/privatemode_api_key` | the key from the file; the command line holds the path (FR-009) |
| `--api-key-fallback always` | the key is added to every forwarded request; the help text warns the default will change to `never` |
| `--disable-prompt-cache=false` | prompt cache on, as today |
| `--prompt-cache-salt random` | a new salt each start, so cache entries don't outlive the process |
| `--nvidia-ocsp-revoked-grace-period 0` | a revoked attestation certificate is rejected at once (spec Clarifications) |
| `--nvidia-ocsp-allow-unknown=true` | a certificate whose status the revocation service can't give is accepted |
| `--log-format json` | one JSON record per line (FR-013) |
| `--dump-requests=false` | request dumping never on |
| `--workspace /workspace` | manifests it verified, on tmpfs; not kept across restarts |
| `--listen-address 0.0.0.0 --port 8080` | the address the main container uses |

Each flag and value above is spelled as the pinned image's `--help` documents it (checked 2026-12-02). A
container test starts the sidecar with these arguments, a dummy key and `--network none`, so a renamed flag
fails CI, not a developer's start, and CI never contacts Privatemode. It passes when the log has
`"msg":"Starting proxy"` and no `unknown flag` (research R13).

## What it logs

JSON records with method, path, client address and user agent; never a body (research R6). A missing key file
stops the sidecar from being created, and an unreadable one makes it exit, each naming the path only (research
R10).
