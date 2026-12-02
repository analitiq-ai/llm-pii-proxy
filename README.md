# llm-pii-proxy

Use Claude Code on code and files that hold personal data or secrets, without sending them to Anthropic.

llm-pii-proxy runs on your machine, between Claude Code and Anthropic. Before a request leaves, it replaces
names, email addresses, phone numbers, API keys and other sensitive values with placeholders. When Claude
answers, it puts the real values back, so Claude's replies and the files it edits come out right.

## How it works

```mermaid
sequenceDiagram
    actor You as You, in Claude Code
    participant P as llm-pii-proxy<br/>on your machine
    participant A as Anthropic
    You->>P: "Send the report to jane@acme.com"
    Note over P: finds personal data and secrets,<br/>swaps each for a placeholder
    P->>A: "Send the report to PII_EMAIL_0001"
    A-->>P: "Sent the report to PII_EMAIL_0001"
    Note over P: puts the real values back
    P-->>You: "Sent the report to jane@acme.com"
```

A value keeps the same placeholder for the whole conversation, so Claude can still tell people and keys
apart. The list of which placeholder stands for which value stays in memory on your machine and is never
written to a log.

## Features

- **Finds personal data on your machine**: names, email addresses, phone numbers, postal addresses, payment
  cards, IBANs, national IDs, IP addresses. Nothing is sent anywhere to decide what is sensitive.
- **Finds secrets**: API keys, tokens, private keys, credentials in `.env` files.
- **Your own lists**: values to always hide (your name, your username) and words to never touch (`Django`,
  `Paris`).
- **Covers what carries your content**: your messages, the system prompt, the file contents and command
  output that tools return, and earlier tool calls.
- **Restores everything Claude Code acts on**: replies, and the files Claude writes or edits, streamed or
  not.
- **Fails closed**: a request that can't be cleaned is blocked.
- **Works with Claude Code as you use it**: subscription or API-key login, extended thinking, prompt
  caching.
- **Shows its work**: each response says how many values of each kind were replaced. Optional tracing,
  with a viewer in your browser, shows exactly what was sent and what was restored.
- **Optional: catches descriptions**: "the only left-handed cardiologist in Tralee" identifies a person
  without a name in it. A model running in [Privatemode](https://www.privatemode.ai)'s confidential
  computing finds such descriptions, and sees only text already cleaned on your machine.
- **Optional: images and PDFs**: converted to text on Privatemode, then cleaned like any other text.
  Anthropic gets only the text.
- **Optional: stay off Anthropic entirely**: run a Claude Code project on Privatemode's own models
  instead. That path is not cleaned (see [Limits](#limits)).
- **Runs in Docker**: one container, plus Privatemode's proxy beside it when an option needs it. Reachable
  only from your own machine. Releases are built for Intel/AMD and ARM, scanned for vulnerabilities, and
  signed.

## Quick start

You need Docker and the [GitHub CLI](https://cli.github.com) (`gh`).

```bash
mkdir -p ~/llm-pii-proxy && cd ~/llm-pii-proxy
gh release download --repo analitiq-ai/llm-pii-proxy --pattern compose.yaml
gh release download --repo analitiq-ai/llm-pii-proxy --pattern env.example --output .env.example
gh release verify-asset --repo analitiq-ai/llm-pii-proxy compose.yaml
[ -f .env ] || install -m 0600 .env.example .env
mkdir -p ~/.config/llm-pii-proxy && chmod 0700 ~/.config/llm-pii-proxy
touch ~/.config/llm-pii-proxy/lists.toml && chmod 0644 ~/.config/llm-pii-proxy/lists.toml
docker compose up -d --wait --wait-timeout 90
```

Then start Claude Code through it:

```bash
export ANTHROPIC_BASE_URL=http://127.0.0.1:8787
export CLAUDE_CODE_ATTRIBUTION_HEADER=0
claude
```

The [guide](docs/guide.md) has the rest: your own lists, the options, every setting, tracing, upgrades,
troubleshooting, and running from source.

## Limits

- **Claude sees whole placeholders, never part of a value.** Tasks that need the literal value (check this
  email's format, fix a regex for these phone numbers) can't succeed. Tasks on part of a value (group by
  email domain, take initials) are out of scope: a part a tool extracts reaches Anthropic unscrubbed.
- **Tool definitions, including MCP tool descriptions, are forwarded unscrubbed.**
- **Claude never sees an image or PDF itself**, only the text converted from it: layout, handwriting and
  fine detail in a chart can be lost.
- **The shim path is not scrubbed.** A project on Privatemode's models through the shim sends its content
  to Privatemode as it is; only the proxy's port scrubs.
- **Restarting the proxy loses the mapping**, and so does an upgrade or a Docker restart. A conversation in
  progress may then fail with a signature error from Anthropic; start a new conversation. The proxy log
  says so.
- **Detection is not perfect.** Local detection misses some values, and the confidential pass catches about
  three in four identifying descriptions in realistic sessions.

## More

- [Guide](docs/guide.md): what the proxy guarantees, install, options, settings, tracing, upgrades,
  troubleshooting.
- [CLAUDE.md](CLAUDE.md): working on the code.
- [specs/](specs/): design specs, validation scenarios and research notes.

## License

[MIT](LICENSE).
