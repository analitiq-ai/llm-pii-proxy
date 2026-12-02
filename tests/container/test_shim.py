"""The shim, with the stub Privatemode (quickstart V7 and V2's last row; US3, FR-020)."""

import secrets

import httpx
import pytest

from tests.container.conftest import IMAGE, json_lines, refusal, stream_holds

TOKEN = f"test-shim-token-{secrets.token_hex(16)}"
AUTH = {"authorization": f"Bearer {TOKEN}"}
SHIM_ON = {
    "COMPOSE_PROFILES": "privatemode",
    "PII_PROXY_SHIM_ENABLED": "true",
    "PII_PROXY_SHIM_TOKEN": TOKEN,
}
MESSAGES = {
    "model": "glm-5.3-flash",
    "max_tokens": 10,
    "messages": [{"role": "user", "content": "hi"}],
}
# A published port nothing serves in the container: Docker accepts the connection and closes it.
EMPTY_REPLY = (httpx.RemoteProtocolError, httpx.ReadError)


def shim_records(deployment) -> list[tuple]:
    records = json_lines(deployment.logs())
    return [
        (r["method"], r["path"], r["status"], r["thinking_disabled"])
        for r in records
        if r["msg"] == "shim request"
    ]


def test_shim_through_the_sidecar(deployment):
    deployment.up(**SHIM_ON)
    assert deployment.report()["components"]["shim"] == {"on": True, "ok": True}
    url = f"{deployment.shim}/v1/messages"
    adaptive = MESSAGES | {"thinking": {"type": "adaptive"}}
    assert httpx.post(url, json=MESSAGES, headers=AUTH, timeout=30).status_code == 200
    assert httpx.post(url, json=adaptive, headers=AUTH, timeout=30).status_code == 200
    assert httpx.get(f"{deployment.shim}/props", headers=AUTH, timeout=30).status_code == 404
    for headers in ({}, {"authorization": "Bearer " + "0" * 64}):
        assert httpx.post(url, json=MESSAGES, headers=headers, timeout=30).status_code == 401

    [disabled, unchanged] = deployment.recorded("privatemode", 8080)
    assert disabled["path"] == unchanged["path"] == "/v1/messages"
    assert disabled["body"] == MESSAGES | {"thinking": {"type": "disabled"}}
    assert unchanged["body"] == adaptive
    assert "authorization" not in disabled["headers"]
    assert shim_records(deployment) == [
        ("POST", "/v1/messages", 200, True),
        ("POST", "/v1/messages", 200, False),
        ("GET", "/props", 404, False),
        ("POST", "/v1/messages", 401, False),
        ("POST", "/v1/messages", 401, False),
    ]

    # FR-020. Main's settings hold the token (research R18): the search finds it there.
    needle = TOKEN.encode()
    assert TOKEN in str(deployment.inspect("main"))
    places = {
        "docker inspect privatemode": str(deployment.inspect("privatemode")),
        "privatemode environment": deployment.compose("exec", "-T", "privatemode", "env").stdout,
        "main logs": deployment.logs("main"),
        "privatemode logs": deployment.logs("privatemode"),
    }
    for name, text in places.items():
        assert TOKEN not in text, name
    main = deployment.inspect("main")["Id"]
    assert not stream_holds(["docker", "export", main], needle), "docker export main"
    assert not stream_holds(["docker", "save", IMAGE], needle), "docker save"


def test_shim_off_leaves_its_port_unserved(deployment):
    deployment.up()
    with pytest.raises(EMPTY_REPLY):
        httpx.get(f"{deployment.shim}/v1/models", headers=AUTH, timeout=10)


def test_shim_without_a_token_refuses(deployment):
    msg = refusal(deployment.run_main(**(SHIM_ON | {"PII_PROXY_SHIM_TOKEN": ""})))
    assert "PII_PROXY_SHIM_TOKEN" in msg


def test_shim_alone_with_both_detectors_off(deployment):
    deployment.up(
        **SHIM_ON,
        PII_PROXY_PII_DETECTION_ENABLED="false",
        PII_PROXY_SECRET_DETECTION_ENABLED="false",
    )
    report = deployment.report()
    assert report["ready"] is True
    assert report["components"]["proxy"] == {"on": False}
    with pytest.raises(EMPTY_REPLY):
        httpx.head(f"{deployment.proxy}/api/hello", timeout=10)
    assert httpx.get(f"{deployment.shim}/v1/models", headers=AUTH, timeout=30).status_code == 200
