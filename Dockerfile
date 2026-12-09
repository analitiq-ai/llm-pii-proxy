# syntax=docker/dockerfile:1
# check=skip=SecretsUsedInArgOrEnv
# (That check reads PII_PROXY_SECRET_DETECTOR_PATH, a path, as a secret.)
# The main image (contracts/container.md § Main image, plan § Image). Every input is pinned: bases by
# digest, OS packages by the Debian snapshot below, Python packages by uv.lock, Go and its modules by
# scripts/build-secret-detector.sh (research R5, R7).

ARG DEBIAN_SNAPSHOT=20261201T000000Z

# ghcr.io/astral-sh/uv:0.9.1
FROM ghcr.io/astral-sh/uv:0.13.13@sha256:b22461f453ec935bce4a4c3f81f6a0b108868936a28d19ba268187a561bb27af AS uv

# python:3.13-slim-trixie
FROM python:3.13-slim-trixie@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7 AS build
ARG DEBIAN_SNAPSHOT
RUN apt-get -o APT::Snapshot=${DEBIAN_SNAPSHOT} update \
    && apt-get -o APT::Snapshot=${DEBIAN_SNAPSHOT} install -y --no-install-recommends \
        ca-certificates curl \
    && rm -rf /var/lib/apt/lists/*
COPY --from=uv /uv /usr/local/bin/uv
WORKDIR /src
COPY scripts/build-secret-detector.sh scripts/sha256-matches.sh scripts/
COPY sidecar/gitleaks sidecar/gitleaks
RUN CGO_ENABLED=0 scripts/build-secret-detector.sh
ENV UV_PROJECT_ENVIRONMENT=/app/.venv UV_PYTHON_DOWNLOADS=never UV_LINK_MODE=copy
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --compile-bytecode --no-install-project
COPY README.md LICENSE ./
COPY src src
RUN uv sync --frozen --no-dev --compile-bytecode --no-editable

# python:3.13-slim-trixie
FROM python:3.13-slim-trixie@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7 AS run
ARG DEBIAN_SNAPSHOT
ARG REVISION=unknown
ARG VERSION=dev
# The base image's own packages are upgraded from the snapshot too. pip goes: the app runs from the
# uv-built venv, and pip's vendored packages would only carry vulnerabilities.
RUN apt-get -o APT::Snapshot=${DEBIAN_SNAPSHOT} update \
    && apt-get -o APT::Snapshot=${DEBIAN_SNAPSHOT} upgrade -y \
    && apt-get -o APT::Snapshot=${DEBIAN_SNAPSHOT} install -y --no-install-recommends poppler-utils \
    && rm -rf /var/lib/apt/lists/* \
    && python -m pip uninstall -y pip
COPY --from=build /app/.venv /app/.venv
COPY --from=build /src/.tools/gitleaks-sidecar /opt/llm-pii-proxy/gitleaks-sidecar
# The marker lets the entry point bind 0.0.0.0 (research R2). A new trace volume takes /traces' owner
# and mode (research R9).
RUN mkdir /etc/llm-pii-proxy \
    && touch /etc/llm-pii-proxy/image \
    && install -d -o 10001 -g 10001 -m 0700 /traces
USER 10001:10001
ENV PATH=/app/.venv/bin:$PATH \
    HOME=/tmp \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PII_PROXY_SECRET_DETECTOR_PATH=/opt/llm-pii-proxy/gitleaks-sidecar
LABEL org.opencontainers.image.source="https://github.com/analitiq-ai/llm-pii-proxy" \
      org.opencontainers.image.revision="${REVISION}" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.licenses="MIT"
HEALTHCHECK --interval=10s --start-period=60s --start-interval=1s --timeout=3s --retries=3 \
    CMD ["python", "-m", "llm_pii_proxy.health"]
ENTRYPOINT ["python", "-m", "llm_pii_proxy.container"]
