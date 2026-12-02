"""`python -m llm_pii_proxy.health [--report]`: the image's health check
(contracts/readiness.md § Health command). Exit 0 when ready; 1 when not ready or unreachable.
Standard library only: it runs every 10 s."""

import argparse
import sys
import urllib.error
import urllib.request

READINESS_PORT = 8790
TIMEOUT_S = 2


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m llm_pii_proxy.health")
    parser.add_argument("--report", action="store_true", help="print the readiness report")
    args = parser.parse_args(argv)
    # No proxy from the environment: the report is on this machine's loopback.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(f"http://127.0.0.1:{READINESS_PORT}/ready", timeout=TIMEOUT_S) as r:
            status, body = r.status, r.read()
    except urllib.error.HTTPError as e:
        status, body = e.code, e.read()
    except OSError as e:
        print(f"readiness not reachable: {type(e).__name__}", file=sys.stderr)
        return 1
    if args.report:
        print(body.decode())
    return 0 if status == 200 else 1


if __name__ == "__main__":
    sys.exit(main())
