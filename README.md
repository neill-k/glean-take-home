# Glean MCP Server

Standalone FastMCP server package for the Glean take-home exercise.

This repository intentionally contains only the Python MCP server. The earlier web app scaffold and monorepo wiring have been removed so the package is easier to run, review, and extend.

## Quickstart

1. Copy the example environment file and add your credentials.

   ```bash
   cp .env.example .env
   ```

2. Install dependencies.

   ```bash
   uv sync
   ```

3. Start the server.

   ```bash
   uv run glean-mcp-server
   ```

## Required Environment Variables

- `GLEAN_INDEXING_TOKEN`
- `GLEAN_SEARCH_TOKEN`
- `GLEAN_CLIENT_TOKEN`

## Docs

- [Getting started](./docs/getting-started.md)
- [Package reference](./docs/reference.md)
- [Repository decisions](./docs/architecture.md)
