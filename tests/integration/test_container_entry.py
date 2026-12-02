"""The container entry point outside Docker (research R1, contracts/container.md § Startup and
exit): the marker, the bind address and the readiness port are patched, the served ports are free
ones."""

import json
import os
import secrets
import signal
import socket
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest

from tests.conftest import SECRET_DETECTOR_BINARY

# Loopback, not 0.0.0.0: a test must not open a port to the network. The container tests check the
# real bind.
SCRIPT = """
import sys
from pathlib import Path
from llm_pii_proxy import container
container.IMAGE_MARKER = Path(sys.argv[1])
container.BIND_HOST = "127.0.0.1"
container.READINESS_PORT = int(sys.argv[2])
container.main()
"""


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def listening(port: int) -> bool:
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", port)) == 0


@dataclass
class Running:
    process: subprocess.Popen
    readiness: int
    port: int
    viewer_port: int

    def ready(self, timeout_s: float = 60) -> dict:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            assert self.process.poll() is None, self.records()
            try:
                r = httpx.get(f"http://127.0.0.1:{self.readiness}/ready", timeout=2)
            except httpx.TransportError:
                pass
            else:
                if r.status_code == 200:
                    return r.json()
            time.sleep(0.2)
        pytest.fail(f"not ready within {timeout_s}s")

    def records(self) -> list[dict]:
        _, err = self.process.communicate(timeout=60)
        return [json.loads(line) for line in err.splitlines()]


@pytest.fixture
def start(tmp_path):
    marker = tmp_path / "image"
    marker.write_text("")
    lists = tmp_path / "lists.toml"
    lists.write_text("")
    running: list[Running] = []

    def start_container(**settings: str) -> Running:
        env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith("PII_PROXY_") and k != "COMPOSE_PROFILES"
        }
        readiness, port, viewer_port = free_port(), free_port(), free_port()
        env |= {
            # Personal-data detection off: no spaCy model to load, so a start takes seconds.
            "PII_PROXY_PII_DETECTION_ENABLED": "false",
            "PII_PROXY_SECRET_DETECTOR_PATH": str(SECRET_DETECTOR_BINARY),
            "PII_PROXY_LISTS_PATH": str(lists),
            "PII_PROXY_TRACE_DIR": str(tmp_path / "traces"),
            "PII_PROXY_UPSTREAM_URL": "http://127.0.0.1:9",
            "PII_PROXY_PORT": str(port),
            "PII_PROXY_VIEWER_PORT": str(viewer_port),
            **settings,
        }
        process = subprocess.Popen(
            [sys.executable, "-c", SCRIPT, str(marker), str(readiness)],
            env=env,
            stderr=subprocess.PIPE,
            text=True,
        )
        running.append(Running(process, readiness, port, viewer_port))
        return running[-1]

    yield start_container
    for r in running:
        if r.process.poll() is None:
            r.process.kill()
            r.process.communicate()


def children(pid: int) -> list[int]:
    out = subprocess.run(["pgrep", "-P", str(pid)], capture_output=True, text=True).stdout
    return [int(line) for line in out.split()]


def gone(pid: int, timeout_s: float = 5) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.1)
    return False


def components_on(records: list[dict]) -> list[str]:
    return [r["msg"] for r in records if r["msg"].startswith("components on: ")]


def test_proxy_only_then_sigterm_exits_0(start):
    c = start()
    report = c.ready()
    assert report["components"]["proxy"] == {"on": True, "ok": True}
    assert report["components"]["viewer"] == {"on": False}
    assert listening(c.port)
    assert not listening(c.viewer_port)
    [detector] = children(c.process.pid)

    c.process.send_signal(signal.SIGTERM)
    assert c.process.wait(timeout=30) == 0
    assert components_on(c.records()) == ["components on: proxy, secret_detection"]
    assert gone(detector)
    assert not listening(c.port)


def test_tracing_serves_the_viewer_too(start):
    c = start(PII_PROXY_TRACE_LEGS="upstream_out")
    report = c.ready()
    assert report["components"]["viewer"] == {"on": True, "ok": True}
    page = httpx.get(f"http://127.0.0.1:{c.viewer_port}/traces", timeout=5)
    assert page.status_code == 200

    c.process.send_signal(signal.SIGINT)
    assert c.process.wait(timeout=30) == 0
    assert components_on(c.records()) == ["components on: proxy, secret_detection, tracing, viewer"]


def test_one_server_failing_stops_the_others_and_exits_1(start):
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        c = start(
            PII_PROXY_TRACE_LEGS="upstream_out",
            PII_PROXY_VIEWER_PORT=str(taken.getsockname()[1]),
        )
        assert c.process.wait(timeout=60) == 1
    records = c.records()
    assert any(r["level"] == "ERROR" and "viewer" in r["msg"] for r in records)
    assert not listening(c.port)
    assert not listening(c.readiness)


class _Models(BaseHTTPRequestHandler):
    """Privatemode's model list, enough for the sidecar check."""

    def do_GET(self) -> None:
        models = ["gpt-oss-120b", "deepseek-ocr-2", "glm-5.3-flash"]
        body = json.dumps({"object": "list", "data": [{"id": m} for m in models]}).encode()
        self.send_response(200 if self.path.partition("?")[0] == "/v1/models" else 404)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args) -> None:
        pass


@pytest.fixture
def fake_privatemode():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Models)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


def test_shim_alone_serves_with_the_sidecar(start, fake_privatemode):
    token = secrets.token_hex(32)
    shim_port = free_port()
    c = start(
        PII_PROXY_SECRET_DETECTION_ENABLED="false",
        PII_PROXY_SHIM_ENABLED="true",
        PII_PROXY_SHIM_TOKEN=token,
        PII_PROXY_SHIM_PORT=str(shim_port),
        PII_PROXY_CONFIDENTIAL_URL=fake_privatemode,
        COMPOSE_PROFILES="privatemode",
    )
    report = c.ready()
    assert report["components"]["shim"] == {"on": True, "ok": True}
    assert report["components"]["proxy"] == {"on": False}
    assert not listening(c.port)
    shim = f"http://127.0.0.1:{shim_port}/v1/models?q=query-value-5512"
    assert httpx.get(shim, timeout=5).status_code == 401
    r = httpx.get(shim, headers={"authorization": f"Bearer {token}"}, timeout=5)
    assert r.status_code == 200

    c.process.send_signal(signal.SIGTERM)
    assert c.process.wait(timeout=30) == 0
    records = c.records()
    assert components_on(records) == ["components on: shim, sidecar"]
    assert any(r["msg"] == "shim request" and r["status"] == 200 for r in records)
    assert token not in json.dumps(records)
    assert "query-value-5512" not in json.dumps(records)
