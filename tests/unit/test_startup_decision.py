"""The container's startup decision (data-model.md § Startup decision): the first refusal wins, logs
one record and exits 2."""

import json
import os

import pytest

from llm_pii_proxy import container
from tests.conftest import SECRET_DETECTOR_BINARY


@pytest.fixture
def env(monkeypatch, tmp_path):
    """A container-like environment: the image marker, an empty lists file, nothing from the
    developer's shell. Building the engine fails the test: every case here refuses before it."""
    for name in list(os.environ):
        if name.startswith("PII_PROXY_") or name == "COMPOSE_PROFILES":
            monkeypatch.delenv(name)
    marker = tmp_path / "image"
    marker.write_text("")
    monkeypatch.setattr(container, "IMAGE_MARKER", marker)
    monkeypatch.setattr(container, "build_engine", lambda: pytest.fail("engine built"))
    lists = tmp_path / "lists.toml"
    lists.write_text("")
    monkeypatch.setenv("PII_PROXY_LISTS_PATH", str(lists))
    monkeypatch.setenv("PII_PROXY_SECRET_DETECTOR_PATH", str(SECRET_DETECTOR_BINARY))
    monkeypatch.setenv("PII_PROXY_TRACE_DIR", str(tmp_path / "traces"))
    return monkeypatch


def refusal(capsys) -> str:
    container.logs.configure()
    with pytest.raises(SystemExit) as e:
        container.decide()
    assert e.value.code == 2
    [record] = [json.loads(line) for line in capsys.readouterr().err.splitlines()]
    assert record["level"] == "ERROR"
    return record["msg"]


def test_row1_missing_image_marker(env, capsys, tmp_path):
    env.setattr(container, "IMAGE_MARKER", tmp_path / "absent")
    env.setenv("PII_PROXY_PORT", "0")  # row 2 would refuse too: row 1 wins
    assert refusal(capsys) == "not running in the llm-pii-proxy image"


def test_row2_invalid_settings_name_field_rule_and_value(env, capsys):
    env.setenv("PII_PROXY_PORT", "70000")
    message = refusal(capsys)
    assert "PII_PROXY_PORT" in message
    assert "less than or equal to 65535" in message
    assert "70000" in message


def test_row3_no_component_on(env, capsys):
    env.setenv("PII_PROXY_PII_DETECTION_ENABLED", "false")
    env.setenv("PII_PROXY_SECRET_DETECTION_ENABLED", "false")
    env.setenv("PII_PROXY_PORT", "8765")  # row 5 would refuse too: row 3 wins
    message = refusal(capsys)
    assert "no component is on" in message
    for name in (
        "PII_PROXY_PII_DETECTION_ENABLED",
        "PII_PROXY_SECRET_DETECTION_ENABLED",
        "PII_PROXY_SHIM_ENABLED",
    ):
        assert name in message


NEEDS_PRIVATEMODE = (
    "PII_PROXY_CONFIDENTIAL_ENABLED",
    "PII_PROXY_MEDIA_ENABLED",
    "PII_PROXY_SHIM_ENABLED",
)


@pytest.mark.parametrize(
    "on",
    [
        ["PII_PROXY_CONFIDENTIAL_ENABLED"],
        ["PII_PROXY_MEDIA_ENABLED"],
        ["PII_PROXY_SHIM_ENABLED"],
        list(NEEDS_PRIVATEMODE),
    ],
)
@pytest.mark.parametrize("profiles", [None, "", "debug", "privatemodes"])
def test_row4_needs_privatemode_without_the_sidecar(env, capsys, on, profiles):
    for name in on:
        env.setenv(name, "true")
    if profiles is not None:
        env.setenv("COMPOSE_PROFILES", profiles)
    env.setenv("PII_PROXY_SHIM_PORT", "8787")  # row 5 would refuse too: row 4 wins
    message = refusal(capsys)
    assert "COMPOSE_PROFILES=privatemode" in message
    for name in NEEDS_PRIVATEMODE:
        assert (name in message) == (name in on), name


def test_row4_passes_with_privatemode_among_the_profiles(env, capsys, tmp_path):
    env.setenv("PII_PROXY_CONFIDENTIAL_ENABLED", "true")
    env.setenv("COMPOSE_PROFILES", "debug,privatemode")
    lists = tmp_path / "lists.toml"
    lists.chmod(0)
    try:
        message = refusal(capsys)
    finally:
        lists.chmod(0o644)
    assert "PII_DEPLOY_LISTS_FILE" in message  # row 7


@pytest.mark.parametrize("token", [None, "", "short-shim-token-1234567890abc"])
def test_row6_shim_without_a_long_enough_token(env, capsys, tmp_path, token):
    env.setenv("PII_PROXY_SHIM_ENABLED", "true")
    env.setenv("COMPOSE_PROFILES", "privatemode")
    if token is not None:
        env.setenv("PII_PROXY_SHIM_TOKEN", token)
    lists = tmp_path / "lists.toml"
    lists.chmod(0)  # row 7 would refuse too: row 6 wins
    try:
        message = refusal(capsys)
    finally:
        lists.chmod(0o644)
    assert "PII_PROXY_SHIM_TOKEN" in message
    if token:
        assert token not in message


@pytest.mark.parametrize(
    "settings,named",
    [
        (
            {"PII_PROXY_TRACE_LEGS": "upstream_out", "PII_PROXY_VIEWER_PORT": "8787"},
            ["PII_PROXY_PORT", "PII_PROXY_VIEWER_PORT"],
        ),
        ({"PII_PROXY_PORT": "8790"}, ["PII_PROXY_PORT", "8790"]),
        (
            {
                "PII_PROXY_SHIM_ENABLED": "true",
                "PII_PROXY_SHIM_PORT": "8787",
                "COMPOSE_PROFILES": "privatemode",
            },
            ["PII_PROXY_PORT", "PII_PROXY_SHIM_PORT"],
        ),
    ],
)
def test_row5_served_ports_clash(env, capsys, settings, named):
    for name, value in settings.items():
        env.setenv(name, value)
    message = refusal(capsys)
    assert all(name in message for name in named)


def test_row5_ignores_ports_of_servers_that_are_off(env, capsys, tmp_path):
    # The viewer is off without tracing: its port may equal the proxy's. Row 7 refuses instead.
    env.setenv("PII_PROXY_VIEWER_PORT", "8787")
    lists = tmp_path / "lists.toml"
    lists.chmod(0)
    try:
        message = refusal(capsys)
    finally:
        lists.chmod(0o644)
    assert "PII_DEPLOY_LISTS_FILE" in message


def test_row7_unreadable_lists_file(env, capsys, tmp_path):
    lists = tmp_path / "lists.toml"
    lists.chmod(0)
    try:
        message = refusal(capsys)
    finally:
        lists.chmod(0o644)
    assert f"Permission denied: '{lists}'" in message
    assert "PII_DEPLOY_LISTS_FILE" in message
    assert "mode 0644 inside an owner-only (0700) folder" in message


def test_row8_invalid_lists_content_keeps_todays_message(env, capsys, tmp_path):
    (tmp_path / "lists.toml").write_text("[always_scrub]\nLITERAL = ['x']\n")
    env.setenv("PII_PROXY_PII_DETECTION_ENABLED", "false")
    assert refusal(capsys) == (
        f"{tmp_path / 'lists.toml'}: always_scrub.LITERAL is not an allowed category"
    )


def test_row8_trace_directory_keeps_todays_message(env, capsys, tmp_path):
    traces = tmp_path / "traces"
    traces.mkdir(mode=0o755)
    traces.chmod(0o755)
    env.setenv("PII_PROXY_PII_DETECTION_ENABLED", "false")
    env.setenv("PII_PROXY_TRACE_LEGS", "upstream_out")
    assert refusal(capsys) == f"trace directory {traces} has mode 0755, must be 0700"


def test_row8_missing_pdf_renderer_keeps_todays_message(env, capsys, tmp_path):
    env.setenv("PII_PROXY_PII_DETECTION_ENABLED", "false")
    env.setenv("PII_PROXY_MEDIA_ENABLED", "true")
    env.setenv("COMPOSE_PROFILES", "privatemode")
    env.setenv("PATH", str(tmp_path))
    assert "pdftoppm" in refusal(capsys)
