"""MCP server: exposes every installed domain pack's tools to Claude or any MCP client.

Start it with `sca mcp` or `sca-mcp` (stdio). Tools return numbers computed by
the engines, so the assistant can explain or challenge a plan but not invent one.
"""

from __future__ import annotations

from mcp.server.mcpserver import MCPServer

from .packs import available


def build_server() -> MCPServer:
    packs = available()
    instructions = "\n\n".join(f"[{p.name}] {p.instructions}" for p in packs if p.instructions)
    server = MCPServer(name="supply-chain-agents", instructions=instructions)
    for p in packs:
        for fn in p.tools:
            server.tool()(fn)
    return server


server = build_server()


def main() -> None:
    server.run("stdio")


if __name__ == "__main__":
    main()
