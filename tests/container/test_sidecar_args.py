"""The vendor sidecar accepts every argument compose.yaml gives it (research R13,
contracts/sidecar.md). It runs with no network, so it never contacts Privatemode."""

import json
import subprocess
import sys
import time
import uuid

import pytest

from tests.container.conftest import COMPOSE_FILES

KEY_PATH = "/run/secrets/privatemode_api_key"


@pytest.fixture
def vendor(deployment) -> tuple[str, list[str]]:
    """The sidecar's image and command as compose.yaml sets them; compose.test.yaml would replace
    both with the stub's."""
    deployment.write_env(COMPOSE_PROFILES="privatemode")
    out = deployment.compose("config", "--format", "json", files=COMPOSE_FILES[:1]).stdout
    sidecar = json.loads(out)["services"]["privatemode"]
    return sidecar["image"], sidecar["command"]


def run_sidecar(image: str, command: list[str], key_file) -> str:
    name = f"llm-pii-proxy-test-sidecar-{uuid.uuid4().hex[:8]}"
    subprocess.run(
        [
            "docker",
            "run",
            "-d",
            "--name",
            name,
            "--network",
            "none",
            "--user",
            "10001:10001",
            "--read-only",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges:true",
            "--tmpfs",
            "/workspace:uid=10001,gid=10001,mode=0700",
            "--mount",
            f"type=bind,source={key_file},target={KEY_PATH},readonly",
            image,
            *command,
        ],
        capture_output=True,
        check=True,
    )
    return name


def logs_until(name: str, marker: str, within_s: float = 30) -> str:
    """The container's logs once they hold `marker` or it has exited."""
    deadline = time.monotonic() + within_s
    while True:
        logs = subprocess.run(["docker", "logs", name], capture_output=True, text=True)
        output = logs.stdout + logs.stderr
        running = subprocess.run(
            ["docker", "inspect", "-f", "{{.State.Running}}", name], capture_output=True, text=True
        ).stdout.strip()
        if marker in output or running != "true" or time.monotonic() > deadline:
            return output
        time.sleep(0.5)


def test_vendor_image_accepts_the_arguments(deployment, vendor):
    image, command = vendor
    name = run_sidecar(image, command, deployment.key_file)
    try:
        output = logs_until(name, '"msg":"Starting proxy"')
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True)
    assert '"msg":"Starting proxy"' in output, output
    assert "unknown flag" not in output


# Docker Desktop refuses to mount a file its user can't read, before the sidecar starts.
@pytest.mark.skipif(sys.platform != "linux", reason="host file modes reach Linux only")
def test_unreadable_key_file_stops_the_vendor_sidecar(deployment, vendor):
    image, command = vendor
    deployment.key_file.chmod(0)
    name = run_sidecar(image, command, deployment.key_file)
    try:
        output = logs_until(name, "failed to read API key file")
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True)
        deployment.key_file.chmod(0o644)
    assert "failed to read API key file" in output, output
    assert KEY_PATH in output
