"""Entry point: `python -m llm_pii_proxy`."""

import asyncio
import logging
import os
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
import uvicorn
from presidio_analyzer import AnalyzerEngine
from starlette.applications import Starlette

from llm_pii_proxy import logs, operator_lists
from llm_pii_proxy.app import create_app
from llm_pii_proxy.config import Settings
from llm_pii_proxy.detection import Detector
from llm_pii_proxy.detection.confidential import ConfidentialDetector
from llm_pii_proxy.detection.gitleaks import SecretDetector, SecretDetectorStartupError
from llm_pii_proxy.detection.presidio import PresidioDetector, build_engine
from llm_pii_proxy.media import MediaConverter, require_pdf_renderer
from llm_pii_proxy.scrub import Pipeline
from llm_pii_proxy.sessions import SessionStore
from llm_pii_proxy.tracing.file_tap import FileTap, sweep_periodically
from llm_pii_proxy.tracing.record import NullTap, Tap

log = logging.getLogger(__name__)

# Connect fails fast; read is long because a streamed answer can pause while the model thinks.
UPSTREAM_TIMEOUT = httpx.Timeout(connect=10.0, read=600.0, write=60.0, pool=10.0)
TRACE_SWEEP_INTERVAL_S = 300
NO_DETECTOR = (
    "no local detector is on: set PII_PROXY_PII_DETECTION_ENABLED or "
    "PII_PROXY_SECRET_DETECTION_ENABLED to true"
)


def build_app(settings: Settings, engine: AnalyzerEngine | None) -> Starlette:
    """Everything that can fail on configuration fails here, before the port is opened. `engine`
    is the one `build_engine()` built, given exactly when personal-data detection is on.

    The secret detector, when on, is `app.state.secrets`, for the readiness probe."""
    if (engine is not None) != settings.pii_detection_enabled:
        raise ValueError("an engine is given exactly when personal-data detection is on")
    lists = operator_lists.load(settings.lists_path)
    detectors: list[Detector] = []
    if engine is not None:
        detectors.append(PresidioDetector(engine, settings.min_score))
    secrets = None
    if settings.secret_detection_enabled:
        secrets = SecretDetector(settings.secret_detector_path)
        detectors.append(secrets)
    upstream = httpx.AsyncClient(base_url=settings.upstream_url, timeout=UPSTREAM_TIMEOUT)
    if settings.media_enabled:
        require_pdf_renderer()
    privatemode, confidential, media = None, None, None
    if settings.confidential_enabled or settings.media_enabled:
        privatemode = httpx.AsyncClient(
            base_url=settings.confidential_url, timeout=settings.confidential_timeout_s
        )
    if settings.confidential_enabled:
        confidential = ConfidentialDetector(
            privatemode,
            settings.confidential_model,
            settings.confidential_chunk_chars,
            settings.confidential_concurrency,
        )
    if settings.media_enabled:
        media = MediaConverter(
            privatemode,
            ocr_model=settings.media_ocr_model,
            vision_model=settings.media_vision_model,
            concurrency=settings.media_concurrency,
            cache_entries=settings.media_cache_entries,
            render_timeout_s=settings.confidential_timeout_s,
        )
    file_tap = _open_trace_output(settings)
    tap: Tap = NullTap() if file_tap is None else file_tap

    @asynccontextmanager
    async def lifespan(_: Starlette) -> AsyncIterator[None]:
        sweeper = None
        if file_tap is not None:
            sweeper = asyncio.create_task(
                sweep_periodically(file_tap, TRACE_SWEEP_INTERVAL_S), name="trace-retention-sweep"
            )
        try:
            if secrets is not None:
                await _start_secret_detector(secrets)
            yield
        finally:
            if sweeper is not None:
                sweeper.cancel()
            if secrets is not None:
                await secrets.close()
            await upstream.aclose()
            if privatemode is not None:
                await privatemode.aclose()

    app = create_app(
        pipeline=Pipeline(detectors, lists.never_scrub, confidential=confidential),
        sessions=SessionStore(lists.always_scrub, settings.session_idle_ttl_s),
        upstream=upstream,
        lifespan=lifespan,
        tap=tap,
        trace_legs=settings.trace_legs,
        media=media,
    )
    app.state.secrets = secrets
    return app


async def _start_secret_detector(secrets: SecretDetector) -> None:
    try:
        await secrets.start()
    except SecretDetectorStartupError as e:
        # The log formatter drops exception messages; this one is the repository's own text.
        log.error(str(e))
        raise


def _open_trace_output(settings: Settings) -> FileTap | None:
    if not settings.trace_legs:
        return None
    file_tap = FileTap.open(
        settings.trace_dir,
        settings.trace_ttl_h * 3600,
        os.getuid(),
        settings.trace_max_mb * 1024 * 1024,
    )
    file_tap.sweep(time.time())
    raw = any(leg.raw for leg in settings.trace_legs)
    log.warning(
        "payload tracing is on: legs %s are written to %s%s",
        ",".join(sorted(settings.trace_legs)),
        settings.trace_dir,
        "; real values are written to disk" if raw else "",
    )
    return file_tap


def main() -> None:
    logs.configure()
    with logs.refuse_on_startup_error():
        settings = Settings()
    if not settings.proxy_served:
        logs.refuse(NO_DETECTOR)
    with logs.refuse_on_startup_error():
        app = build_app(settings, build_engine() if settings.pii_detection_enabled else None)
    # No access log: a request line can carry a query string.
    uvicorn.run(app, host=settings.host, port=settings.port, log_config=None, access_log=False)


if __name__ == "__main__":
    main()
