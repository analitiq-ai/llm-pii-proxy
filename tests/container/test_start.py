"""Default start (quickstart V1; SC-001, SC-002, FR-014, FR-015)."""

import socket
import subprocess
import time

import httpx
import pytest

from tests.container.conftest import IMAGE, SESSION, V1_VALUES, json_lines, scrubbed, v1_body


def non_loopback_address() -> str | None:
    # A UDP "connect" picks the outgoing interface without sending anything.
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("192.0.2.1", 9))
        except OSError:
            return None
        address = s.getsockname()[0]
    return None if address.startswith("127.") else address


def test_default_start(deployment):
    assert deployment.up() < 60

    components = deployment.report()["components"]
    for name in ("proxy", "pii_detection", "secret_detection"):
        assert components[name] == {"on": True, "ok": True}, name
    for name in ("confidential_pass", "media_conversion", "tracing", "viewer", "shim", "sidecar"):
        assert components[name] == {"on": False}, name

    r = httpx.post(f"{deployment.proxy}/v1/messages", json=v1_body(), headers=SESSION, timeout=60)
    assert r.status_code == 200
    counts = scrubbed(r.headers["x-pii-proxy-scrubbed"])
    assert {"EMAIL", "PHONE", "SECRET"} <= counts.keys()
    [forwarded] = deployment.recorded()
    content = forwarded["messages"][0]["content"]
    assert "PII_EMAIL_0001" in content and "PII_PHONE_0001" in content
    assert "PII_SECRET_0001" in content
    assert not any(value in content for value in V1_VALUES)

    assert httpx.head(f"{deployment.proxy}/api/hello", timeout=10).status_code == 200

    logs = deployment.logs()
    lines = logs.splitlines()
    assert lines and len(json_lines(logs)) == len(lines)
    assert not any(value in logs for value in V1_VALUES)


def test_ports_on_loopback_only(deployment):
    deployment.up()
    bindings = deployment.inspect()["NetworkSettings"]["Ports"]
    published = [b for found in bindings.values() if found for b in found]
    assert published
    assert {b["HostIp"] for b in published} == {"127.0.0.1"}

    address = non_loopback_address()
    if address is None:
        pytest.skip("no non-loopback address on this runner")
    port = deployment.ports["PII_PROXY_PORT"]
    with pytest.raises(httpx.TransportError):
        httpx.head(f"http://{address}:{port}/api/hello", timeout=3)


def test_main_is_hardened(deployment):
    deployment.up()
    main = deployment.inspect()
    assert main["Config"]["User"] == "10001:10001"
    host = main["HostConfig"]
    assert host["ReadonlyRootfs"] is True
    assert host["CapDrop"] == ["ALL"]
    assert "no-new-privileges:true" in host["SecurityOpt"]
    assert list(host["Tmpfs"]) == ["/tmp"]
    writable = [m["Destination"] for m in main["Mounts"] if m["RW"]]
    assert writable == ["/traces"]


def test_ready_with_no_network():
    name = f"llm-pii-proxy-test-offline-{time.monotonic_ns()}"
    subprocess.run(
        ["docker", "run", "-d", "--network", "none", "--name", name, IMAGE],
        check=True,
        capture_output=True,
    )
    try:
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            health = ["docker", "exec", name, "python", "-m", "llm_pii_proxy.health"]
            if subprocess.run(health, capture_output=True).returncode == 0:
                return
            time.sleep(1)
        pytest.fail("not ready within 60 s without a network")
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True)
