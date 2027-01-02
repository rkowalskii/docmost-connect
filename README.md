# Docmost Connect

**English** · [Русский](README.ru.md)

[![CI](https://github.com/rkowalskii/docmost-connect/actions/workflows/ci.yml/badge.svg)](https://github.com/rkowalskii/docmost-connect/actions/workflows/ci.yml)
[![License](https://img.shields.io/badge/license-Apache--2.0-blue)](LICENSE)

A self-hosted MCP server for **Docmost Community**. Search a workspace, compare revisions,
change individual blocks and attach files from a Streamable HTTP client.

[Setup in Russian](docs/README.md) · [Tool reference](docs/guide-mcp-tools.md) · [Releases](https://github.com/rkowalskii/docmost-connect/releases) · [Security](SECURITY.md)

[Agent workspace and index (RU)](docs/agent-workspace.md)

## Architecture

```text
MCP client ── HTTPS /mcp ──► docmost-mcp ── private HTTP ──► docmost-api ──► Docmost
                              :8766                           :8765
```

The gateway keeps Docmost credentials out of MCP clients. Each client uses a separate
bearer token. **All clients share the service account's permissions.** Run separate
instances for different trust boundaries. Expose only the TLS reverse proxy.

## Quick start

Use Docmost Community **0.98.2** or **0.99.0**, Docker Compose v2 and a dedicated account with
access to a disposable space. Create the configuration once on a new installation.

```sh
umask 077
cd deploy
cp .env.example .env
cp env/api.env.example env/api.env
cp env/mcp.env.example env/mcp.env
```

1. In `.env`, set the existing Docker networks for Docmost and your proxy. Set
   `DOCMOST_CONNECT_IMAGE=ghcr.io/rkowalskii/docmost-connect:0.17.0`.
   For a local build run `docker build -t docmost-connect:0.17.0 ..` and keep the example image.
2. Set `DOCMOST_CONTRACT_VERSION` in `env/api.env` to the exact server version
   (default `0.98.2`). Mismatches block readiness and JSON operations with HTTP 503.
   Pages containing HTML or cloud storage blocks can be read as JSON. JSON edits
   are blocked to prevent data loss. Avoid replacing such pages via Markdown.
   Set the reachable Docmost URL and account in `env/api.env`. Generate a random
   gateway token of at least 32 bytes and set the same value in both service files.
3. Generate an independent client token. Set `MCP_CLIENT_TOKEN_HASHES` in `env/mcp.env`
   to a JSON object mapping client names to lowercase SHA-256 hex digests of the
   UTF-8 token strings without a trailing newline. Keep raw tokens in a secret manager.
4. Run `docker compose config --quiet && docker compose up -d --wait`.
   Configure [Caddy](deploy/Caddyfile.example) or another HTTPS proxy for your hostname.
5. Connect to `https://mcp.example.com/mcp` with the original client bearer token.
   Run `docmost_check_compatibility` and check for `compatible=true`.

## Working with pages

| Task | Tools |
| --- | --- |
| Find and read | `docmost_search_pages`, `docmost_get_page_markdown` |
| Edit with formatting | `docmost_get_page_blocks`, `docmost_patch_page` |
| Compare revisions | `docmost_list_page_history`, `docmost_diff_page_versions` |
| Review | `docmost_list_page_comments`, `docmost_resolve_comment` |

The server provides 52 tools. JSON edits depend on Docmost's internal editor schema.
A version mismatch blocks structured operations. Compare the page hash before editing
and read the result back. Concurrent edits can still race the final write.

## Development

Use Python 3.12 or 3.13 in a virtual environment.

```sh
python -m pip install -e '.[dev]'
python -m pytest -q
ruff check .
```

See [Contributing](CONTRIBUTING.md) and [Changelog](CHANGELOG.md).
Independent project, distributed under the [Apache License 2.0](LICENSE).
