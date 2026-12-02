"""Entry point: `python -m llm_pii_proxy.viewer` serves the trace viewer on the configured trace
directory."""

import logging

import uvicorn

from llm_pii_proxy import logs
from llm_pii_proxy.config import Settings
from llm_pii_proxy.viewer.app import HOST, create_viewer_app

log = logging.getLogger(__name__)


def main() -> None:
    logs.configure()
    with logs.refuse_on_startup_error():
        settings = Settings()
    if not settings.trace_dir.is_dir():
        logs.refuse(f"trace directory {settings.trace_dir} does not exist")
    log.info("trace viewer: http://%s:%d/ (%s)", HOST, settings.viewer_port, settings.trace_dir)
    uvicorn.run(
        create_viewer_app(settings.trace_dir, settings.viewer_port),
        host=HOST,
        port=settings.viewer_port,
        log_config=None,
    )


if __name__ == "__main__":
    main()
