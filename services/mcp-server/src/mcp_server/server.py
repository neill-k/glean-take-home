from fastmcp import FastMCP

mcp = FastMCP(name="glean-mcp-server")


@mcp.tool
async def healthcheck() -> str:
    return "ok"


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
