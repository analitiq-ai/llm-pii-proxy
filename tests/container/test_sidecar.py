"""The Privatemode sidecar, stubbed (quickstart V3, V4 and V6; US2, SC-005, FR-008, FR-014)."""

import time

import httpx

from tests.container.conftest import SESSION, refusal, scrubbed, v1_body

SIDECAR_ON = {"COMPOSE_PROFILES": "privatemode", "PII_PROXY_CONFIDENTIAL_ENABLED": "true"}
GOALKEEPER = "Test note: the tallest goalkeeper on the 1998 village football team asked about it."


def send(deployment, text: str = GOALKEEPER) -> httpx.Response:
    body = v1_body(text)
    return httpx.post(f"{deployment.proxy}/v1/messages", json=body, headers=SESSION, timeout=60)


def wait_ready(deployment, ready: bool, within_s: float) -> float:
    """Seconds until `/ready` says `ready`; fails past `within_s`."""
    began = time.monotonic()
    while time.monotonic() - began < within_s:
        if deployment.report()["ready"] is ready:
            return time.monotonic() - began
        time.sleep(0.5)
    raise AssertionError(f"ready is not {ready} within {within_s} s")


def test_confidential_pass_through_the_sidecar(deployment):
    deployment.up(**SIDECAR_ON)
    components = deployment.report()["components"]
    assert components["sidecar"] == {"on": True, "ok": True}
    assert components["confidential_pass"] == {"on": True, "ok": True}

    r = send(deployment)
    assert r.status_code == 200
    assert scrubbed(r.headers["x-pii-proxy-scrubbed"]) == {"CONTEXT": 1}
    [forwarded] = deployment.recorded()
    assert "goalkeeper" not in forwarded["messages"][0]["content"]
    assert "PII_CONTEXT_0001" in forwarded["messages"][0]["content"]

    port = deployment.compose("port", "privatemode", "8080", check=False)
    assert port.returncode != 0 or not port.stdout.strip()


def test_confidential_pass_without_the_profile_refuses(deployment):
    msg = refusal(deployment.run_main(PII_PROXY_CONFIDENTIAL_ENABLED="true"))
    assert "PII_PROXY_CONFIDENTIAL_ENABLED" in msg
    assert "COMPOSE_PROFILES=privatemode" in msg


def test_missing_key_file_fails_up(deployment):
    result = deployment.start(**SIDECAR_ON, PII_DEPLOY_PRIVATEMODE_KEY_FILE="/nonexistent")
    assert result.returncode != 0
    assert "bind source path does not exist" in result.stderr


def test_sidecar_stopped_turns_not_ready_and_forwards_nothing(deployment):
    deployment.up(**SIDECAR_ON)
    deployment.compose("stop", "privatemode")
    wait_ready(deployment, False, within_s=10)

    r = send(deployment)
    assert r.status_code == 503
    assert r.headers["retry-after"] == "5"
    assert deployment.recorded() == []

    deployment.compose("start", "privatemode")
    wait_ready(deployment, True, within_s=60)


def test_sidecar_is_hardened(deployment):
    deployment.up(**SIDECAR_ON)
    sidecar = deployment.inspect("privatemode")
    assert sidecar["Config"]["User"] == "10001:10001"
    host = sidecar["HostConfig"]
    assert host["ReadonlyRootfs"] is True
    assert host["CapDrop"] == ["ALL"]
    assert "no-new-privileges:true" in host["SecurityOpt"]
    assert host["Tmpfs"] == {"/workspace": "uid=10001,gid=10001,mode=0700"}
    assert not host["PortBindings"]
