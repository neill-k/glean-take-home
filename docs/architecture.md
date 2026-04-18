# Repository Decisions

## Scope

This repository is now a single-purpose FastMCP server package.

It does not include:

- a web app
- a pnpm workspace
- a monorepo wrapper around the Python service

## Why

The take-home is easier to review and maintain when the repository centers on one deliverable: the MCP server itself.

Flattening the package to the repository root keeps the important files close together:

- `pyproject.toml`
- `uv.lock`
- `src/mcp_server/`

## Result

The local development flow is now:

1. Configure `.env`
2. Run `uv sync`
3. Run `uv run glean-mcp-server`
