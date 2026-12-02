"""Refusals (quickstart V4's US1 rows, FR-012)."""

import socket
import sys

import httpx
import pytest

from tests.container.conftest import SESSION, refusal, v1_body

# Docker Desktop's file sharing ignores host file modes, so only Linux sees them (research R9).
linux_only = pytest.mark.skipif(sys.platform != "linux", reason="host file modes reach Linux only")


def test_port_in_use_fails_naming_it(deployment):
    port = deployment.ports["PII_PROXY_PORT"]
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", port))
        taken.listen()
        result = deployment.start()
    assert result.returncode != 0
    assert str(port) in result.stderr


@linux_only
def test_lists_file_unreadable_refuses(deployment):
    deployment.lists_file.chmod(0o600)
    msg = refusal(deployment.run_main())
    assert "Permission denied: '/config/lists.toml'" in msg
    assert "PII_DEPLOY_LISTS_FILE" in msg
    assert "mode 0644 inside an owner-only (0700) folder" in msg


@linux_only
def test_lists_file_0644_in_owner_only_folder_is_read(deployment):
    deployment.lists_file.write_text('[always_scrub]\nPERSON = ["qvellmoran"]\n')
    deployment.up()
    body = v1_body("Ask qvellmoran about the schedule.")
    r = httpx.post(f"{deployment.proxy}/v1/messages", json=body, headers=SESSION, timeout=60)
    assert r.status_code == 200
    [forwarded] = deployment.recorded()
    assert forwarded["messages"][0]["content"] == "Ask PII_PERSON_0001 about the schedule."
