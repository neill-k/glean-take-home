# Package Reference

## Package layout

- `pyproject.toml`: project metadata, dependencies, and CLI entrypoint
- `src/mcp_server/__init__.py`: package marker
- `src/mcp_server/server.py`: FastMCP server definition and `main()` entrypoint
- `.env.example`: required environment variable template

## Runtime entrypoint

The CLI command exposed by the package is:

```bash
uv run glean-mcp-server
```

That command resolves to:

```text
mcp_server.server:main
```

## Current tools

### `healthcheck`

Returns a simple `"ok"` response. This is the minimal sample tool used to confirm the FastMCP server is up and callable.

## Dependencies

- `fastmcp`
- `glean-api-client`
- `python-dotenv`

## Python version

The package requires Python 3.11 or newer.
