"""The MCP server. Every tool takes a `workspace` argument.

Read tools:  list_workspaces, search, fetch_page, query_database
Write tools: append_to_page, create_page, copy_page, create_database_row,
             update_page_properties
Destructive tools: move_page, archive_page, replace_page_content

Guardrails for writes:
  - OFF by default; enabled per workspace with NOTION_WRITE_<NAME>=1
  - destructive tools also need NOTION_ALLOW_DESTRUCTIVE_<NAME>=1
  - archive_page moves to trash (restorable in Notion), it never hard-deletes
  - size cap on content Claude can write in one call
  - every write returns the URL of what changed, so a human can check it
"""

from __future__ import annotations

import logging
from typing import Any, Literal, TypedDict

import httpx
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import ToolAnnotations
from notion_client.errors import APIResponseError, RequestTimeoutError

from .config import DESTRUCTIVE_PREFIX, WRITE_PREFIX
from .notion import (
    AmbiguousDatabaseError,
    NotionGateway,
    PropertyValueError,
    Switchboard,
    UnknownWorkspaceError,
    normalize_page_id,
    page_url,
    summarize,
    summarize_row,
    title_of,
    to_notion_properties,
)

log = logging.getLogger("notion_switchboard")

MAX_WRITE_CHARS = 50_000

INSTRUCTIONS = """\
Gives access to several Notion workspaces through one connector.
Call list_workspaces first, then pass one of its names as `workspace` to every
other tool. IDs belong to one workspace: use an ID only with the workspace you
found it in. Write tools work only on workspaces marked writable. Tools that
move, archive or replace content also need `destructive` to be true for that
workspace. Before you use one, tell the user what will change. After any write,
give the user the returned URL."""

READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=True)
# Additive writes: they change things (not read-only) but never destroy existing
# content, and repeating them creates duplicates (not idempotent).
ADDITIVE_WRITE = ToolAnnotations(
    read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=True
)
# Overwrites or removes existing content. Repeating the same call changes nothing more.
DESTRUCTIVE_WRITE = ToolAnnotations(
    read_only_hint=False, destructive_hint=True, idempotent_hint=True, open_world_hint=True
)


class WorkspaceInfo(TypedDict):
    name: str
    writable: bool
    destructive: bool


class SearchHit(TypedDict):
    id: str
    type: str
    title: str
    url: str
    last_edited: str


class Row(TypedDict):
    id: str
    title: str
    url: str
    properties: dict[str, Any]


class WriteResult(TypedDict):
    workspace: str
    page_id: str
    url: str


class CopyResult(TypedDict):
    from_workspace: str
    to_workspace: str
    source_url: str
    new_page_id: str
    url: str
    warnings: list[str]


# --- guardrail helpers ------------------------------------------------------

def _client(board: Switchboard, workspace: str) -> NotionGateway:
    try:
        return board.client(workspace)
    except UnknownWorkspaceError:
        known = ", ".join(board.names) or "none configured"
        # ToolError = an anticipated failure: Claude sees this message and can recover.
        raise ToolError(f"Unknown workspace '{workspace}'. Available: {known}.") from None


def _writable_client(board: Switchboard, workspace: str) -> NotionGateway:
    client = _client(board, workspace)  # validates the name first
    ws = board.workspace(workspace)
    if not ws.writable:
        raise ToolError(
            f"Writes are disabled for workspace '{ws.name}'. This is deliberate: the user "
            f"must set {WRITE_PREFIX}{ws.name.upper()}=1 in .env and restart the server. "
            "Do not retry; tell the user."
        )
    return client


def _destructive_client(board: Switchboard, workspace: str) -> NotionGateway:
    client = _writable_client(board, workspace)
    ws = board.workspace(workspace)
    if not ws.destructive:
        raise ToolError(
            f"Destructive writes are disabled for workspace '{ws.name}'. This is deliberate: the "
            f"user must set {DESTRUCTIVE_PREFIX}{ws.name.upper()}=1 in .env and restart the "
            "server. Do not retry; tell the user."
        )
    return client


def _check_size(markdown: str) -> None:
    if len(markdown) > MAX_WRITE_CHARS:
        raise ToolError(
            f"Content is {len(markdown):,} characters; the limit per call is {MAX_WRITE_CHARS:,}. "
            "Split it into several calls (append_to_page adds more after the first)."
        )


def _notion_error(exc: Exception, workspace: str) -> ToolError:
    if isinstance(exc, ToolError):
        return exc
    if isinstance(exc, (AmbiguousDatabaseError, PropertyValueError)):
        return ToolError(str(exc))
    if isinstance(exc, APIResponseError):
        if exc.code == "object_not_found":
            return ToolError(
                f"Not found in workspace '{workspace}'. The ID may belong to a different "
                "workspace, or this token can't see it."
            )
        if exc.code in ("restricted_resource", "unauthorized"):
            return ToolError(
                f"Notion refused this for workspace '{workspace}' ({exc.code}). The token may lack "
                "the needed capability (e.g. update/insert content)."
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


def _content_warnings(md: dict[str, Any]) -> list[str]:
    warnings = [w.get("message", str(w)) for w in md.get("warnings") or []]
    if md.get("truncated"):
        warnings.append("Source page was truncated by Notion (very large page); the copy is partial.")
    if md.get("unknown_block_ids") or "<unknown" in md.get("markdown", ""):
        warnings.append(
            "Some blocks couldn't be read as Markdown (e.g. embeds, bookmarks, or restricted "
            "blocks) and were not copied."
        )
    return warnings


# --- server -----------------------------------------------------------------

def build_server(board: Switchboard) -> MCPServer:
    mcp = MCPServer(name="notion-switchboard", instructions=INSTRUCTIONS)

    # ---- reads ----

    @mcp.tool(annotations=READ_ONLY)
    def list_workspaces() -> list[WorkspaceInfo]:
        """List the Notion workspaces this server can reach, and whether each allows writes
        (`writable`) and destructive writes (`destructive`: move, archive, replace content).

        Call this first. Pass a returned `name` as the `workspace` argument to the other tools.
        """
        return [
            {"name": n, "writable": board.workspace(n).writable, "destructive": board.workspace(n).destructive}
            for n in board.names
        ]

    @mcp.tool(annotations=READ_ONLY)
    async def search(workspace: str, query: str = "", limit: int = 10) -> list[SearchHit]:
        """Search page and database titles in one Notion workspace.

        Args:
            workspace: A name from list_workspaces.
            query: Words to match against titles. Leave it out to list recently edited items.
            limit: Max results, 1-50.
        """
        client = _client(board, workspace)
        try:
            resp = await client.search(query, limit)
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
        try:
            resp = await client.page_markdown(normalize_page_id(page_id))
        except Exception as exc:
            raise _notion_error(exc, workspace) from exc
        text = resp.get("markdown", "")
        if resp.get("truncated"):
            text += "\n\n[Page truncated by Notion: very large page.]"
        return text

    @mcp.tool(annotations=READ_ONLY)
    async def query_database(
        workspace: str,
        database_id: str,
        filter: dict[str, Any] | None = None,
        sorts: list[dict[str, Any]] | None = None,
        limit: int = 25,
    ) -> list[Row]:
        """Read rows from a Notion database (e.g. Projects, Recipes) with their property values.

        Args:
            workspace: The workspace the database lives in.
            database_id: Database or data-source ID/URL (search returns these as type "data_source").
            filter: Optional Notion filter object, e.g.
                {"property": "Status", "status": {"equals": "In progress"}}.
                Property names must match the database exactly; query without a filter first
                to see them.
            sorts: Optional, e.g. [{"property": "Due", "direction": "ascending"}].
            limit: Max rows, 1-100.
        """
        client = _client(board, workspace)
        try:
            resp = await client.query_rows(normalize_page_id(database_id), filter, sorts, limit)
        except Exception as exc:
            raise _notion_error(exc, workspace) from exc
        return [summarize_row(r) for r in resp.get("results", []) if r.get("object") == "page"]

    # ---- writes (additive only, opt-in per workspace) ----

    @mcp.tool(annotations=ADDITIVE_WRITE)
    async def append_to_page(
        workspace: str, page_id: str, markdown: str, position: Literal["end", "start"] = "end"
    ) -> WriteResult:
        """Add Markdown content to an existing page. Never removes existing content.

        Only works if list_workspaces shows the workspace as writable.

        Args:
            workspace: The workspace the page lives in.
            page_id: Page ID or URL.
            markdown: Content to add (headings, lists, checkboxes, etc.).
            position: "end" (default) or "start" of the page.
        """
        client = _writable_client(board, workspace)
        _check_size(markdown)
        pid = normalize_page_id(page_id)
        try:
            await client.append_markdown(pid, markdown, at_start=(position == "start"))
        except Exception as exc:
            raise _notion_error(exc, workspace) from exc
        log.info("append_to_page workspace=%s page=%s chars=%d", workspace, pid, len(markdown))
        return {"workspace": board.workspace(workspace).name, "page_id": pid, "url": page_url(pid)}

    @mcp.tool(annotations=ADDITIVE_WRITE)
    async def create_page(workspace: str, parent_page_id: str, title: str, markdown: str = "") -> WriteResult:
        """Create a new page under an existing page.

        Only works if list_workspaces shows the workspace as writable.

        Args:
            workspace: The workspace to create it in.
            parent_page_id: ID or URL of the page to nest it under (a page, not a database).
            title: Page title.
            markdown: Optional page body.
        """
        client = _writable_client(board, workspace)
        _check_size(markdown)
        if not title.strip():
            raise ToolError("title must not be empty.")
        parent = normalize_page_id(parent_page_id)
        try:
            page = await client.create_page(parent, title.strip(), markdown)
        except Exception as exc:
            raise _notion_error(exc, workspace) from exc
        log.info("create_page workspace=%s parent=%s id=%s", workspace, parent, page.get("id"))
        return {
            "workspace": board.workspace(workspace).name,
            "page_id": page.get("id", ""),
            "url": page.get("url") or page_url(page.get("id", "")),
        }

    @mcp.tool(annotations=ADDITIVE_WRITE)
    async def copy_page(
        from_workspace: str,
        page_id: str,
        to_workspace: str,
        to_parent_page_id: str,
        title: str | None = None,
    ) -> CopyResult:
        """Copy a page's content from one workspace into another, as a new page.

        Reads the source as Markdown and creates a new page under `to_parent_page_id`.
        The source is not changed. Only the target workspace needs to be writable.
        Some block types (embeds, bookmarks, synced blocks) don't survive Markdown;
        check `warnings` and tell the user about them.

        Args:
            from_workspace: Workspace the source page lives in.
            page_id: Source page ID or URL.
            to_workspace: Workspace to copy into (may be the same one).
            to_parent_page_id: ID or URL of a page in `to_workspace` to nest the copy under.
            title: Optional new title; defaults to the source page's title.
        """
        source = _client(board, from_workspace)
        target = _writable_client(board, to_workspace)
        pid = normalize_page_id(page_id)
        try:
            meta = await source.page(pid)
            md = await source.page_markdown(pid)
        except Exception as exc:
            raise _notion_error(exc, from_workspace) from exc
        body = md.get("markdown", "")
        _check_size(body)
        new_title = (title or "").strip() or title_of(meta)
        try:
            page = await target.create_page(normalize_page_id(to_parent_page_id), new_title, body)
        except Exception as exc:
            raise _notion_error(exc, to_workspace) from exc
        log.info("copy_page %s:%s -> %s:%s", from_workspace, pid, to_workspace, page.get("id"))
        return {
            "from_workspace": board.workspace(from_workspace).name,
            "to_workspace": board.workspace(to_workspace).name,
            "source_url": meta.get("url") or page_url(pid),
            "new_page_id": page.get("id", ""),
            "url": page.get("url") or page_url(page.get("id", "")),
            "warnings": _content_warnings(md),
        }

    @mcp.tool(annotations=ADDITIVE_WRITE)
    async def create_database_row(
        workspace: str,
        database_id: str,
        properties: dict[str, Any],
        markdown: str = "",
    ) -> WriteResult:
        """Add a row (a page) to a database, with property values and optional page content.

        Only works if list_workspaces shows the workspace as writable.

        Args:
            workspace: The workspace the database lives in.
            database_id: Database or data-source ID/URL.
            properties: Property name -> plain value, e.g.
                {"Name": "Setup guide", "Status": "Draft", "Category": "Docs",
                 "Tags": ["a", "b"], "Due": "2026-12-01"}.
                Names must match the database. Use query_database first to see them.
                The title property is required for a useful row.
            markdown: Optional page body.
        """
        client = _writable_client(board, workspace)
        _check_size(markdown)
        try:
            source = await client.data_source(normalize_page_id(database_id))
            props = to_notion_properties(source.get("properties") or {}, properties)
            page = await client.create_row(source["id"], props, markdown)
        except Exception as exc:
            raise _notion_error(exc, workspace) from exc
        log.info("create_database_row workspace=%s source=%s id=%s", workspace, source["id"], page.get("id"))
        return {
            "workspace": board.workspace(workspace).name,
            "page_id": page.get("id", ""),
            "url": page.get("url") or page_url(page.get("id", "")),
        }

    @mcp.tool(annotations=DESTRUCTIVE_WRITE)
    async def update_page_properties(workspace: str, page_id: str, properties: dict[str, Any]) -> WriteResult:
        """Set property values on a database row, such as Status, Category, Owner or Priority.

        Overwrites the old value of each property you name; other properties are kept.
        Pass null to clear a value. Only works if the workspace is writable.

        Args:
            workspace: The workspace the page lives in.
            page_id: Page ID or URL of a database row.
            properties: Property name -> plain value, e.g. {"Status": "Done", "Priority": "High"}.
                For multi_select, people and relation, the list replaces the old list.
        """
        client = _writable_client(board, workspace)
        pid = normalize_page_id(page_id)
        try:
            page = await client.page(pid)
            source_id = (page.get("parent") or {}).get("data_source_id")
            if not source_id:
                raise ToolError("This page is not a database row, so it has no properties to update.")
            source = await client.data_source(source_id)
            props = to_notion_properties(source.get("properties") or {}, properties)
            await client.update_properties(pid, props)
        except Exception as exc:
            raise _notion_error(exc, workspace) from exc
        log.info("update_page_properties workspace=%s page=%s keys=%s", workspace, pid, sorted(properties))
        return {"workspace": board.workspace(workspace).name, "page_id": pid, "url": page_url(pid)}

    # ---- destructive writes (need a second flag) ----

    @mcp.tool(annotations=DESTRUCTIVE_WRITE)
    async def move_page(
        workspace: str,
        page_id: str,
        new_parent_id: str,
        parent_type: Literal["page", "database"] = "page",
    ) -> WriteResult:
        """Move a page under another page, or into a database, in the same workspace.

        Needs the workspace to allow destructive writes (see list_workspaces).

        Args:
            workspace: The workspace both pages live in.
            page_id: Page ID or URL to move.
            new_parent_id: ID or URL of the new parent page or database.
            parent_type: "page" (default) or "database".
        """
        client = _destructive_client(board, workspace)
        pid = normalize_page_id(page_id)
        parent_id = normalize_page_id(new_parent_id)
        try:
            if parent_type == "database":
                source = await client.data_source(parent_id)
                parent = {"type": "data_source_id", "data_source_id": source["id"]}
            else:
                parent = {"type": "page_id", "page_id": parent_id}
            await client.move_page(pid, parent)
        except Exception as exc:
            raise _notion_error(exc, workspace) from exc
        log.info("move_page workspace=%s page=%s -> %s:%s", workspace, pid, parent_type, parent_id)
        return {"workspace": board.workspace(workspace).name, "page_id": pid, "url": page_url(pid)}

    @mcp.tool(annotations=DESTRUCTIVE_WRITE)
    async def archive_page(workspace: str, page_id: str) -> WriteResult:
        """Move a page to Notion's trash. The user can restore it from Trash in Notion.

        Needs the workspace to allow destructive writes (see list_workspaces).
        Confirm with the user which page you are about to archive.

        Args:
            workspace: The workspace the page lives in.
            page_id: Page ID or URL.
        """
        client = _destructive_client(board, workspace)
        pid = normalize_page_id(page_id)
        try:
            await client.trash_page(pid)
        except Exception as exc:
            raise _notion_error(exc, workspace) from exc
        log.info("archive_page workspace=%s page=%s", workspace, pid)
        return {"workspace": board.workspace(workspace).name, "page_id": pid, "url": page_url(pid)}

    @mcp.tool(annotations=DESTRUCTIVE_WRITE)
    async def replace_page_content(
        workspace: str, page_id: str, markdown: str, allow_deleting_child_pages: bool = False
    ) -> WriteResult:
        """Replace the whole body of a page with new Markdown. The old body is lost.

        Needs the workspace to allow destructive writes (see list_workspaces).
        Read the page with fetch_page first, so you keep what should stay. By default
        Notion refuses if the replacement would delete child pages or databases.

        Args:
            workspace: The workspace the page lives in.
            page_id: Page ID or URL.
            markdown: The new full content of the page.
            allow_deleting_child_pages: Set true only if the user agreed to delete child
                pages and databases that the new content leaves out.
        """
        client = _destructive_client(board, workspace)
        _check_size(markdown)
        pid = normalize_page_id(page_id)
        try:
            await client.replace_markdown(pid, markdown, allow_deleting_child_pages)
        except Exception as exc:
            raise _notion_error(exc, workspace) from exc
        log.info("replace_page_content workspace=%s page=%s chars=%d", workspace, pid, len(markdown))
        return {"workspace": board.workspace(workspace).name, "page_id": pid, "url": page_url(pid)}

    return mcp
