from pathlib import Path

import pytest
from pydantic import ValidationError

from llm_pii_proxy.config import PINNED_GITLEAKS_VERSION, Settings
from llm_pii_proxy.tracing.record import Leg


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    import os

    for name in list(os.environ):
        if name.startswith("PII_PROXY_"):
            monkeypatch.delenv(name)


def test_defaults_match_quickstart_table():
    s = Settings()
    assert s.host == "127.0.0.1"
    assert s.port == 8787
    assert s.upstream_url == "https://api.anthropic.com"
    assert s.min_score == 0.4
    assert s.session_idle_ttl_s == 43200
    assert s.secret_detector_path == Path.cwd() / ".tools/gitleaks-sidecar"
    assert s.lists_path == Path("~/.config/llm-pii-proxy/lists.toml").expanduser()
    assert s.confidential_enabled is False
    assert s.confidential_url == "http://127.0.0.1:8081"
    assert s.confidential_model == "gpt-oss-120b"
    assert s.confidential_timeout_s == 30
    assert s.confidential_chunk_chars == 6000
    assert s.confidential_concurrency == 4
    assert s.media_enabled is False
    assert s.media_ocr_model == "deepseek-ocr-2"
    assert s.media_vision_model == "glm-5.3-flash"
    assert s.media_concurrency == 4
    assert s.media_cache_entries == 256
    assert s.pii_detection_enabled is True
    assert s.secret_detection_enabled is True
    assert s.shim_enabled is False
    assert s.shim_port == 8080
    assert s.shim_token is None
    assert s.trace_max_mb == 1024


def test_reads_prefixed_environment(monkeypatch):
    monkeypatch.setenv("PII_PROXY_PORT", "9000")
    monkeypatch.setenv("PII_PROXY_CONFIDENTIAL_ENABLED", "true")
    s = Settings()
    assert s.port == 9000
    assert s.confidential_enabled is True


def test_media_enabled_read_from_environment(monkeypatch):
    monkeypatch.setenv("PII_PROXY_MEDIA_ENABLED", "true")
    assert Settings().media_enabled is True


@pytest.mark.parametrize("host", ["127.0.0.1", "::1", "127.0.0.2"])
def test_loopback_hosts_accepted(host):
    assert Settings(host=host).host == host


@pytest.mark.parametrize("host", ["0.0.0.0", "192.168.1.10", "::", "localhost", "example.com"])
def test_non_loopback_hosts_rejected(host):
    with pytest.raises(ValidationError, match="loopback"):
        Settings(host=host)


@pytest.mark.parametrize(
    "field,value",
    [
        ("session_idle_ttl_s", -1),
        ("session_idle_ttl_s", 0),
        ("port", 0),
        ("port", 70000),
        ("min_score", 1.1),
        ("min_score", -0.1),
        ("confidential_timeout_s", 0),
        ("confidential_concurrency", 0),
        ("confidential_chunk_chars", 200),
        ("media_concurrency", 0),
        ("media_cache_entries", 0),
        ("upstream_url", "ftp://api.anthropic.com"),
        ("upstream_url", "https://api.anthropic.com/"),
    ],
)
def test_invalid_values_raise_at_construction(field, value):
    with pytest.raises(ValidationError):
        Settings(**{field: value})


def test_pinned_gitleaks_version():
    assert PINNED_GITLEAKS_VERSION == "v8.30.1"


def test_secret_detector_path_resolved_against_startup_cwd(monkeypatch, tmp_path):
    # The detector runs with cwd "/", so a relative path must be made absolute up front.
    monkeypatch.chdir(tmp_path)
    assert (
        Settings(secret_detector_path=Path("rel/bin")).secret_detector_path == tmp_path / "rel/bin"
    )
    assert Settings().secret_detector_path == tmp_path / ".tools/gitleaks-sidecar"


def test_tracing_off_by_default():
    s = Settings()
    assert s.trace_legs == frozenset()
    assert s.trace_dir == Path("~/.local/state/llm-pii-proxy/traces").expanduser()
    assert s.trace_ttl_h == 24


def test_trace_legs_read_comma_separated(monkeypatch):
    monkeypatch.setenv("PII_PROXY_TRACE_LEGS", " upstream_out , upstream_in ")
    assert Settings().trace_legs == {Leg.UPSTREAM_OUT, Leg.UPSTREAM_IN}


def test_empty_trace_legs_is_off(monkeypatch):
    monkeypatch.setenv("PII_PROXY_TRACE_LEGS", "")
    assert Settings().trace_legs == frozenset()


@pytest.mark.parametrize("legs", ["bogus", "upstream_out,client"])
def test_unknown_trace_leg_rejected(monkeypatch, legs):
    monkeypatch.setenv("PII_PROXY_TRACE_LEGS", legs)
    with pytest.raises(ValidationError, match="upstream_out"):
        Settings()


def test_raw_legs_accepted_with_raw_opt_in(monkeypatch):
    monkeypatch.setenv("PII_PROXY_TRACE_LEGS", "client_in,upstream_out,upstream_in,client_out")
    monkeypatch.setenv("PII_PROXY_TRACE_RAW", "true")
    assert Settings().trace_legs == frozenset(Leg)


def test_raw_opt_in_off_by_default():
    assert Settings().trace_raw is False


@pytest.mark.parametrize(
    ("legs", "named"),
    [
        ("client_in", ["client_in"]),
        ("upstream_out,client_out", ["client_out"]),
        ("client_out,client_in", ["client_in", "client_out"]),
    ],
)
@pytest.mark.parametrize("raw", [None, "false"])
def test_raw_leg_without_raw_opt_in_rejected(monkeypatch, legs, named, raw):
    monkeypatch.setenv("PII_PROXY_TRACE_LEGS", legs)
    if raw is not None:
        monkeypatch.setenv("PII_PROXY_TRACE_RAW", raw)
    with pytest.raises(ValidationError) as e:
        Settings()
    message = str(e.value)
    assert "PII_PROXY_TRACE_RAW" in message
    assert all(leg in message for leg in named)


def test_trace_dir_made_absolute(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    assert Settings(trace_dir=Path("traces")).trace_dir == tmp_path / "traces"


@pytest.mark.parametrize("ttl", [0, -1])
def test_trace_ttl_must_be_positive(ttl):
    with pytest.raises(ValidationError, match="greater than 0"):
        Settings(trace_ttl_h=ttl)


def test_viewer_port_defaults_to_8765_and_reads_its_variable(monkeypatch):
    assert Settings().viewer_port == 8765
    monkeypatch.setenv("PII_PROXY_VIEWER_PORT", "9000")
    assert Settings().viewer_port == 9000
    monkeypatch.setenv("PII_PROXY_VIEWER_PORT", "0")
    with pytest.raises(ValidationError):
        Settings()


@pytest.mark.parametrize(
    "field,value",
    [("shim_port", 0), ("shim_port", 70000), ("trace_max_mb", 0), ("trace_max_mb", -1)],
)
def test_invalid_new_values_raise_at_construction(field, value):
    with pytest.raises(ValidationError):
        Settings(**{field: value})


def test_shim_token_never_shown(monkeypatch):
    monkeypatch.setenv("PII_PROXY_SHIM_TOKEN", "t" * 40)
    s = Settings()
    assert s.shim_token.get_secret_value() == "t" * 40
    assert "t" * 40 not in repr(s) and "t" * 40 not in str(s)


DETECTORS_OFF = {"pii_detection_enabled": False, "secret_detection_enabled": False}


@pytest.mark.parametrize(
    "on,named",
    [
        ({"confidential_enabled": True}, ["PII_PROXY_CONFIDENTIAL_ENABLED"]),
        ({"media_enabled": True}, ["PII_PROXY_MEDIA_ENABLED"]),
        ({"trace_legs": "upstream_out"}, ["PII_PROXY_TRACE_LEGS"]),
        (
            {"confidential_enabled": True, "media_enabled": True},
            ["PII_PROXY_CONFIDENTIAL_ENABLED", "PII_PROXY_MEDIA_ENABLED"],
        ),
    ],
)
def test_scrubbing_features_refused_with_both_detectors_off(on, named):
    with pytest.raises(ValidationError) as e:
        Settings(**DETECTORS_OFF, **on)
    message = str(e.value)
    assert all(name in message for name in named)
    assert "PII_PROXY_PII_DETECTION_ENABLED" in message
    assert "PII_PROXY_SECRET_DETECTION_ENABLED" in message


def test_both_detectors_off_alone_is_valid_settings():
    # The entry points refuse it (nothing to serve); the shim alone may still run.
    s = Settings(**DETECTORS_OFF, shim_enabled=True)
    assert s.proxy_served is False


@pytest.mark.parametrize("pii,secret", [(True, False), (False, True)])
def test_one_detector_keeps_every_feature(pii, secret):
    s = Settings(
        pii_detection_enabled=pii,
        secret_detection_enabled=secret,
        confidential_enabled=True,
        media_enabled=True,
        trace_legs="upstream_out",
    )
    assert s.proxy_served is True


def test_derived_properties():
    s = Settings()
    assert (s.tracing_on, s.proxy_served, s.viewer_served, s.needs_privatemode) == (
        False,
        True,
        False,
        False,
    )
    s = Settings(trace_legs="upstream_out")
    assert s.tracing_on and s.viewer_served
    assert Settings(**DETECTORS_OFF).viewer_served is False
    for switch in ("confidential_enabled", "media_enabled", "shim_enabled"):
        assert Settings(**{switch: True}).needs_privatemode is True
