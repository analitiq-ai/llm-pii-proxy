"""The container scrubs as a checkout run does (SC-003): the same requests go to the container and
to an in-process `build_app` with the same settings, and both forward identical bodies."""

import json
import os

import httpx
import respx

from llm_pii_proxy.__main__ import build_app
from llm_pii_proxy.config import Settings
from tests.conftest import FIXTURES, SECRET_DETECTOR_BINARY, UPSTREAM
from tests.container.conftest import SESSION, V1_TEXT, v1_body
from tests.integration.conftest import message_response

PROJECT = FIXTURES / "pii-project"
TEXTS = [V1_TEXT, *((PROJECT / n).read_text() for n in ("customers.csv", ".env", "CLAUDE.md"))]


async def test_container_forwards_what_a_checkout_run_forwards(
    deployment, presidio_engine, monkeypatch
):
    deployment.up()
    for text in TEXTS:
        r = httpx.post(
            f"{deployment.proxy}/v1/messages", json=v1_body(text), headers=SESSION, timeout=60
        )
        assert r.status_code == 200
    from_container = deployment.recorded()

    # The container's defaults, not the developer's shell.
    for name in list(os.environ):
        if name.startswith("PII_PROXY_"):
            monkeypatch.delenv(name)
    settings = Settings(
        upstream_url=UPSTREAM,
        lists_path=deployment.lists_file,
        secret_detector_path=SECRET_DETECTOR_BINARY,
    )
    app = build_app(settings, presidio_engine)
    with respx.mock(base_url=UPSTREAM) as upstream:
        upstream.post("/v1/messages").mock(return_value=message_response("ok"))
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://proxy") as proxy:
                for text in TEXTS:
                    r = await proxy.post("/v1/messages", json=v1_body(text), headers=SESSION)
                    assert r.status_code == 200
        in_process = [json.loads(call.request.content) for call in upstream.calls]

    assert len(from_container) == len(TEXTS)
    assert from_container == in_process
