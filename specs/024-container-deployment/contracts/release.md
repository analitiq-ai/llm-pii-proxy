# Contract: CI, publishing and verification

Workflows live in `.github/workflows/` of `analitiq-ai/llm-pii-proxy` (research R11).

## Triggers

| Event | Runs | Publishes |
|---|---|---|
| pull request | lint, tests, image build (amd64, arm64), scan, container tests | nothing |
| push to `main` | the same | nothing |
| tag `v<major>.<minor>.<patch>` on a commit of `main` | build, scan, SBOM, reproducibility check; then push by digest, attest, release | image, attestations, GitHub release |
| tag on a commit not on `main` | refused | nothing |
| weekly schedule (`snapshot.yml`) | Debian snapshot bump, built and scanned | a pull request, when the package list changed |
| weekly schedule (`rescan.yml`) | scan of the latest release's image | an issue, on a high or critical finding with a fixed version |

A high or critical vulnerability with a fixed version fails the build (`trivy image --severity HIGH,CRITICAL
--ignore-unfixed --exit-code 1`).

## A release

Steps, each only after the one before passed: build both platforms; scan; generate the SBOM and compare a
no-cache rebuild's package list with it; push by digest and merge the manifest list; attest; create the GitHub
release as a draft with its assets; publish it. Nothing is public until every check has passed, and a
published release can't change (immutable releases).

| Item | Where |
|---|---|
| Image, manifest list for both platforms | `ghcr.io/analitiq-ai/llm-pii-proxy:v<version>`, public |
| Build provenance (SLSA), Sigstore-signed with the workflow's identity | GitHub artifact attestation on the digest |
| SBOM (SPDX JSON), one per platform, signed the same way | GitHub artifact attestations on the digest, and release assets `sbom-linux-<arch>.spdx.json` |
| `compose.yaml` with `image: ghcr.io/analitiq-ai/llm-pii-proxy@sha256:<digest>` | release asset |
| `.env.example` | release asset `env.example`: GitHub renames an asset whose name starts with a dot |
| Reproducibility check: a no-cache rebuild lists the same packages as the SBOM | release job, before anything is pushed; the release stops otherwise (SC-007) |
| Release attestation over the tag, the commit and every asset | made by GitHub when the release is published |

## Verifying, as a developer or reviewer

```
gh attestation verify oci://ghcr.io/analitiq-ai/llm-pii-proxy@sha256:<digest> --repo analitiq-ai/llm-pii-proxy
gh attestation verify oci://ghcr.io/analitiq-ai/llm-pii-proxy@sha256:<digest> --repo analitiq-ai/llm-pii-proxy \
  --predicate-type https://spdx.dev/Document/v2.3
gh release verify-asset v<version> compose.yaml --repo analitiq-ai/llm-pii-proxy
```

The first proves the image was built by this repository's release workflow from the tagged commit; the second
proves the SBOM belongs to it; the third proves the local `compose.yaml` is the one the release published, so
the digest it names is the release's. Docker's `docker buildx imagetools inspect` shows the digest the release's
`compose.yaml` names.

## Dependency updates

Dependabot, weekly, one pull request per ecosystem: `uv`, `docker` (Dockerfile base digest), `docker-compose`
(sidecar digest), `gomod` (`sidecar/gitleaks`), `github-actions`. Manual: the Go toolchain and its checksums
in `scripts/build-secret-detector.sh`.

Scheduled, weekly:
- `snapshot.yml` moves the Dockerfile's Debian snapshot timestamp to the current day, builds and scans the
  image by calling `ci.yml` (a pull request opened with the workflow's own token starts no workflow), and
  opens a pull request when the package list changed. A fix Debian publishes arrives within a week instead of
  failing every pull request until someone bumps the timestamp.
- `rescan.yml` scans the latest release's image by digest with the same Trivy settings and opens an issue on a
  high or critical finding that has a fixed version.

## One-time repository settings (an admin, outside the workflows)

- After the first release, set the GHCR package's visibility to public and link it to the repository.
- A tag ruleset on `v*`: only admins create, nobody updates or deletes.
- Immutable releases on: a published release's assets and tag can't change.
- Actions, workflow permissions: allow GitHub Actions to create pull requests (`snapshot.yml` opens its
  pull request with the workflow's token). That pull request starts no workflow; where branch protection
  requires checks, close and reopen it to run CI.
