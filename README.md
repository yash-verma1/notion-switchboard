# notion-switchboard

**One MCP server, many Notion workspaces.** Use your personal and work Notion in the
same Claude chat: search both, read from one, copy into the other.

Notion's API tokens and Claude's built-in Notion connector each cover a single
workspace. notion-switchboard holds one token per workspace and lets the model pick
the workspace on every call. Tokens stay on your machine; the model only sees names
like `personal` and `work`.

```
Claude Desktop ──stdio──▶ notion-switchboard ──▶ Notion API  (token: personal)
                                             └─▶ Notion API  (token: work)
```

## Tools

| Tool | What it does | Changes Notion? |
|---|---|---|
| `list_workspaces` | Configured workspaces, and which allow writes | no |
| `search` | Search titles in one workspace (no query = recently edited) | no |
| `fetch_page` | Read a page as Markdown | no |
| `query_database` | Read database rows and their properties, with optional filter/sort | no |
| `append_to_page` | Add Markdown to the start or end of a page | adds only |
| `create_page` | Create a page under a parent page | adds only |
| `copy_page` | Copy a page from one workspace into another | adds only |
| `create_database_row` | Add a row to a database, with properties and page content | adds only |
| `update_page_properties` | Set properties such as Status, Category, Owner or Priority | overwrites values |
| `move_page` | Move a page under another page or into a database | yes, needs destructive flag |
| `archive_page` | Move a page to Notion's trash (you can restore it) | yes, needs destructive flag |
| `replace_page_content` | Replace the whole body of a page | yes, needs destructive flag |

### Guardrails

- **Read-only by default.** You enable writes for each workspace with `NOTION_WRITE_<NAME>=1`.
- **Two levels of write access.** The tools that add content, and `update_page_properties`,
  need only `NOTION_WRITE_<NAME>=1`. The tools `move_page`, `archive_page` and
  `replace_page_content` also need `NOTION_ALLOW_DESTRUCTIVE_<NAME>=1`. The second flag
  does nothing unless the first flag is also set.
- **Nothing is deleted for good.** `archive_page` moves a page to Notion's trash, and you
  can restore it from there.
- **Child pages are protected.** `replace_page_content` refuses to delete child pages
  and databases unless the model sets `allow_deleting_child_pages`.
- **50,000-character cap** per write call, checked before anything is sent.
- **Every write returns a URL**, so you can check what changed.
- Tools carry MCP annotations (`readOnlyHint`, `destructiveHint`) so clients can tell
  reads from writes.

## Requirements

- [uv](https://docs.astral.sh/uv/) (it installs the right Python for you; the project needs 3.12+)
- [Claude Desktop](https://claude.ai/download), or any MCP client that can launch a local
  stdio server
- A Notion account that is a **member** of each workspace you want to use
- Node.js, only if you want the MCP Inspector for manual testing

## Setup

### 1. Get the code

```bash
git clone https://github.com/yash-verma1/notion-switchboard.git 
cd notion-switchboard
uv sync
```

### 2. Create one Notion token per workspace

A Notion personal access token belongs to exactly one workspace, so you need one per
workspace.

1. Open the [Notion developer portal](https://www.notion.so/developers) → **Personal
   access tokens** → **New token**.
2. Pick the **workspace** in the picker. This is the step that matters.
3. Capabilities: reading content is enough for read-only use. For writes, also allow
   inserting/updating content, or Notion will refuse with a 403.
4. Repeat for each workspace.

### 3. Configure `.env`

```bash
cp .env.example .env
```

```dotenv
# NOTION_TOKEN_<NAME> creates a workspace called "<name>" (lowercased)
NOTION_TOKEN_PERSONAL=ntn_...
NOTION_TOKEN_WORK=ntn_...

# Optional: allow writes (add, append, copy, set properties) for a workspace
NOTION_WRITE_WORK=1

# Optional: also allow move, archive and replace content (needs NOTION_WRITE_WORK=1)
NOTION_ALLOW_DESTRUCTIVE_WORK=1
```

`.env` is git-ignored. Never commit it.

### 4. Check it works

```bash
uv run pytest     # offline tests, no tokens or network needed
```

Optional, to poke the tools by hand against your real Notion:

```bash
npx @modelcontextprotocol/inspector uv run --env-file .env notion-switchboard
```

Click **Connect**, then try `list_workspaces` and `search` with the query left empty.

### 5. Add it to Claude Desktop

```bash
uv run python scripts/install_claude_desktop.py
```

The script finds `uv`, writes absolute paths into Claude Desktop's config, backs up the
existing file to `claude_desktop_config.json.bak`, and leaves your other servers alone.
Use `--dry-run` to preview or `--remove` to undo.

Then **quit Claude Desktop completely** (Cmd+Q on macOS; closing the window isn't
enough) and reopen it. `notion-switchboard` should show as running under
**Settings → Developer**.

<details>
<summary>Prefer to edit the config by hand?</summary>

Open **Settings → Developer → Edit Config** and add this entry. Use absolute paths
(`which uv` on macOS/Linux, `where uv` on Windows):

```json
{
  "mcpServers": {
    "notion-switchboard": {
      "command": "/absolute/path/to/uv",
      "args": [
        "--directory", "/absolute/path/to/notion-switchboard",
        "run", "--env-file", "/absolute/path/to/notion-switchboard/.env",
        "notion-switchboard"
      ]
    }
  }
}
```

Config file locations:

| OS | Path |
|---|---|
| macOS | `~/Library/Application Support/Claude/claude_desktop_config.json` |
| Windows | `%APPDATA%\Claude\claude_desktop_config.json` |

</details>

### 6. Try it

In a new Claude Desktop chat:

- "Use notion-switchboard: which workspaces can you reach, and which are writable?"
- "Search both workspaces for anything edited recently."
- "Query the Projects database in personal and show the active ones."
- "Copy my 'Architecture' page from personal into work, under 'Engineering Wiki'."
- "Add a row to Document Hub in work, with Category 'Guides' and Status 'Draft', and put this text in the page."
- "Set the Status of the 'Launch plan' row to 'Done'."

## Writing to databases

`create_database_row` and `update_page_properties` take plain values. The server reads the
database schema and builds the Notion property objects for you.

```json
{ "Name": "Setup guide", "Status": "Draft", "Category": "Guides",
  "Tags": ["onboarding", "how-to"], "Due": "2026-12-01", "Done": false }
```

- The property names must match the database exactly. Use `query_database` to see them.
- `select` and `status` take one name. `multi_select` takes a list of names.
- `date` takes an ISO date string, or an object with `start` and `end`.
- `people` takes a list of user IDs. `relation` takes a list of page IDs or URLs.
- A value of `null` clears a `select`, `status` or `date` property.
- For `multi_select`, `people` and `relation`, the list that you send replaces the old list.
- Read-only properties (formula, rollup, created time and similar) cause an error.
- If a database has more than one data source, pass the data-source ID instead of the database ID.

## Moving, archiving and replacing

These three tools change or remove existing content. They need
`NOTION_ALLOW_DESTRUCTIVE_<NAME>=1`. `list_workspaces` shows a `destructive` value for each
workspace, so the model can see in advance whether it may use them.

- `move_page` moves a page under another page, or into a database (`parent_type: "database"`).
  Both pages must be in the same workspace.
- `archive_page` moves a page to the trash. Open Trash in Notion to restore it.
- `replace_page_content` replaces the whole page body. Ask the model to read the page with
  `fetch_page` first, so that it keeps the parts you want.

## Using it alongside Claude's built-in Notion connector

They don't conflict. The built-in connector is a remote connector on your Claude
account (it also works on claude.ai and mobile); notion-switchboard is a local process
that only Claude Desktop runs. Keep both.

When both are on in one chat they can overlap on the same workspace. Say "use
notion-switchboard" when you mean this one, or switch the other off for that chat.
A simple rule: keep a workspace read-only here if you already edit it through the
built-in connector, so every workspace has one tool that writes to it.

## Troubleshooting

| Symptom | Likely cause / fix |
|---|---|
| Server doesn't appear in Claude Desktop | Quit fully and reopen. Check the log: `~/Library/Logs/Claude/mcp-server-notion-switchboard.log` (macOS) or `%APPDATA%\Claude\logs` (Windows). |
| `list_workspaces` is empty | No `NOTION_TOKEN_<NAME>` lines with values in `.env`, or `--env-file` points at the wrong path. |
| `search` returns `[]` | Leave the query **empty** rather than typing `""` (fixed in the server, but older clients may still send it). Otherwise, the token can't see those pages. |
| "Writes are disabled for workspace…" | Working as intended. Add `NOTION_WRITE_<NAME>=1` to `.env` and restart Claude Desktop. |
| "Destructive writes are disabled for workspace…" | Working as intended. Add `NOTION_ALLOW_DESTRUCTIVE_<NAME>=1` to `.env` and restart Claude Desktop. |
| "Unknown property 'X'. Available: …" | The property name does not match the database. Names are case-sensitive. |
| "Notion refused this… (restricted_resource)" | The token lacks write capabilities. Edit it in the developer portal. |
| "Not found in workspace…" | The ID belongs to a different workspace, or the token can't see the page. IDs are per workspace. |
| Changes to `.env` or code don't show up | The server reads them at start-up. Restart Claude Desktop (or the Inspector). |

## Limitations

- **Local only** for now. claude.ai web and mobile connect to remote MCP servers over
  HTTPS, so they can't reach this one. A remote version (Streamable HTTP + auth) is planned.
- **Only the tools above.** Notion's hosted MCP server has many more; this one is
  deliberately small. There is no tool to restore a page from the trash or to change a
  database schema.
- **`copy_page` goes through Markdown**, so embeds, bookmarks, synced blocks and some
  other block types don't survive. It returns `warnings` when that happens.
- `create_page` nests under a **page**, not directly inside a database. Use
  `create_database_row` to add a row to a database.
- `files`, `place` and `verification` properties cannot be set with plain values.

## Development

```
src/notion_switchboard/
  config.py    # env vars -> workspaces (+ write flags)
  notion.py    # NotionGateway (all HTTP calls) + JSON-flattening helpers
  server.py    # MCP tools and guardrails
scripts/install_claude_desktop.py
tests/         # offline; a fake Notion records every request body
docs/          # the why and the build notes (blog drafts)
```

```bash
uv run pytest
```

Every Notion call goes through `NotionGateway._req`, so tests can assert the exact
request bodies. The write guardrail is covered by tests that fail if the check is
removed.

## Why I built this

See [`docs/01-why-notion-switchboard.md`](docs/01-why-notion-switchboard.md) and the
build notes in [`docs/02-build-notes.md`](docs/02-build-notes.md).

## License

[MIT](LICENSE). Provided as is, without warranty. You're responsible for the tokens you
configure and for what you let the model write to your workspaces.
