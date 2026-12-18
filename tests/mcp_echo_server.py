"""A tiny stdio MCP server for the tests: `python tests/mcp_echo_server.py`."""

import os

from mcp.server.mcpserver import MCPServer

server = MCPServer("echo")


@server.tool()
def add(a: int, b: int) -> int:
    """Add two numbers."""
    return a + b


@server.tool()
def shout(text: str) -> str:
    """Upper-case the text."""
    return text.upper()


@server.tool()
def fail() -> str:
    """Always fails."""
    raise RuntimeError("this tool always fails")


@server.tool()
def token() -> str:
    """The ECHO_TOKEN environment variable."""
    return os.environ.get("ECHO_TOKEN", "unset")


if __name__ == "__main__":
    server.run()
