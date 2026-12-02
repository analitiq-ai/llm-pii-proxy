import ipaddress
from pathlib import Path
from typing import Annotated, Any, Self

import httpx
from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from llm_pii_proxy.detection.chunking import DEFAULT_OVERLAP
from llm_pii_proxy.tracing.record import Leg

# The secret detector must report exactly this; another gitleaks build may apply different rules.
PINNED_GITLEAKS_VERSION = "v8.30.1"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PII_PROXY_", frozen=True, extra="forbid")

    host: str = "127.0.0.1"
    port: int = Field(8787, ge=1, le=65535)
    viewer_port: int = Field(8765, ge=1, le=65535)
    upstream_url: str = "https://api.anthropic.com"
    min_score: float = Field(0.4, ge=0, le=1)
    session_idle_ttl_s: int = Field(43200, gt=0)
    secret_detector_path: Path = Path(".tools/gitleaks-sidecar")
    lists_path: Path = Path("~/.config/llm-pii-proxy/lists.toml")
    confidential_enabled: bool = False
    confidential_url: str = "http://127.0.0.1:8081"
    confidential_model: str = "gpt-oss-120b"
    confidential_timeout_s: float = Field(30, gt=0)
    confidential_chunk_chars: int = Field(6000, gt=DEFAULT_OVERLAP)
    confidential_concurrency: int = Field(4, ge=1)
    media_enabled: bool = False
    media_ocr_model: str = "deepseek-ocr-2"
    media_vision_model: str = "glm-5.3-flash"
    media_concurrency: int = Field(4, ge=1)
    media_cache_entries: int = Field(256, ge=1)
    trace_legs: Annotated[frozenset[Leg], NoDecode] = frozenset()
    trace_dir: Path = Path("~/.local/state/llm-pii-proxy/traces")
    trace_ttl_h: float = Field(24, gt=0)
    trace_raw: bool = False
    trace_max_mb: int = Field(1024, gt=0)
    pii_detection_enabled: bool = True
    secret_detection_enabled: bool = True
    shim_enabled: bool = False
    shim_port: int = Field(8080, ge=1, le=65535)
    # Its length rule is the shim's own start check (llm_pii_proxy.shim.require_token).
    shim_token: SecretStr | None = None

    @field_validator("host")
    @classmethod
    def _loopback_only(cls, host: str) -> str:
        # An IP literal only: a name like "localhost" can resolve to a non-loopback address.
        try:
            loopback = ipaddress.ip_address(host).is_loopback
        except ValueError:
            loopback = False
        if not loopback:
            raise ValueError("PII_PROXY_HOST must be a loopback IP address")
        return host

    @field_validator("upstream_url", "confidential_url")
    @classmethod
    def _base_url(cls, url: str) -> str:
        parsed = httpx.URL(url)
        if parsed.scheme not in ("http", "https") or not parsed.host:
            raise ValueError("must be an http(s) URL")
        if url.endswith("/"):
            raise ValueError("must not end with '/': request paths are appended to it")
        return url

    @field_validator("trace_legs", mode="before")
    @classmethod
    def _comma_separated(cls, legs: Any) -> Any:
        if isinstance(legs, str):
            return frozenset(name.strip() for name in legs.split(",") if name.strip())
        return legs

    @model_validator(mode="after")
    def _raw_legs_opted_in(self) -> Self:
        raw = sorted(leg for leg in self.trace_legs if leg.raw)
        if raw and not self.trace_raw:
            raise ValueError(
                f"trace legs {','.join(raw)} hold real values: "
                "set PII_PROXY_TRACE_RAW=true to record them"
            )
        return self

    @model_validator(mode="after")
    def _scrubbing_needs_a_detector(self) -> Self:
        # These features act on scrubbed requests: with no local detector nothing would be scrubbed.
        if self.proxy_served:
            return self
        on = [
            name
            for name, enabled in (
                ("PII_PROXY_CONFIDENTIAL_ENABLED", self.confidential_enabled),
                ("PII_PROXY_MEDIA_ENABLED", self.media_enabled),
                ("PII_PROXY_TRACE_LEGS", self.tracing_on),
            )
            if enabled
        ]
        if on:
            raise ValueError(
                f"{', '.join(on)} need a local detector: set PII_PROXY_PII_DETECTION_ENABLED or "
                "PII_PROXY_SECRET_DETECTION_ENABLED to true"
            )
        return self

    @property
    def tracing_on(self) -> bool:
        return bool(self.trace_legs)

    @property
    def proxy_served(self) -> bool:
        return self.pii_detection_enabled or self.secret_detection_enabled

    @property
    def viewer_served(self) -> bool:
        return self.proxy_served and self.tracing_on

    @property
    def needs_privatemode(self) -> bool:
        return self.confidential_enabled or self.media_enabled or self.shim_enabled

    @field_validator("lists_path", "secret_detector_path", "trace_dir")
    @classmethod
    def _absolute(cls, path: Path) -> Path:
        # Against the startup cwd: the secret detector itself runs with cwd "/".
        return path.expanduser().absolute()
