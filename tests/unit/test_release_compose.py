"""A release's compose.yaml (scripts/release_compose.py, contracts/release.md)."""

import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from tests.conftest import REPO_ROOT

SCRIPT = REPO_ROOT / "scripts" / "release_compose.py"
COMPOSE = REPO_ROOT / "compose.yaml"
DIGEST = "sha256:" + "0123456789abcdef" * 4
IMAGE = f"ghcr.io/analitiq-ai/llm-pii-proxy@{DIGEST}"


def run(source: Path, digest: str, out: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, SCRIPT, source, digest, out], capture_output=True, text=True
    )


def test_main_runs_the_image_by_digest_and_nothing_else_changes(tmp_path):
    out = tmp_path / "compose.yaml"
    assert run(COMPOSE, DIGEST, out).returncode == 0
    before, after = COMPOSE.read_text().splitlines(), out.read_text().splitlines()
    changed = [(a, b) for a, b in zip(before, after, strict=True) if a != b]
    assert changed == [("    build: .", f"    image: {IMAGE}")]
    main = yaml.safe_load(out.read_text())["services"]["main"]
    assert main["image"] == IMAGE
    assert "build" not in main


def test_indentation_and_line_ending_kept(tmp_path):
    source, out = tmp_path / "in.yaml", tmp_path / "out.yaml"
    source.write_bytes(b"services:\r\n  main:\r\n      build: .\r\n")
    assert run(source, DIGEST, out).returncode == 0
    assert out.read_bytes() == f"services:\r\n  main:\r\n      image: {IMAGE}\r\n".encode()


@pytest.mark.parametrize(
    "digest",
    [
        "0123456789abcdef" * 4,
        "sha256:" + "0123456789ABCDEF" * 4,
        "sha256:" + "0123456789abcdef" * 3,
        "sha256:" + "0123456789abcdef" * 4 + "0",
        "sha512:" + "0123456789abcdef" * 8,
    ],
    ids=["no-prefix", "uppercase", "short", "long", "sha512"],
)
def test_digest_must_be_sha256_and_64_lowercase_hex(tmp_path, digest):
    out = tmp_path / "compose.yaml"
    result = run(COMPOSE, digest, out)
    assert result.returncode != 0
    assert not out.exists()


@pytest.mark.parametrize(
    "text", ["services:\n  main:\n    image: x\n", "a:\n  build: .\nb:\n  build: .\n"]
)
def test_exactly_one_build_line(tmp_path, text):
    source, out = tmp_path / "in.yaml", tmp_path / "out.yaml"
    source.write_text(text)
    result = run(source, DIGEST, out)
    assert result.returncode != 0
    assert "build: ." in result.stderr
    assert not out.exists()
