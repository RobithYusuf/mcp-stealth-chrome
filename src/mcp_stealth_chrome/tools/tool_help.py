"""tool_help: the long reference of a tool, kept out of the list a client loads with every request."""
from __future__ import annotations

import difflib
import inspect
from pathlib import Path

from .._app import mcp
from ..helpers import err, ok

HELP_DIR = Path(__file__).resolve().parent.parent / "assets" / "tool_help"


@mcp.tool()
async def tool_help(name: str) -> str:
    """Full reference of one tool: every parameter, limits, reply format and known behaviour. Read it when a
    description ending in `More: tool_help(...)` is not enough or a result surprises you. Needs no browser.

    name: the tool's name, as listed (without a server prefix).
    """
    tools = mcp._tool_manager._tools
    tool = tools.get(name)
    if tool is None:  # checked first, so a name can never read a file outside HELP_DIR
        close = difflib.get_close_matches(name, sorted(tools), n=3, cutoff=0.6)
        hint = f" Did you mean: {', '.join(close)}?" if close else ""
        return err(f"tool_help: no tool named {name!r}.{hint}")
    page = HELP_DIR / f"{name}.md"
    if page.is_file():
        return ok(page.read_text(encoding="utf-8"))
    return ok(f"{inspect.cleandoc(tool.description)}\n\nThat is all there is for {name}.")
