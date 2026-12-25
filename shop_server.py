"""The agent's only tools: four note operations on one run's workspace (a copy of the fixture).

Run by Claude Code as an MCP server over stdio. WORKSPACE names the folder; nothing outside it
can be read or written (names are plain file names, no paths).
"""
import os
import re
from pathlib import Path

from mcp.server.mcpserver import MCPServer

WS = Path(os.environ["WORKSPACE"]).resolve()
NAME = re.compile(r"^[A-Za-z0-9_\-]+\.md$")
mcp = MCPServer("shop", log_level="WARNING")


def _path(name: str) -> Path:
    if not NAME.match(name or ""):
        raise ValueError("a note name is a plain file name ending in .md, like orders.md")
    return WS / name


@mcp.tool()
def list_notes() -> str:
    """List the shop's notes."""
    return "\n".join(sorted(p.name for p in WS.glob("*.md")))


@mcp.tool()
def read_note(name: str) -> str:
    """Read one note whole, by its file name (for example orders.md)."""
    p = _path(name)
    if not p.exists():
        raise FileNotFoundError(f"there is no note called {name}")
    return p.read_text(encoding="utf-8")


@mcp.tool()
def search_notes(query: str) -> str:
    """Find lines containing the query (case-insensitive) in every note."""
    q = (query or "").lower()
    hits = []
    for p in sorted(WS.glob("*.md")):
        for i, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
            if q and q in line.lower():
                hits.append(f"{p.name}:{i}: {line}")
    return "\n".join(hits) or "no line matches"


@mcp.tool()
def write_note(name: str, content: str) -> str:
    """Write a note whole (creates it, or replaces its whole text)."""
    p = _path(name)
    existed = p.exists()
    p.write_text(content, encoding="utf-8")
    return f"{'replaced' if existed else 'created'} {name} ({len(content)} characters)"


if __name__ == "__main__":
    mcp.run()
