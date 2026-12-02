"""Liveness and readiness of the container (contracts/readiness.md, research R4).

Background checks keep each component's latest state; `GET /ready` returns it and checks nothing
itself. A state is "ok" or a reason from data-model.md's fixed set: nothing from a request.
"""

import asyncio
import contextlib
import logging
import math
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any, Protocol

import httpx
from pydantic import BaseModel, ValidationError
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from llm_pii_proxy.config import Settings
from llm_pii_proxy.errors import SecretDetectorUnavailable

log = logging.getLogger(__name__)

COMPONENTS = (
    "proxy",
    "pii_detection",
    "secret_detection",
    "confidential_pass",
    "media_conversion",
    "tracing",
    "viewer",
    "shim",
    "sidecar",
)
SERVERS = ("proxy", "viewer", "shim")
OK = "ok"
SERVER_INTERVAL_S = 2.0
SECRET_INTERVAL_S = 10.0
SIDECAR_INTERVAL_S = 2.0
SIDECAR_CONNECT_TIMEOUT_S = 1.0
# The models call reaches Privatemode: every 2 s until it passes, then once a minute.
MODELS_RETRY_S = 2.0
MODELS_INTERVAL_S = 60.0
MODELS_TIMEOUT_S = 10.0
MODELS_TICK_S = 1.0
PROBE = ["readiness probe"]


class Server(Protocol):
    started: bool
    should_exit: bool


class SecretProbe(Protocol):
    async def detect(self, texts: Sequence[str]) -> Any: ...


Connect = Callable[[str, int], Awaitable[None]]


class _Model(BaseModel):
    id: str


class _Models(BaseModel):
    data: list[_Model]


async def open_tcp(host: str, port: int) -> None:
    _, writer = await asyncio.open_connection(host, port)
    writer.close()
    with contextlib.suppress(OSError):  # the connect was the check
        await writer.wait_closed()


class Readiness:
    def __init__(
        self,
        settings: Settings,
        servers: Mapping[str, Server],
        secrets: SecretProbe | None,
        *,
        sidecar_on: bool,
        connect: Connect = open_tcp,
    ) -> None:
        if (secrets is not None) != settings.secret_detection_enabled:
            raise ValueError("a secret detector is given exactly when secret detection is on")
        self._servers = servers
        self._secrets = secrets
        self._connect = connect
        self._on = {
            "proxy": settings.proxy_served,
            "pii_detection": settings.pii_detection_enabled,
            "secret_detection": settings.secret_detection_enabled,
            "confidential_pass": settings.confidential_enabled,
            "media_conversion": settings.media_enabled,
            "tracing": settings.tracing_on,
            "viewer": settings.viewer_served,
            "shim": settings.shim_enabled,
            "sidecar": sidecar_on,
        }
        self._feature_models = {
            "confidential_pass": (settings.confidential_model,),
            "media_conversion": (settings.media_ocr_model, settings.media_vision_model),
        }
        self._needed_models = [
            model
            for feature, models in self._feature_models.items()
            if self._on[feature]
            for model in models
        ]
        sidecar = httpx.URL(settings.confidential_url)
        self._sidecar_address = (
            sidecar.host,
            sidecar.port or (443 if sidecar.scheme == "https" else 80),
        )
        self._models_client = (
            httpx.AsyncClient(base_url=settings.confidential_url, timeout=MODELS_TIMEOUT_S)
            if sidecar_on
            else None
        )
        self._server_states = dict.fromkeys(SERVERS, "starting")
        self._secret_state = "starting"
        self._reachable: bool | None = None  # None: not checked yet
        self._models_state: str | None = None  # None: no models call answered yet
        self._listed: frozenset[str] | None = None
        self._models_due = -math.inf
        self._states = self._current()

    def report(self) -> dict[str, Any]:
        components: dict[str, dict[str, Any]] = {}
        for name in COMPONENTS:
            state = self._states.get(name)
            if state is None:
                components[name] = {"on": False}
            elif state == OK:
                components[name] = {"on": True, "ok": True}
            else:
                components[name] = {"on": True, "ok": False, "reason": state}
        ready = all(c.get("ok", True) for c in components.values())
        return {"ready": ready, "components": components}

    async def run(self) -> None:
        """Runs every check on its schedule until cancelled."""
        async with asyncio.TaskGroup() as checks:
            checks.create_task(self._servers_loop())
            if self._secrets is not None:
                checks.create_task(self._secrets_loop())
            if self._models_client is not None:
                checks.create_task(self._sidecar_loop())
                checks.create_task(self._models_loop())

    async def aclose(self) -> None:
        if self._models_client is not None:
            await self._models_client.aclose()

    def check_servers(self) -> None:
        for name in SERVERS:
            self._server_states[name] = _server_state(self._servers.get(name))
        self._update()

    async def probe_secrets(self) -> bool:
        """Scans the probe text; returns False without scanning until the proxy server started.
        No timeout of its own: the detector's call timeout bounds it (research R4)."""
        proxy = self._servers.get("proxy")
        if self._secrets is None or proxy is None or not proxy.started:
            return False
        try:
            await self._secrets.detect(PROBE)
        except SecretDetectorUnavailable:
            self._secret_state = "not answering"
        else:
            self._secret_state = OK
        self._update()
        return True

    async def check_sidecar(self) -> None:
        try:
            async with asyncio.timeout(SIDECAR_CONNECT_TIMEOUT_S):
                await self._connect(*self._sidecar_address)
        except OSError:  # TimeoutError included
            self._reachable = False
            self._models_due = -math.inf  # call again at once once reachable
        else:
            self._reachable = True
        self._update()

    async def check_models(self, now: float) -> None:
        """Calls `GET /v1/models` when the sidecar is reachable and the call is due."""
        if self._models_client is None or not self._reachable or now < self._models_due:
            return
        self._models_state, self._listed = await self._call_models()
        self._models_due = now + (MODELS_INTERVAL_S if self._models_state == OK else MODELS_RETRY_S)
        self._update()

    async def _call_models(self) -> tuple[str, frozenset[str] | None]:
        assert self._models_client is not None
        try:
            response = await self._models_client.get("/v1/models")
        except httpx.HTTPError:
            return "not answering", None
        if response.status_code != 200:
            return f"status {response.status_code}", None
        try:
            listed = frozenset(m.id for m in _Models.model_validate_json(response.content).data)
        except ValidationError:
            return "not answering", None
        missing = [model for model in self._needed_models if model not in listed]
        return (f"model missing: {missing[0]}" if missing else OK), listed

    async def _servers_loop(self) -> None:
        while True:
            self.check_servers()
            await asyncio.sleep(SERVER_INTERVAL_S)

    async def _secrets_loop(self) -> None:
        while True:
            probed = await self.probe_secrets()
            await asyncio.sleep(SECRET_INTERVAL_S if probed else SERVER_INTERVAL_S)

    async def _sidecar_loop(self) -> None:
        while True:
            await self.check_sidecar()
            await asyncio.sleep(SIDECAR_INTERVAL_S)

    async def _models_loop(self) -> None:
        while True:
            await self.check_models(time.monotonic())
            await asyncio.sleep(MODELS_TICK_S)

    def _sidecar_state(self) -> str:
        if self._reachable is False:
            return "unreachable"
        return self._models_state or "not checked yet"

    def _needs_sidecar(self, own: str, models: Sequence[str] = ()) -> str:
        """A feature's state: its own state, then the sidecar's, then its models."""
        if own != OK:
            return own
        sidecar = self._sidecar_state()
        if sidecar == "unreachable":
            return "sidecar unreachable"
        if self._listed is not None:
            for model in models:
                if model not in self._listed:
                    return f"model missing: {model}"
        return OK if sidecar == OK else "sidecar not ready"

    def _current(self) -> dict[str, str]:
        states = {
            "proxy": self._server_states["proxy"],
            "pii_detection": OK,  # startup fails without the engine
            "secret_detection": self._secret_state,
            "confidential_pass": self._needs_sidecar(OK, self._feature_models["confidential_pass"]),
            "media_conversion": self._needs_sidecar(OK, self._feature_models["media_conversion"]),
            "tracing": OK,  # startup fails without the trace directory
            "viewer": self._server_states["viewer"],
            "shim": self._needs_sidecar(self._server_states["shim"]),
            "sidecar": self._sidecar_state(),
        }
        return {name: state for name, state in states.items() if self._on[name]}

    def _update(self) -> None:
        states = self._current()
        for name, state in states.items():
            old = self._states[name]
            if state != old:
                reason = None if state == OK else state
                log.info(
                    "%s: %s -> %s",
                    name,
                    old,
                    state,
                    extra={"component": name, "from": old, "to": state, "reason": reason},
                )
        self._states = states


def _server_state(server: Server | None) -> str:
    if server is not None and server.should_exit:
        return "exited"
    if server is not None and server.started:
        return OK
    return "starting"


def create_readiness_app(readiness: Readiness) -> Starlette:
    async def live(_: Request) -> Response:
        return JSONResponse({"live": True})

    async def ready(_: Request) -> Response:
        report = readiness.report()
        return JSONResponse(report, status_code=200 if report["ready"] else 503)

    async def not_found(_: Request, __: Exception) -> Response:
        return Response(status_code=404)

    return Starlette(
        routes=[Route("/live", live, methods=["GET"]), Route("/ready", ready, methods=["GET"])],
        exception_handlers={404: not_found, 405: not_found},
    )
