# notion-switchboard

One MCP server, many Notion workspaces. Claude (or any MCP client) picks the
workspace per call, so you can read your personal and work Notion in the same chat.

| Tool | What it does | Writes? |
|---|---|---|
| `list_workspaces` | Names of configured workspaces, and which allow writes | no |
| `search` | Search titles in one workspace (empty query = recent items) | no |
| `fetch_page` | Read a page as Markdown | no |
| `query_database` | Read database rows with properties, optional filter/sort | no |
| `append_to_page` | Add Markdown to the start/end of a page | additive |
| `create_page` | New page under a parent page | additive |
| `copy_page` | Copy a page from one workspace into another | additive |

### Guardrails

- **Writes are off by default.** Turn them on per workspace with `NOTION_WRITE_<NAME>=1`.
- **Additive only.** Nothing here deletes, overwrites, moves or archives.
- **Size cap** of 50,000 characters per write call.
- Every write returns the URL of what changed.

## Setup

```bash
uv sync
cp .env.example .env   # add one NOTION_TOKEN_<NAME> per workspace
uv run pytest          # offline tests
```

Tokens: Notion developer portal → Personal access tokens → New token, one per
workspace. `NOTION_TOKEN_PERSONAL` becomes the workspace `personal`.

## Claude Desktop

Settings → Developer → Edit Config, then add (use absolute paths; find uv with `which uv`):

```json
{
  "mcpServers": {
    "notion-switchboard": {
      "command": "/opt/homebrew/bin/uv",
      "args": [
        "--directory", "/Users/you/Projects/notion-switchboard",
        "run", "--env-file", "/Users/you/Projects/notion-switchboard/.env",
        "notion-switchboard"
      ]
    }
  }
}
```

Restart Claude Desktop fully. Logs: `~/Library/Logs/Claude/mcp-server-notion-switchboard.log`.

## Why

See [`docs/`](docs/).
