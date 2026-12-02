"""A release's compose.yaml: the checkout's, with main's image pinned by digest instead of built
(contracts/release.md).

Usage: release_compose.py <compose.yaml> <sha256:digest> <out>
"""

import re
import sys

IMAGE = "ghcr.io/analitiq-ai/llm-pii-proxy"
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print(__doc__, file=sys.stderr)
        return 2
    source, digest, out = argv
    if not DIGEST.fullmatch(digest):
        print(f"not sha256: plus 64 lowercase hex characters: {digest!r}", file=sys.stderr)
        return 1
    # open(), not Path.read_text(newline=): the release job runs the runner's Python 3.12.
    with open(source, newline="") as f:
        lines = f.readlines()
    builds = [i for i, line in enumerate(lines) if line.strip() == "build: ."]
    if len(builds) != 1:
        print(f"{source}: {len(builds)} lines are `build: .`, expected 1", file=sys.stderr)
        return 1
    [i] = builds
    line = lines[i]
    body = line.rstrip("\r\n")
    indent = body[: len(body) - len(body.lstrip())]
    lines[i] = f"{indent}image: {IMAGE}@{digest}{line[len(body) :]}"
    with open(out, "w", newline="") as f:
        f.writelines(lines)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
