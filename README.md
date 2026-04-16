# Glean Take-Home Monorepo Bootstrap

Bare-minimum scaffold for:

- `apps/web`: TypeScript web chatbot shell (pnpm workspace)
- `services/mcp-server`: Python FastMCP server shell (uv-managed)

## Requirements

- Node.js 22+
- pnpm 10+
- Python 3.11+
- uv

## Environment Variables

Copy and fill in values:

```bash
cp .env.example .env
```

Required variables:

- `GLEAN_INDEXING_TOKEN`
- `GLEAN_SEARCH_TOKEN`
- `GLEAN_CLIENT_TOKEN`

## Local Development

### Install dependencies

```bash
pnpm install
uv sync --directory services/mcp-server
```

### Run web chatbot shell

```bash
pnpm --filter web dev
```

### Run MCP server shell

```bash
uv run --directory services/mcp-server mcp-server
```

## AI Elements note

This scaffold uses Next.js + React and includes a helper script to add AI Elements components with the official CLI:

```bash
pnpm --filter web add:ai-elements
```

This will prompt you to add an initial component (configured for `message`).
