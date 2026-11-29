# Build notes: setup, gotchas, and what I learned

> Blog draft, part 2: the how. Raw notes; turn into prose later.

## Setup (what I actually did)

1. `uv init --package notion-switchboard`, then `uv add "mcp[cli]" notion-client`.
   No FastAPI: MCP is JSON-RPC, and the MCP SDK already handles the protocol and
   transports.
2. One Notion personal access token per workspace (Notion developer portal →
   Personal access tokens → New token; pick the workspace in the picker).
3. Tokens go in `.env` as `NOTION_TOKEN_<NAME>=...`; `.env` is git-ignored. The
   server turns each variable into a workspace called `<name>`.
4. Test offline with `uv run pytest` (a fake Notion client, no network).
5. Poke it by hand with the MCP Inspector: `npx @modelcontextprotocol/inspector uv run --env-file .env notion-switchboard`.
6. Connect Claude Desktop (see README).

## Gotchas I hit (good blog material)

- **FastMCP is gone in MCP Python SDK v2.** `from mcp.server.fastmcp import FastMCP`
  raises an error in 2.x pointing at the migration guide; the class is now
  `mcp.server.mcpserver.MCPServer`. Most tutorials online are still v1.
  ([SDK on PyPI](https://pypi.org/project/mcp/))
- **Never print to stdout on stdio.** stdout *is* the protocol channel; one stray
  `print()` corrupts it. All logging goes to stderr.
- **Notion's page-as-Markdown endpoint needs API version `2026-03-11`.** The Python
  client defaulted to an older version, so the server pins it.
  ([Notion API reference](https://developers.notion.com/reference/retrieve-page-markdown))
- **Anticipated vs unexpected errors.** In the v2 SDK, raising `ToolError` sends
  your message to the model; any other exception shows up as only
  "Error executing tool X". So: unknown workspace, page not found, rate limit and
  network failure are all mapped to `ToolError` with a message the model can act on.
- **Stdio clients don't inherit your whole environment.** When testing with an MCP
  client that spawns the server, pass the env vars it needs explicitly.
- **An empty search query must be omitted, not sent as `""`.** My first version sent
  `query=""` to list everything and got `[]` back. Notion's docs say to *omit* `query`
  to search without a title filter. Found in the first live test, after the offline
  tests had all passed, because the fake client didn't behave like Notion.
  ([Notion API reference](https://developers.notion.com/reference/post-search))
- **Page IDs come in many shapes** (bare hex, dashed UUID, URL with slug and
  `?pvs=`). `normalize_page_id` accepts all of them, and it has tests.

## Next

- Write tools: `create_page`, `append_to_page` (with `destructive_hint` annotations)
- Streamable HTTP + Docker + OAuth for a remote version on my VPS
- Publish: PyPI package, README demo, post
