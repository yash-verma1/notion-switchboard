"""The MCP server: three read-only tools that take a `workspace` argument."""

from __future__ import annotations

import logging
from typing import TypedDict

import httpx

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import ToolAnnotations
from notion_client.errors import APIResponseError, RequestTimeoutError

from .notion import Switchboard, UnknownWorkspaceError, normalize_page_id, search_params, summarize

log = logging.getLogger("notion_switchboard")

INSTRUCTIONS = """\
Gives access to several Notion workspaces through one connector.
Call list_workspaces first, then pass one of its names as `workspace` to every
other tool. Page IDs belong to one workspace: fetch a page with the same
workspace you found it in."""

READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=True)


class SearchHit(TypedDict):
    id: str
    type: str
    title: str
    url: str
    last_edited: str


def _client(board: Switchboard, workspace: str):
    try:
        return board.client(workspace)
    except UnknownWorkspaceError:
        known = ", ".join(board.names) or "none configured"
        # ToolError = an anticipated failure: Claude sees this message and can recover.
        raise ToolError(f"Unknown workspace '{workspace}'. Available: {known}.") from None


def _notion_error(exc: Exception, workspace: str) -> ToolError:
    if isinstance(exc, APIResponseError):
        if exc.code == "object_not_found":
            return ToolError(
                f"Not found in workspace '{workspace}'. The ID may belong to a different "
                "workspace, or this token can't see the page."
            )
        if exc.code == "rate_limited":
            return ToolError("Notion rate limit hit. Wait a moment and retry.")
        return ToolError(f"Notion API error ({exc.code}): {exc}")
    if isinstance(exc, RequestTimeoutError):
        return ToolError("Notion request timed out. Retry.")
    if isinstance(exc, httpx.HTTPError):
        log.warning("Network error talking to Notion: %s", exc)
        return ToolError(f"Couldn't reach Notion ({type(exc).__name__}). Check the network or proxy.")
    raise exc  # not anticipated: let the SDK treat it as a crash and log the traceback


def build_server(board: Switchboard) -> MCPServer:
    mcp = MCPServer(name="notion-switchboard", instructions=INSTRUCTIONS)

    @mcp.tool(annotations=READ_ONLY)
    def list_workspaces() -> list[str]:
        """List the Notion workspaces this server can reach.

        Call this first. Pass one of the returned names as the `workspace`
        argument to the other tools.
        """
        return board.names

    @mcp.tool(annotations=READ_ONLY)
    async def search(workspace: str, query: str = "", limit: int = 10) -> list[SearchHit]:
        """Search page and database titles in one Notion workspace.

        Args:
            workspace: A name from list_workspaces, e.g. "personal".
            query: Words to match against titles. Leave it out to list recently edited items.
            limit: Max results, 1-50.
        """
        client = _client(board, workspace)
        try:
            resp = await client.search(**search_params(query, limit))
        except Exception as exc:
            raise _notion_error(exc, workspace) from exc
        return [summarize(r) for r in resp.get("results", [])]

    @mcp.tool(annotations=READ_ONLY)
    async def fetch_page(workspace: str, page_id: str) -> str:
        """Read a Notion page's content as Markdown.

        Args:
            workspace: The workspace the page lives in (same one you searched).
            page_id: Page ID or URL from search results.
        """
        client = _client(board, workspace)
        page_id = normalize_page_id(page_id)
        try:
            resp = await client.pages.retrieve_markdown(page_id=page_id)
        except Exception as exc:
            raise _notion_error(exc, workspace) from exc
        text = resp.get("markdown", "")
        if resp.get("truncated"):
            text += "\n\n[Page truncated by Notion: very large page.]"
        return text

    return mcp
