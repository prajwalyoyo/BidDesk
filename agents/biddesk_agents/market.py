"""Read-only MCP service. Synthetic training benchmark, no supplier connection."""

from mcp.server.fastmcp import FastMCP

server = FastMCP("market")


@server.tool()
def benchmark(quantity: int) -> str:
    """Return a fictional freight-inclusive laptop market reference in INR."""
    if not 1 <= quantity <= 10_000_000:
        raise ValueError("quantity")
    unit = 41_500 if quantity >= 100 else 42_500
    return (
        f"Market reference: INR {quantity * unit:,} for {quantity} units "
        f"(INR {unit:,} per unit). Synthetic training benchmark; non-binding."
    )


if __name__ == "__main__":
    server.run(transport="stdio")
