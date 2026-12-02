"""JSON log records (contracts/logs.md)."""

import json
import logging
import re
import subprocess
import sys
from pathlib import Path

import pytest

from llm_pii_proxy import logs
from llm_pii_proxy.config import Settings
from llm_pii_proxy.media import PdfRendererMissing
from llm_pii_proxy.operator_lists import OperatorListsError
from llm_pii_proxy.tracing.file_tap import TraceDirError

SECRET = "secret-in-message"
TIME = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z")


@pytest.fixture
def records(capsys):
    """`records()` configures logging and returns a reader of the records written to stderr so far.
    The test calls it itself: pytest swaps stderr between setup and call."""

    def read() -> list[dict]:
        err = capsys.readouterr().err
        return [json.loads(line) for line in err.splitlines()]

    def start():
        logs.configure()
        return read

    return start


def test_record_is_one_json_object_per_line(records):
    records = records()
    logging.getLogger("llm_pii_proxy.test").info("hello %s", "world")
    [record] = records()
    assert record.keys() == {"time", "level", "logger", "msg"}
    assert TIME.fullmatch(record["time"])
    assert record["level"] == "INFO"
    assert record["logger"] == "llm_pii_proxy.test"
    assert record["msg"] == "hello world"


def test_httpx_request_lines_stay_out(records):
    records = records()
    logging.getLogger("httpx").info('HTTP Request: POST http://upstream/v1/messages?q=x "200 OK"')
    logging.getLogger("httpx").warning("kept")
    assert [r["msg"] for r in records()] == ["kept"]


def test_exception_gives_type_and_stack_never_its_message(records):
    records = records()

    def fail():
        raise ValueError(SECRET)

    try:
        fail()
    except ValueError:
        logging.getLogger("llm_pii_proxy").exception("step failed")
    [record] = records()
    assert record["msg"] == "step failed"
    assert record["exc_type"] == "ValueError"
    assert any("test_logs.py" in frame and "in fail" in frame for frame in record["stack"])
    assert SECRET not in json.dumps(record)


def test_extra_keys_kept(records):
    records = records()
    logging.getLogger("llm_pii_proxy").info("done", extra={"status": 200, "categories": ["EMAIL"]})
    [record] = records()
    assert record["status"] == 200
    assert record["categories"] == ["EMAIL"]


def test_refuse_writes_one_record_and_exits_2(records):
    records = records()
    with pytest.raises(SystemExit) as e:
        logs.refuse("no component is on")
    assert e.value.code == 2
    [record] = records()
    assert record["level"] == "ERROR"
    assert record["msg"] == "no component is on"


@pytest.mark.parametrize(
    "error",
    [
        OperatorListsError("/config/lists.toml: unknown keys ['x']"),
        TraceDirError("trace directory /traces has mode 0755, must be 0700"),
        PdfRendererMissing("media conversion needs pdftoppm"),
    ],
)
def test_startup_error_becomes_refusal_with_its_text(records, error):
    records = records()
    with pytest.raises(SystemExit) as e, logs.refuse_on_startup_error():
        raise error
    assert e.value.code == 2
    [record] = records()
    assert record["msg"] == str(error)
    assert "exc_type" not in record


def test_settings_error_names_variable_rule_and_value(records):
    records = records()
    with pytest.raises(SystemExit), logs.refuse_on_startup_error():
        Settings(port=70000)
    [record] = records()
    assert "PII_PROXY_PORT" in record["msg"]
    assert "less than or equal to 65535" in record["msg"]
    assert "70000" in record["msg"]


def test_settings_error_never_shows_the_shim_token(records, monkeypatch):
    records = records()
    # A model-level error's input is every setting read, the token included.
    monkeypatch.setenv("PII_PROXY_SHIM_TOKEN", SECRET)
    monkeypatch.setenv("PII_PROXY_TRACE_LEGS", "client_in")
    with pytest.raises(SystemExit), logs.refuse_on_startup_error():
        Settings()
    [record] = records()
    assert "PII_PROXY_TRACE_RAW" in record["msg"]
    assert SECRET not in record["msg"]


def test_os_error_becomes_refusal_with_its_text_and_path(records):
    records = records()
    with pytest.raises(SystemExit), logs.refuse_on_startup_error():
        Path("/nonexistent-dir/lists.toml").read_text()
    [record] = records()
    assert record["msg"] == "No such file or directory: '/nonexistent-dir/lists.toml'"


def test_other_exception_passes_through(records):
    records = records()
    with pytest.raises(KeyError), logs.refuse_on_startup_error():
        raise KeyError(SECRET)
    assert records() == []


def test_uncaught_exception_logged_without_its_message():
    script = f"from llm_pii_proxy import logs\nlogs.configure()\nraise RuntimeError({SECRET!r})\n"
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 1
    [record] = [json.loads(line) for line in result.stderr.splitlines()]
    assert record["level"] == "ERROR"
    assert record["exc_type"] == "RuntimeError"
    assert record["stack"]
    assert SECRET not in result.stderr
