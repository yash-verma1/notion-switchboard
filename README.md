# notion-switchboard

One MCP server, many Notion workspaces. Claude (or any MCP client) picks the
workspace per call, so you can read your personal and work Notion in the same chat.

Read-only for now: `list_workspaces`, `search`, `fetch_page`.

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
