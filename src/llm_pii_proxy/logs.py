"""JSON log records on stderr, one object per line (contracts/logs.md, research R15).

An exception's message is never written: it can quote request content. A record carries the
exception's type and its frames only.
"""

import json
import logging
import sys
import traceback
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import NoReturn

from pydantic import ValidationError

from llm_pii_proxy.media import PdfRendererMissing
from llm_pii_proxy.operator_lists import OperatorListsError
from llm_pii_proxy.tracing.file_tap import TraceDirError

log = logging.getLogger("llm_pii_proxy")

_RECORD_ATTRS = frozenset(logging.LogRecord("", 0, "", 0, "", (), None).__dict__) | {"message"}
# Uvicorn passes the message again with terminal colours.
_DROPPED_EXTRAS = frozenset({"color_message"})
_ENV_PREFIX = "PII_PROXY_"


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        when = datetime.fromtimestamp(record.created, UTC)
        out = {
            "time": when.strftime("%Y-%m-%dT%H:%M:%S.") + f"{when.microsecond // 1000:03d}Z",
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        if record.exc_info and record.exc_info[0] is not None:
            exc_type, _, tb = record.exc_info
            out["exc_type"] = exc_type.__name__
            out["stack"] = [
                f"{frame.filename}:{frame.lineno} in {frame.name}"
                for frame in traceback.extract_tb(tb)
            ]
        for key, value in record.__dict__.items():
            if key not in _RECORD_ATTRS and key not in _DROPPED_EXTRAS and key not in out:
                out[key] = value
        return json.dumps(out, ensure_ascii=False, default=str)


def configure() -> None:
    """One stderr handler at INFO on the root logger. Uncaught exceptions and warnings become
    records. httpx stays at WARNING: its INFO record is each request's URL, query string
    included."""
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    for old in root.handlers[:]:
        root.removeHandler(old)
    root.addHandler(handler)
    root.setLevel(logging.INFO)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.captureWarnings(True)
    sys.excepthook = _log_uncaught


def _log_uncaught(exc_type, exc, tb) -> None:
    log.error("uncaught exception", exc_info=(exc_type, exc, tb))


def refuse(message: str) -> NoReturn:
    """Ends startup: logs `message`, text this repository wrote, and exits 2."""
    log.error(message)
    sys.exit(2)


@contextmanager
def refuse_on_startup_error() -> Iterator[None]:
    """Turns a startup error into a refusal with its text. Anything else passes through."""
    try:
        yield
    except ValidationError as e:
        refuse(_settings_errors(e))
    except (OperatorListsError, TraceDirError, PdfRendererMissing) as e:
        refuse(str(e))
    except OSError as e:
        text = e.strerror or str(e) or type(e).__name__
        refuse(text if e.filename is None else f"{text}: {e.filename!r}")


def _settings_errors(e: ValidationError) -> str:
    # A field's error shows the value set. A model-level error's input is every setting read,
    # shim token included, so it shows only the rule.
    parts = []
    for error in e.errors(include_url=False):
        if error["loc"]:
            name = _ENV_PREFIX + str(error["loc"][0]).upper()
            parts.append(f"{name}: {error['msg']} (value: {error['input']!r})")
        else:
            parts.append(error["msg"])
    return "invalid settings: " + "; ".join(parts)
