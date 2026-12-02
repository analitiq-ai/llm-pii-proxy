"""Readiness (contracts/readiness.md; data-model.md § Readiness report, § Sidecar check states)."""

import asyncio
import logging
import time
from types import SimpleNamespace

import httpx
import pytest
import respx

from llm_pii_proxy.config import Settings
from llm_pii_proxy.errors import SecretDetectorUnavailable
from llm_pii_proxy.readiness import COMPONENTS, Readiness, create_readiness_app

SIDECAR = "http://privatemode.test:8080"
MODELS = ["gpt-oss-120b", "deepseek-ocr-2", "glm-5.3-flash"]


class FakeDetector:
    def __init__(self) -> None:
        self.failing = False
        self.calls: list[list[str]] = []

    async def detect(self, texts):
        self.calls.append(list(texts))
        if self.failing:
            raise SecretDetectorUnavailable("detector down")
        return [[] for _ in texts]


class FakeConnect:
    def __init__(self) -> None:
        self.up = True
        self.calls: list[tuple[str, int]] = []

    async def __call__(self, host: str, port: int) -> None:
        self.calls.append((host, port))
        if not self.up:
            raise ConnectionRefusedError()


def server(started=False, should_exit=False):
    return SimpleNamespace(started=started, should_exit=should_exit)


def models_answer(*ids: str) -> httpx.Response:
    return httpx.Response(200, json={"object": "list", "data": [{"id": i} for i in ids]})


@pytest.fixture
def sidecar():
    with respx.mock(base_url=SIDECAR, assert_all_called=False) as router:
        yield router


@pytest.fixture
async def make(sidecar):
    made: list[Readiness] = []

    def make_readiness(servers=None, secrets=None, *, sidecar_on=False, connect=None, **settings):
        settings.setdefault("confidential_url", SIDECAR)
        readiness = Readiness(
            Settings(**settings),
            servers if servers is not None else {"proxy": server(started=True)},
            secrets,
            sidecar_on=sidecar_on,
            connect=connect or FakeConnect(),
        )
        made.append(readiness)
        return readiness

    yield make_readiness
    for readiness in made:
        await readiness.aclose()


def state(readiness: Readiness, component: str) -> dict:
    return readiness.report()["components"][component]


# Report shape


async def test_report_lists_every_component_in_order(make):
    report = make(secrets=FakeDetector()).report()
    assert (
        list(report["components"])
        == list(COMPONENTS)
        == [
            "proxy",
            "pii_detection",
            "secret_detection",
            "confidential_pass",
            "media_conversion",
            "tracing",
            "viewer",
            "shim",
            "sidecar",
        ]
    )


async def test_off_components_have_only_on_false(make):
    report = make(secrets=FakeDetector()).report()
    for name in ("confidential_pass", "media_conversion", "tracing", "viewer", "shim", "sidecar"):
        assert report["components"][name] == {"on": False}


async def test_ok_and_reason_only_when_on_reason_only_when_not_ok(make):
    readiness = make({"proxy": server()}, FakeDetector(), trace_legs="upstream_out")
    readiness.check_servers()
    assert state(readiness, "proxy") == {"on": True, "ok": False, "reason": "starting"}
    assert state(readiness, "pii_detection") == {"on": True, "ok": True}
    assert state(readiness, "tracing") == {"on": True, "ok": True}
    assert readiness.report()["ready"] is False


async def test_ready_when_every_on_component_is_ok(make):
    readiness = make(secrets=FakeDetector())
    readiness.check_servers()
    await readiness.probe_secrets()
    assert readiness.report()["ready"] is True


async def test_detectors_off_are_not_listed_as_on(make):
    readiness = make(secrets=None, secret_detection_enabled=False)
    readiness.check_servers()
    assert state(readiness, "secret_detection") == {"on": False}
    assert readiness.report()["ready"] is True


# Servers


async def test_server_starting_then_ok_then_exited(make):
    proxy = server()
    readiness = make({"proxy": proxy}, FakeDetector())
    readiness.check_servers()
    assert state(readiness, "proxy")["reason"] == "starting"
    proxy.started = True
    readiness.check_servers()
    assert state(readiness, "proxy") == {"on": True, "ok": True}
    proxy.should_exit = True
    readiness.check_servers()
    assert state(readiness, "proxy")["reason"] == "exited"


async def test_viewer_listed_with_tracing_on(make):
    viewer = server()
    readiness = make(
        {"proxy": server(started=True), "viewer": viewer}, FakeDetector(), trace_legs="upstream_out"
    )
    readiness.check_servers()
    assert state(readiness, "viewer")["reason"] == "starting"
    viewer.started = True
    readiness.check_servers()
    assert state(readiness, "viewer") == {"on": True, "ok": True}


# Secret detection


async def test_secret_probe_waits_for_the_proxy_server(make):
    detector = FakeDetector()
    proxy = server()
    readiness = make({"proxy": proxy}, detector)
    await readiness.probe_secrets()
    assert detector.calls == []
    assert state(readiness, "secret_detection")["reason"] == "starting"
    proxy.started = True
    await readiness.probe_secrets()
    assert detector.calls == [["readiness probe"]]
    assert state(readiness, "secret_detection") == {"on": True, "ok": True}


async def test_secret_probe_ok_then_not_answering(make):
    detector = FakeDetector()
    readiness = make(secrets=detector)
    await readiness.probe_secrets()
    assert state(readiness, "secret_detection")["ok"] is True
    detector.failing = True
    await readiness.probe_secrets()
    assert state(readiness, "secret_detection") == {
        "on": True,
        "ok": False,
        "reason": "not answering",
    }


# Logging


async def test_each_state_change_logs_one_record(make, caplog):
    proxy = server()
    readiness = make({"proxy": proxy}, FakeDetector())
    caplog.set_level(logging.INFO, logger="llm_pii_proxy.readiness")
    readiness.check_servers()
    readiness.check_servers()
    proxy.started = True
    readiness.check_servers()
    readiness.check_servers()
    changes = [r for r in caplog.records if hasattr(r, "component")]
    assert [(r.component, r.__dict__["from"], r.to, r.reason) for r in changes] == [
        ("proxy", "starting", "ok", None)
    ]


# HTTP


async def test_live_ready_and_other_routes(make):
    readiness = make(secrets=FakeDetector())
    app = create_readiness_app(readiness)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8790"
    ) as client:
        live = await client.get("/live")
        assert (live.status_code, live.json()) == (200, {"live": True})
        not_ready = await client.get("/ready")
        assert not_ready.status_code == 503
        assert not_ready.json() == readiness.report()
        readiness.check_servers()
        await readiness.probe_secrets()
        ready = await client.get("/ready")
        assert (ready.status_code, ready.json()["ready"]) == (200, True)
        for method, path in (("GET", "/"), ("GET", "/readyx"), ("POST", "/ready")):
            assert (await client.request(method, path)).status_code == 404


# Sidecar (US2)


async def test_shim_needs_its_server_and_the_sidecar(make, sidecar):
    sidecar.get("/v1/models").mock(return_value=models_answer(*MODELS))
    shim = server()
    connect = FakeConnect()
    readiness = make(
        {"proxy": server(started=True), "shim": shim},
        FakeDetector(),
        sidecar_on=True,
        connect=connect,
        shim_enabled=True,
    )
    readiness.check_servers()
    assert state(readiness, "shim")["reason"] == "starting"
    shim.started = True
    readiness.check_servers()
    assert state(readiness, "shim")["reason"] == "sidecar not ready"
    await readiness.check_sidecar()
    await readiness.check_models(time.monotonic())
    assert state(readiness, "shim") == {"on": True, "ok": True}
    connect.up = False
    await readiness.check_sidecar()
    assert state(readiness, "shim")["reason"] == "sidecar unreachable"
    shim.should_exit = True
    readiness.check_servers()
    assert state(readiness, "shim")["reason"] == "exited"


def sidecar_readiness(make, connect=None, **features):
    return make(
        {"proxy": server(started=True)},
        FakeDetector(),
        sidecar_on=True,
        connect=connect or FakeConnect(),
        **features,
    )


async def test_sidecar_not_checked_yet_then_unreachable(make):
    connect = FakeConnect()
    readiness = sidecar_readiness(make, connect, confidential_enabled=True)
    assert state(readiness, "sidecar")["reason"] == "not checked yet"
    connect.up = False
    await readiness.check_sidecar()
    assert connect.calls == [("privatemode.test", 8080)]
    assert state(readiness, "sidecar")["reason"] == "unreachable"
    assert state(readiness, "confidential_pass")["reason"] == "sidecar unreachable"
    connect.up = True
    await readiness.check_sidecar()
    assert state(readiness, "sidecar")["reason"] == "not checked yet"


async def test_sidecar_reachable_without_models_result_is_not_checked_yet(make):
    readiness = sidecar_readiness(make, confidential_enabled=True)
    await readiness.check_sidecar()
    assert state(readiness, "sidecar")["reason"] == "not checked yet"
    assert state(readiness, "confidential_pass")["reason"] == "sidecar not ready"


async def test_models_listed_makes_sidecar_and_features_ok(make, sidecar):
    sidecar.get("/v1/models").mock(return_value=models_answer(*MODELS))
    readiness = sidecar_readiness(make, confidential_enabled=True, media_enabled=True)
    await readiness.check_sidecar()
    await readiness.check_models(time.monotonic())
    for name in ("sidecar", "confidential_pass", "media_conversion"):
        assert state(readiness, name) == {"on": True, "ok": True}, name
    readiness.check_servers()
    await readiness.probe_secrets()
    assert readiness.report()["ready"] is True


@pytest.mark.parametrize(
    "answer,reason",
    [
        (httpx.Response(500), "status 500"),
        (httpx.Response(401), "status 401"),
        (httpx.ConnectTimeout("slow"), "not answering"),
        (httpx.Response(200, text="not json"), "not answering"),
        (models_answer("gpt-oss-120b"), "model missing: deepseek-ocr-2"),
    ],
)
async def test_models_call_failures(make, sidecar, answer, reason):
    route = sidecar.get("/v1/models")
    if isinstance(answer, Exception):
        route.mock(side_effect=answer)
    else:
        route.mock(return_value=answer)
    readiness = sidecar_readiness(make, confidential_enabled=True, media_enabled=True)
    await readiness.check_sidecar()
    await readiness.check_models(time.monotonic())
    assert state(readiness, "sidecar")["reason"] == reason


async def test_feature_reports_its_own_missing_model(make, sidecar):
    sidecar.get("/v1/models").mock(return_value=models_answer("gpt-oss-120b"))
    readiness = sidecar_readiness(make, confidential_enabled=True, media_enabled=True)
    await readiness.check_sidecar()
    await readiness.check_models(time.monotonic())
    assert state(readiness, "media_conversion")["reason"] == "model missing: deepseek-ocr-2"
    assert state(readiness, "confidential_pass")["reason"] == "sidecar not ready"


async def test_only_switched_on_features_models_are_expected(make, sidecar):
    sidecar.get("/v1/models").mock(return_value=models_answer("gpt-oss-120b"))
    readiness = sidecar_readiness(make, confidential_enabled=True)
    await readiness.check_sidecar()
    await readiness.check_models(time.monotonic())
    assert state(readiness, "sidecar") == {"on": True, "ok": True}
    assert state(readiness, "confidential_pass") == {"on": True, "ok": True}


async def test_sidecar_unreachable_after_ok_keeps_last_models_result(make, sidecar):
    sidecar.get("/v1/models").mock(return_value=models_answer(*MODELS))
    connect = FakeConnect()
    readiness = sidecar_readiness(make, connect, confidential_enabled=True)
    await readiness.check_sidecar()
    await readiness.check_models(time.monotonic())
    connect.up = False
    await readiness.check_sidecar()
    assert state(readiness, "sidecar")["reason"] == "unreachable"
    assert state(readiness, "confidential_pass")["reason"] == "sidecar unreachable"
    connect.up = True
    await readiness.check_sidecar()
    assert state(readiness, "sidecar") == {"on": True, "ok": True}


async def test_models_call_timing(make, sidecar):
    route = sidecar.get("/v1/models").mock(return_value=httpx.Response(503))
    connect = FakeConnect()
    readiness = sidecar_readiness(make, connect, confidential_enabled=True)
    t = 1000.0
    await readiness.check_models(t)
    assert route.call_count == 0  # not reachable yet: no call
    await readiness.check_sidecar()

    # Every 2 s until it first succeeds.
    for step, expected in ((0, 1), (1, 1), (2, 2), (4, 3)):
        await readiness.check_models(t + step)
        assert route.call_count == expected, step
    route.mock(return_value=models_answer(*MODELS))
    await readiness.check_models(t + 6)
    assert route.call_count == 4

    # Then every 60 s.
    await readiness.check_models(t + 8)
    await readiness.check_models(t + 65)
    assert route.call_count == 4
    await readiness.check_models(t + 66)
    assert route.call_count == 5

    # Again at once after the sidecar was unreachable.
    connect.up = False
    await readiness.check_sidecar()
    await readiness.check_models(t + 67)
    assert route.call_count == 5
    connect.up = True
    await readiness.check_sidecar()
    await readiness.check_models(t + 68)
    assert route.call_count == 6


async def test_not_ready_within_3_s_of_the_sidecar_failing(make, sidecar):
    sidecar.get("/v1/models").mock(return_value=models_answer(*MODELS))
    connect = FakeConnect()
    readiness = sidecar_readiness(make, connect, confidential_enabled=True)
    task = asyncio.create_task(readiness.run())
    try:
        async with asyncio.timeout(5):
            while not readiness.report()["ready"]:
                await asyncio.sleep(0.05)
        connect.up = False
        failed_at = time.monotonic()
        async with asyncio.timeout(5):
            while readiness.report()["ready"]:
                await asyncio.sleep(0.05)
        assert time.monotonic() - failed_at <= 3
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
