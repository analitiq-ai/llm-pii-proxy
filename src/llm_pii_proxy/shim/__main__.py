"""The shim from a checkout: `uv run python -m llm_pii_proxy.shim` (contracts/shim.md § Run from a
checkout). Starting it is switching it on: `PII_PROXY_SHIM_ENABLED` is not read here."""

import uvicorn

from llm_pii_proxy import logs
from llm_pii_proxy.config import Settings
from llm_pii_proxy.shim import create_shim_app, require_token


def main() -> None:
    logs.configure()
    with logs.refuse_on_startup_error():
        settings = Settings()
    token = require_token(settings)
    app = create_shim_app(settings.confidential_url, token)
    # No access log: a request line can carry a query string.
    uvicorn.run(app, host=settings.host, port=settings.shim_port, log_config=None, access_log=False)


if __name__ == "__main__":
    main()
