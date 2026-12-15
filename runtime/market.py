"""Read-only MCP service. Synthetic training benchmark, no supplier connection."""

from mcp.server.fastmcp import FastMCP

server = FastMCP("market")


@server.tool()
def benchmark(quantity: int) -> str:
    """Return a fictional freight-inclusive market reference in INR."""
    if not 1 <= quantity <= 10000000:
        raise ValueError("quantity")
    return f"Reference total INR {quantity * (900 if quantity >= 100 else 940)} for {quantity} units"


if __name__ == "__main__":
    server.run(transport="stdio")
