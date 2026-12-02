"""Trace storage in the `traces` volume (quickstart V11, FR-021)."""

import subprocess

import httpx

from tests.container.conftest import SESSION, WAIT_TIMEOUT_S, v1_body

SESSION_ID = SESSION["x-claude-code-session-id"]


def listed(deployment) -> list[str]:
    r = httpx.get(f"{deployment.viewer}/traces", timeout=30)
    r.raise_for_status()
    return [f["name"] for f in r.json()["files"]]


def restart_main(deployment) -> None:
    deployment.compose("restart", "main")
    # A restart resets the health status; `up --wait` changes nothing and waits for healthy again.
    deployment.compose("up", "-d", "--no-build", "--wait", "--wait-timeout", str(WAIT_TIMEOUT_S))


def test_traces_kept_in_the_volume_across_a_restart(deployment):
    deployment.up(PII_PROXY_TRACE_LEGS="upstream_out")
    r = httpx.post(f"{deployment.proxy}/v1/messages", json=v1_body(), headers=SESSION, timeout=60)
    assert r.status_code == 200
    assert listed(deployment) == [f"{SESSION_ID}.jsonl"]

    volume = f"{deployment.project}_traces"
    volumes = subprocess.run(
        ["docker", "volume", "ls", "-q", "--filter", f"name=^{volume}$"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    assert volumes == [volume]

    restart_main(deployment)
    assert listed(deployment) == [f"{SESSION_ID}.jsonl"]


def test_oldest_traces_go_over_the_cap(deployment):
    # Secret detection only: Presidio on megabytes of filler would only slow the test down.
    deployment.up(
        PII_PROXY_TRACE_LEGS="upstream_out",
        PII_PROXY_TRACE_MAX_MB="1",
        PII_PROXY_PII_DETECTION_ENABLED="false",
    )
    filler = "lorem ipsum dolor " * 25_000  # 450 KB: three of them pass 1 MiB, two do not
    sessions = [f"container-test-cap-{i}" for i in range(3)]
    for session in sessions:
        r = httpx.post(
            f"{deployment.proxy}/v1/messages",
            json=v1_body(filler),
            headers={"x-claude-code-session-id": session},
            timeout=60,
        )
        assert r.status_code == 200
    assert listed(deployment) == [f"{s}.jsonl" for s in sessions]

    # The startup sweep; the 5-minute one is the same call.
    restart_main(deployment)
    assert listed(deployment) == [f"{s}.jsonl" for s in sessions[1:]]
