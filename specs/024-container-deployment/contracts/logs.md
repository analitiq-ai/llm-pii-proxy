# Contract: log records

Every entry point (`llm_pii_proxy`, `.viewer`, `.shim`, `.container`, `.health` excepted: it only prints the
report) writes one JSON object per line to stderr, from a checkout and in the container alike (FR-013).

| Key | Always | Value |
|---|---|---|
| `time` | yes | UTC, ISO 8601 with milliseconds and `Z` |
| `level` | yes | `DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL` |
| `logger` | yes | the logger's name, e.g. `llm_pii_proxy`, `uvicorn.error` |
| `msg` | yes | the formatted message |
| `exc_type` | with an exception | the exception's class name |
| `stack` | with an exception | file, line and function of each frame; no locals, no exception message |
| extra keys | when the call site passes `extra=` | counts, categories, routes, statuses, durations |

Rules:
- An exception's message is never written: it can quote content. A startup refusal is logged as the `msg` of
  a record the entry point writes itself, before any request exists: text this repository wrote (its startup
  errors name paths, UIDs and settings; `operator_lists.py` names positions, never values), the settings
  validation's, or an `OSError`'s error text and path. The secret detector's start error is logged the same
  way by the proxy's startup: its own text (path, exit code, versions, the detector's stderr before it was
  ready). Any other exception at startup is logged with `exc_type` and `stack` only.
- Uvicorn runs with `log_config=None`, so its records use this format. Access logs stay off for the proxy, as
  today; the shim writes its own per-request record (contracts/shim.md). httpx logs at `WARNING` and above
  only: its `INFO` record is each outgoing request's URL, query string included.
- `print` is not used for operational messages; the viewer's start line becomes an `INFO` record.
- Never logged: a body, a header value, a query string, a detected value, the mapping, the key, the shim
  token.

Example:

```json
{"time": "2026-12-02T10:41:07.512Z", "level": "INFO", "logger": "llm_pii_proxy.container", "msg": "components on: proxy, pii_detection, secret_detection"}
```
