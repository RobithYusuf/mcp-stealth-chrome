# WebMCP (tools/webmcp.py)

Part of the agent guide: [AGENTS.md](../../AGENTS.md) says when to read this. Its rules bind like the rest of the guide.

- Everything a page registers is untrusted text. Page tools are never registered as MCP tools: their names and
  descriptions would enter the client's tool list. `webmcp_call` is in `SCRIPT_TOOLS` (page masks).
- The CDP `WebMCP` domain, on a browser connection of our own that each call opens and closes. nodriver has no
  wrapper, and an event it cannot parse kills its listener. `page.getTools()` is not used: it runs in the page's
  world and hides the tool's own error.
- Measured on Chrome 159 headless: `--enable-features=WebMCP` alone gives `document.modelContext` and declarative
  forms (`--enable-blink-features=WebMCP` gives no declarative forms, `WebMCPTesting` alone nothing). Without it,
  `WebMCP.enable` still succeeds and reports no tools, so "none registered" and "not exposed" are told apart by
  `'modelContext' in document` in an isolated world. No launch switch: the flag is visible to a page, so it is
  the caller's `extra_args`. Origin-trial pages were not measured (no token).
- `toolsAdded` for the existing tools arrives before the reply to `WebMCP.enable`. An out-of-process iframe's
  tools come only from its own target.
- Chrome does not check arguments against the schema (`{"a": "x"}` for a number ran), so the server does.
- A call that navigates can come back `Completed` with output `[]`, or never respond: both read as unknown.
- A declarative form without `toolautosubmit` sends no response until submitted: the call returns
  `form_filled_not_submitted`. The fields stay filled after the connection closes, and submitting works.
