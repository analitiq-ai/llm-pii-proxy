"""Container tests (research R13). Each test drives its own Compose project on free host ports, with
the image named by PII_PROXY_IMAGE and a `.env` of its own, and tears down that project only: a
deployment already running, and its trace volume, stay untouched."""

import json
import os
import secrets
import socket
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from tests.conftest import REPO_ROOT

HERE = Path(__file__).resolve().parent
COMPOSE_FILES = [REPO_ROOT / "compose.yaml", HERE / "compose.test.yaml"]
IMAGE = os.environ.get("PII_PROXY_IMAGE")
WAIT_TIMEOUT_S = 90
SESSION = {"x-claude-code-session-id": "container-test-00000000-0000-0000-0000-000000000001"}
# quickstart V1's request: made-up values.
EMAIL, PHONE, KEY = "jane.doe@example.com", "+1 202 555 0143", "AKIAZ3MHN4QWRT6YB5UX"
V1_TEXT = f"Mail {EMAIL} or call {PHONE}, key {KEY}"
V1_VALUES = (EMAIL, "555 0143", KEY)
# Never a real Privatemode key.
DUMMY_KEY = f"test-key-{secrets.token_hex(16)}"


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(config, items):
    skip = pytest.mark.skip(reason="set PII_PROXY_IMAGE to the image under test")
    for item in items:
        if HERE in item.path.parents:
            item.add_marker(pytest.mark.container)
            if not IMAGE:
                item.add_marker(skip)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def json_lines(text: str) -> list[dict]:
    """The JSON records in `text`; Compose's own progress lines are skipped."""
    return [json.loads(line) for line in text.splitlines() if line.startswith("{")]


def refusal(result: subprocess.CompletedProcess) -> str:
    """The message of a startup refusal: exit 2 and exactly one ERROR record."""
    output = f"{result.stdout}\n{result.stderr}"
    assert result.returncode == 2, output
    [record] = [r for r in json_lines(output) if r["level"] == "ERROR"]
    return record["msg"]


def stream_holds(command: list[str], needle: bytes) -> bool:
    """Whether `command`'s output holds `needle`, read in chunks: an image is too big to keep."""
    with subprocess.Popen(command, stdout=subprocess.PIPE) as process:
        tail = b""
        found = False
        while chunk := process.stdout.read(1 << 20):
            if needle in tail + chunk:
                found = True
            tail = chunk[-len(needle) :]
        assert process.wait() == 0, command
    return found


def v1_body(text: str = V1_TEXT) -> dict:
    return {
        "model": "claude-haiku-5-5",
        "max_tokens": 10,
        "messages": [{"role": "user", "content": text}],
    }


def scrubbed(header: str) -> dict[str, int]:
    """`x-pii-proxy-scrubbed: EMAIL=1,PHONE=1` as a dict; `none` is empty."""
    if header == "none":
        return {}
    return {k: int(v) for k, v in (pair.split("=") for pair in header.split(","))}


@dataclass
class Deployment:
    folder: Path
    lists_file: Path
    key_file: Path
    project: str = field(default_factory=lambda: f"llm-pii-proxy-test-{secrets.token_hex(4)}")
    ports: dict[str, int] = field(
        default_factory=lambda: {
            "PII_PROXY_PORT": free_port(),
            "PII_PROXY_SHIM_PORT": free_port(),
            "PII_PROXY_VIEWER_PORT": free_port(),
        }
    )

    @property
    def env_file(self) -> Path:
        return self.folder / ".env"

    @property
    def proxy(self) -> str:
        return f"http://127.0.0.1:{self.ports['PII_PROXY_PORT']}"

    @property
    def viewer(self) -> str:
        return f"http://127.0.0.1:{self.ports['PII_PROXY_VIEWER_PORT']}"

    @property
    def shim(self) -> str:
        return f"http://127.0.0.1:{self.ports['PII_PROXY_SHIM_PORT']}"

    def write_env(self, **settings: str) -> None:
        values = {
            **{name: str(port) for name, port in self.ports.items()},
            "PII_DEPLOY_LISTS_FILE": str(self.lists_file),
            "PII_DEPLOY_PRIVATEMODE_KEY_FILE": str(self.key_file),
            **settings,
        }
        self.env_file.write_text("".join(f"{k}={v}\n" for k, v in values.items()))
        self.env_file.chmod(0o600)

    def compose(
        self,
        *args: str,
        check: bool = True,
        timeout: float = 300,
        files: list[Path] = COMPOSE_FILES,
    ):
        # Nothing from the developer's shell: Compose would prefer it to the test's `.env`.
        env = {k: v for k, v in os.environ.items() if not k.startswith(("PII_", "COMPOSE_"))}
        env |= {"PII_PROXY_IMAGE": IMAGE or "", "PII_TEST_ENV_FILE": str(self.env_file)}
        options = [arg for f in files for arg in ("-f", str(f))]
        command = [
            "docker",
            "compose",
            "-p",
            self.project,
            *options,
            "--env-file",
            str(self.env_file),
        ]
        return subprocess.run(
            [*command, *args], env=env, capture_output=True, text=True, timeout=timeout, check=check
        )

    def start(self, **settings: str) -> subprocess.CompletedProcess:
        """`up --wait`; fails (returncode non-zero) when main refuses or never turns healthy."""
        self.write_env(**settings)
        result = self.compose(
            "up", "-d", "--no-build", "--wait", "--wait-timeout", str(WAIT_TIMEOUT_S), check=False
        )
        self.assert_loopback_only()
        return result

    def up(self, **settings: str) -> float:
        """Starts and waits until healthy; returns the seconds it took."""
        began = time.monotonic()
        result = self.start(**settings)
        assert result.returncode == 0, result.stderr + self.compose("logs", check=False).stdout
        return time.monotonic() - began

    def run_main(self, **settings: str) -> subprocess.CompletedProcess:
        """One `main` container, no restart, no other service; for exit codes and refusals."""
        self.write_env(**settings)
        return self.compose("run", "--rm", "--no-deps", "-T", "main", check=False, timeout=120)

    def assert_loopback_only(self) -> None:
        config = json.loads(self.compose("config", "--format", "json").stdout)
        for name, service in config["services"].items():
            for port in service.get("ports", []):
                assert port["host_ip"] == "127.0.0.1", (name, port)

    def report(self) -> dict:
        health = ("python", "-m", "llm_pii_proxy.health", "--report")
        return json.loads(self.compose("exec", "-T", "main", *health, check=False).stdout)

    def logs(self, service: str = "main") -> str:
        return self.compose("logs", "--no-log-prefix", service).stdout

    def recorded(self, service: str = "stub-anthropic", port: int = 9000) -> list:
        """The bodies a stub received, read from inside its container."""
        script = (
            "import sys, urllib.request; "
            f"sys.stdout.write(urllib.request.urlopen('http://127.0.0.1:{port}/recorded')"
            ".read().decode())"
        )
        return json.loads(self.compose("exec", "-T", service, "python", "-c", script).stdout)

    def inspect(self, service: str = "main") -> dict:
        container = self.compose("ps", "-a", "-q", service).stdout.strip()
        out = subprocess.run(
            ["docker", "inspect", container], capture_output=True, text=True, check=True
        ).stdout
        return json.loads(out)[0]

    def down(self) -> None:
        self.compose("down", "-v", "--remove-orphans", check=False)


@pytest.fixture
def deployment(tmp_path_factory):
    # The lists and key files as docs/guide.md asks: mode 0644 inside an owner-only folder.
    folder = tmp_path_factory.mktemp("deployment")
    folder.chmod(0o700)
    lists = folder / "lists.toml"
    lists.write_text("")
    lists.chmod(0o644)
    key = folder / "privatemode-api-key"
    key.write_text(DUMMY_KEY)
    key.chmod(0o644)
    d = Deployment(folder, lists, key)
    yield d
    d.down()
