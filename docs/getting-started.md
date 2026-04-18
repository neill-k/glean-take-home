# Getting Started

This guide walks through the local setup for the standalone FastMCP server package.

## Requirements

- Python 3.11+
- `uv`

## 1. Configure environment variables

Create a local `.env` file from the example:

```bash
cp .env.example .env
```

Fill in these values:

- `GLEAN_INDEXING_TOKEN`
- `GLEAN_SEARCH_TOKEN`
- `GLEAN_CLIENT_TOKEN`

## 2. Install dependencies

Sync the project environment from the repository root:

```bash
uv sync
```

## 3. Run the server

Start the FastMCP server with the packaged CLI entrypoint:

```bash
uv run glean-mcp-server
```

## 4. Smoke-test the package

You can verify that the package imports correctly and that the sample tool is wired up:

```bash
uv run python -c "import asyncio; from mcp_server.server import healthcheck; print(asyncio.run(healthcheck()))"
```

Expected output:

```text
ok
```
