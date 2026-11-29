# Why I built a Notion "switchboard" MCP server

> Blog draft, part 1: the why. Part 2 (`02-build-notes.md`) is the how.

## The problem

I keep more than one Notion workspace: a personal "Life OS" and a separate one for
product work (architecture, engineering wiki, financials). I use Claude with
Notion's official connector, and it works well, but only for **one workspace at a
time**.

- Claude's Notion connector holds one workspace; switching means disconnecting and
  reconnecting, and the switch applies to every chat, not just one.
  ([Composio guide](https://composio.dev/content/how-to-connect-multiple-notion-workspaces-to-claude))
- You can't add the same connector twice under another name; claude.ai rejects a
  second server with the same URL.
  ([Carly blog](https://www.usecarly.com/blog/how-to-connect-multiple-notion-workspaces-to-claude/))
- Underneath, Notion's API credentials are per-workspace too: a personal access
  token belongs to one workspace.
  ([Notion docs](https://developers.notion.com/guides/connections-and-tokens/personal-access-tokens))

Hosted multi-workspace connectors exist, but they route your Notion data through a
third party. My product workspace holds financials and architecture docs. I'd rather
own the hop.

## The idea

If every Notion token is single-workspace, put one small server in front of
*several* tokens and let the model choose which one to use per call:

```
Claude ──MCP──▶ notion-switchboard ──▶ Notion API (token: personal)
                                   └─▶ Notion API (token: product)
```

Claude sees workspace **names** (`personal`, `product`). Tokens never leave the
server.

## Design decisions worth explaining

1. **A `workspace` argument on every tool, not a `switch_workspace` tool.**
   A switch tool means server-side "current workspace" state that can drift
   between calls. Making every call self-describing keeps the server stateless,
   which also matches where MCP itself is heading: the 2026-07-28 spec revision
   removed protocol-level sessions from Streamable HTTP.
   ([MCP spec](https://modelcontextprotocol.io/specification/draft/basic/transports/streamable-http))
2. **Personal access tokens, not internal integrations.** A PAT uses the creator's
   own page permissions, so there's no "share each page with the integration" step.
   ([Notion docs](https://developers.notion.com/guides/connections-and-tokens/personal-access-tokens))
3. **Read-only first.** Three tools: `list_workspaces`, `search`, `fetch_page`. They're
   marked read-only with MCP tool annotations. Writes come later, deliberately.
4. **Local (stdio) first, remote later.** Claude Desktop launches local servers as
   subprocesses. claude.ai custom connectors are reached from Anthropic's cloud, so
   a remote version has to be on the public internet with auth.
   ([Claude Help Center](https://support.claude.com/en/articles/11175166-get-started-with-custom-connectors-using-remote-mcp))

## What this costs you

- You only get the tools you write. Notion's hosted MCP server has many more.
- Tokens live on your machine/server, so you own their security (env vars, never git,
  revoke on leak).

## TODO for the post
- [ ] Screenshot: Claude Desktop calling `search` in two workspaces in one chat
- [ ] Short demo GIF
- [ ] Link to repo + "how to add your own tool" section
