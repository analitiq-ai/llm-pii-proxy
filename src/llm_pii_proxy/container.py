"""The image's entry point: `python -m llm_pii_proxy.container` (research R1,
contracts/container.md).

One asyncio loop serves every switched-on server and readiness. The startup decision
(data-model.md § Startup decision) runs first; its first refusal ends the process with exit 2.
"""

import asyncio
import contextlib
import logging
import os
import signal
import sys
from dataclasses import dataclass
from pathlib import Path

import uvicorn
from starlette.applications import Starlette
from starlette.types import ASGIApp

from llm_pii_proxy import logs
from llm_pii_proxy.__main__ import build_app
from llm_pii_proxy.config import Settings
from llm_pii_proxy.detection.presidio import build_engine
from llm_pii_proxy.health import READINESS_PORT
from llm_pii_proxy.readiness import Readiness, create_readiness_app
from llm_pii_proxy.shim import create_shim_app, require_token
from llm_pii_proxy.viewer.app import create_viewer_app

# Named, not __name__: run with -m, this module is __main__.
log = logging.getLogger("llm_pii_proxy.container")

IMAGE_MARKER = Path("/etc/llm-pii-proxy/image")
# Every address in the container, bound only after the image marker check; Compose publishes each
# port on the host's loopback (research R2).
BIND_HOST = "0.0.0.0"
READINESS_HOST = "127.0.0.1"
LISTS_FIX = "PII_DEPLOY_LISTS_FILE must name a file of mode 0644 inside an owner-only (0700) folder"


@dataclass(frozen=True)
class Plan:
    settings: Settings
    sidecar_on: bool
    proxy: Starlette | None
    viewer: ASGIApp | None
    shim: Starlette | None


def decide() -> Plan:
    """Rows 1 to 8 of the startup decision, in order; each refusal exits 2."""
    if not IMAGE_MARKER.exists():
        logs.refuse("not running in the llm-pii-proxy image")
    with logs.refuse_on_startup_error():
        settings = Settings()
    if not settings.proxy_served and not settings.shim_enabled:
        logs.refuse(
            "no component is on: set PII_PROXY_PII_DETECTION_ENABLED, "
            "PII_PROXY_SECRET_DETECTION_ENABLED or PII_PROXY_SHIM_ENABLED to true"
        )
    sidecar_on = "privatemode" in os.environ.get("COMPOSE_PROFILES", "").split(",")
    if settings.needs_privatemode and not sidecar_on:
        _refuse_without_sidecar(settings)
    _refuse_port_clash(settings)
    token = require_token(settings) if settings.shim_enabled else None
    _refuse_unreadable_lists(settings.lists_path)
    proxy, viewer, shim = None, None, None
    with logs.refuse_on_startup_error():
        if settings.proxy_served:
            engine = build_engine() if settings.pii_detection_enabled else None
            proxy = build_app(settings, engine)
    if settings.viewer_served:
        viewer = create_viewer_app(settings.trace_dir, settings.viewer_port)
    if token is not None:
        shim = create_shim_app(settings.confidential_url, token)
    return Plan(settings, sidecar_on, proxy, viewer, shim)


def _refuse_without_sidecar(settings: Settings) -> None:
    on = [
        name
        for name, enabled in (
            ("PII_PROXY_CONFIDENTIAL_ENABLED", settings.confidential_enabled),
            ("PII_PROXY_MEDIA_ENABLED", settings.media_enabled),
            ("PII_PROXY_SHIM_ENABLED", settings.shim_enabled),
        )
        if enabled
    ]
    logs.refuse(
        f"{', '.join(on)} need the Privatemode sidecar: set COMPOSE_PROFILES=privatemode, "
        "or switch them off"
    )


def _refuse_port_clash(settings: Settings) -> None:
    served = {
        "PII_PROXY_PORT": settings.port if settings.proxy_served else None,
        "PII_PROXY_VIEWER_PORT": settings.viewer_port if settings.viewer_served else None,
        "PII_PROXY_SHIM_PORT": settings.shim_port if settings.shim_enabled else None,
    }
    ports = [(name, port) for name, port in served.items() if port is not None]
    clashes = [
        f"{a} and {b} are both {port_a}"
        for i, (a, port_a) in enumerate(ports)
        for b, port_b in ports[i + 1 :]
        if port_a == port_b
    ]
    clashes += [
        f"{name} is {port}, the readiness port" for name, port in ports if port == READINESS_PORT
    ]
    if clashes:
        logs.refuse("served ports clash: " + "; ".join(clashes))


def _refuse_unreadable_lists(path: Path) -> None:
    try:
        with path.open("rb"):
            pass
    except FileNotFoundError:
        return  # no lists file reads as empty lists (operator_lists.load)
    except OSError as e:
        logs.refuse(f"lists file unreadable: {e.strerror}: {str(path)!r}; {LISTS_FIX}")


class _Server(uvicorn.Server):
    # The entry point handles SIGTERM and SIGINT once for every server; a server installing its
    # own handlers would leave only the last one told to stop.
    def capture_signals(self) -> contextlib.AbstractContextManager[None]:
        return contextlib.nullcontext()


def _server(app: ASGIApp, host: str, port: int) -> _Server:
    # No access log: a request line can carry a query string.
    return _Server(uvicorn.Config(app, host=host, port=port, log_config=None, access_log=False))


async def _serve_until_done(server: _Server) -> None:
    with contextlib.suppress(SystemExit):  # a failed start exits, after uvicorn logged why
        await server.serve()


async def serve(plan: Plan) -> int:
    """Serves until a signal (exit 0) or until any server or the checks end on their own (1)."""
    settings = plan.settings
    servers: dict[str, _Server] = {}
    if plan.proxy is not None:
        servers["proxy"] = _server(plan.proxy, BIND_HOST, settings.port)
    if plan.viewer is not None:
        servers["viewer"] = _server(plan.viewer, BIND_HOST, settings.viewer_port)
    if plan.shim is not None:
        servers["shim"] = _server(plan.shim, BIND_HOST, settings.shim_port)
    secrets = plan.proxy.state.secrets if plan.proxy is not None else None
    readiness = Readiness(settings, servers, secrets, sidecar_on=plan.sidecar_on)
    every = {
        **servers,
        "readiness": _server(create_readiness_app(readiness), READINESS_HOST, READINESS_PORT),
    }
    on = [name for name, c in readiness.report()["components"].items() if c["on"]]
    log.info("components on: %s", ", ".join(on))

    signalled = False

    def stop() -> None:
        nonlocal signalled
        signalled = True
        for server in every.values():
            server.should_exit = True

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop)
    running = {asyncio.create_task(_serve_until_done(s)): name for name, s in every.items()}
    checks = asyncio.create_task(readiness.run())
    done, _ = await asyncio.wait([*running, checks], return_when=asyncio.FIRST_COMPLETED)
    if not signalled:
        for task in done:
            name = running.get(task, "readiness checks")
            if task.exception() is not None:
                log.error("%s failed; stopping", name, exc_info=task.exception())
            else:
                log.error("%s ended on its own; stopping", name)
    for server in every.values():
        server.should_exit = True
    await asyncio.wait(running)
    checks.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await checks
    await readiness.aclose()
    return 0 if signalled else 1


def main() -> None:
    logs.configure()
    plan = decide()
    sys.exit(asyncio.run(serve(plan)))


if __name__ == "__main__":
    main()
