"""Talking to Notion.

`NotionGateway` wraps one workspace's client and sends every request through
`client.request(...)`. Two reasons:
  1. notion-client 3.1 silently drops `markdown_version` from the markdown
     endpoints, and we need "v2" on both read and write.
  2. Tests can fake one method (`request`) and assert the exact request bodies.

Everything else here is pure helpers that flatten Notion's verbose JSON.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from notion_client import AsyncClient
from notion_client.errors import APIResponseError

from .config import Workspace

# 2026-03-11 is the only version the page-markdown endpoints accept.
NOTION_VERSION = "2026-03-11"
# "v2" = Notion-flavored Markdown: recommended for writes, opt-in for reads.
# Using it on both sides keeps copy_page lossless-ish.
MARKDOWN_VERSION = "v2"


class NotionGateway:
    def __init__(self, client: Any) -> None:
        self._c = client

    async def _req(self, method: str, path: str, *, query: dict | None = None, body: dict | None = None) -> Any:
        return await self._c.request(path=path, method=method, query=query, body=body)

    # --- reads -------------------------------------------------------------
    async def search(self, query: str, limit: int) -> dict[str, Any]:
        return await self._req("POST", "search", body=search_params(query, limit))

    async def page(self, page_id: str) -> dict[str, Any]:
        return await self._req("GET", f"pages/{page_id}")

    async def page_markdown(self, page_id: str) -> dict[str, Any]:
        return await self._req("GET", f"pages/{page_id}/markdown", query={"markdown_version": MARKDOWN_VERSION})

    async def query_rows(
        self, database_id: str, filter: dict | None, sorts: list | None, limit: int
    ) -> dict[str, Any]:
        """Query a database by either its data-source ID or its database ID.

        Since API 2025-09-03, rows live in *data sources* inside a database. Search
        returns data-source IDs; a database URL copied from Notion holds the
        database ID. Try the first, fall back to resolving the second.
        """
        body: dict[str, Any] = {"page_size": max(1, min(limit, 100))}
        if filter:
            body["filter"] = filter
        if sorts:
            body["sorts"] = sorts
        try:
            return await self._req("POST", f"data_sources/{database_id}/query", body=body)
        except APIResponseError as exc:
            if exc.code != "object_not_found":
                raise
            not_found = exc
        try:
            db = await self._req("GET", f"databases/{database_id}")
        except APIResponseError as exc:
            raise not_found from exc  # neither a data source nor a database
        sources = db.get("data_sources") or []
        if not sources:
            raise not_found
        return await self._req("POST", f"data_sources/{sources[0]['id']}/query", body=body)

    # --- writes ------------------------------------------------------------
    async def append_markdown(self, page_id: str, markdown: str, at_start: bool = False) -> dict[str, Any]:
        body = {
            "type": "insert_content",
            "insert_content": {"content": markdown, "position": {"type": "start" if at_start else "end"}},
            "markdown_version": MARKDOWN_VERSION,
        }
        return await self._req("PATCH", f"pages/{page_id}/markdown", body=body)

    async def data_source(self, database_id: str) -> dict[str, Any]:
        """Return the data source (with its property schema) for a data-source ID or a database ID."""
        try:
            return await self._req("GET", f"data_sources/{database_id}")
        except APIResponseError as exc:
            if exc.code != "object_not_found":
                raise
            not_found = exc
        try:
            db = await self._req("GET", f"databases/{database_id}")
        except APIResponseError as exc:
            raise not_found from exc
        sources = db.get("data_sources") or []
        if not sources:
            raise not_found
        if len(sources) > 1:
            names = ", ".join(f"{s.get('name')} ({s['id']})" for s in sources)
            raise AmbiguousDatabaseError(f"This database has several data sources: {names}. Pass one data-source ID.")
        return await self._req("GET", f"data_sources/{sources[0]['id']}")

    async def create_row(
        self, data_source_id: str, properties: dict[str, Any], markdown: str
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "parent": {"type": "data_source_id", "data_source_id": data_source_id},
            "properties": properties,
        }
        if markdown.strip():
            body["markdown"] = markdown
            body["markdown_version"] = MARKDOWN_VERSION
        return await self._req("POST", "pages", body=body)

    async def update_properties(self, page_id: str, properties: dict[str, Any]) -> dict[str, Any]:
        return await self._req("PATCH", f"pages/{page_id}", body={"properties": properties})

    async def move_page(self, page_id: str, parent: dict[str, Any]) -> dict[str, Any]:
        return await self._req("POST", f"pages/{page_id}/move", body={"parent": parent})

    async def trash_page(self, page_id: str) -> dict[str, Any]:
        return await self._req("PATCH", f"pages/{page_id}", body={"in_trash": True})

    async def replace_markdown(self, page_id: str, markdown: str, allow_deleting_children: bool) -> dict[str, Any]:
        body = {
            "type": "replace_content",
            "replace_content": {"new_str": markdown, "allow_deleting_content": allow_deleting_children},
            "markdown_version": MARKDOWN_VERSION,
        }
        return await self._req("PATCH", f"pages/{page_id}/markdown", body=body)

    async def create_page(self, parent_page_id: str, title: str, markdown: str) -> dict[str, Any]:
        body: dict[str, Any] = {
            "parent": {"type": "page_id", "page_id": parent_page_id},
            "properties": {"title": {"title": [{"text": {"content": title}}]}},
        }
        if markdown.strip():
            body["markdown"] = markdown
            body["markdown_version"] = MARKDOWN_VERSION
        return await self._req("POST", "pages", body=body)


ClientFactory = Callable[[Workspace], NotionGateway]


def default_client_factory(ws: Workspace) -> NotionGateway:
    return NotionGateway(AsyncClient(auth=ws.token, notion_version=NOTION_VERSION))


class UnknownWorkspaceError(KeyError):
    pass


class AmbiguousDatabaseError(ValueError):
    pass


class PropertyValueError(ValueError):
    pass


class Switchboard:
    """Routes each request to the right workspace's gateway.

    Stateless by design: every tool call names its workspace, so there's no
    "current workspace" to get out of sync between calls.
    """

    def __init__(self, workspaces: dict[str, Workspace], client_factory: ClientFactory = default_client_factory) -> None:
        self._workspaces = workspaces
        self._factory = client_factory
        self._clients: dict[str, NotionGateway] = {}

    @property
    def names(self) -> list[str]:
        return list(self._workspaces)

    def workspace(self, name: str) -> Workspace:
        key = name.strip().lower()
        if key not in self._workspaces:
            raise UnknownWorkspaceError(key)
        return self._workspaces[key]

    def client(self, name: str) -> NotionGateway:
        ws = self.workspace(name)
        if ws.name not in self._clients:  # create lazily, reuse after
            self._clients[ws.name] = self._factory(ws)
        return self._clients[ws.name]


# --- pure helpers -----------------------------------------------------------

def search_params(query: str, limit: int) -> dict[str, Any]:
    """Build the body for POST /v1/search.

    An empty `query` must be OMITTED, not sent as "": Notion treats "" as a title
    filter that matches nothing. Omitted = "no title filter", so we get everything
    the token can see, newest first.
    """
    params: dict[str, Any] = {"page_size": max(1, min(limit, 50))}
    # Clients (and models) sometimes send a literal `""` meaning "empty".
    cleaned = query.strip().strip("\"'").strip()
    if cleaned:
        params["query"] = cleaned
    else:
        params["sort"] = {"direction": "descending", "timestamp": "last_edited_time"}
    return params


def plain_text(rich_text: list[dict[str, Any]] | None) -> str:
    return "".join(part.get("plain_text", "") for part in rich_text or [])


def title_of(obj: dict[str, Any]) -> str:
    """Pages keep their title in whichever property has type 'title';
    data sources keep it in a top-level 'title' array."""
    if obj.get("object") == "page":
        for prop in (obj.get("properties") or {}).values():
            if prop.get("type") == "title":
                return plain_text(prop.get("title")) or "Untitled"
        return "Untitled"
    return plain_text(obj.get("title")) or "Untitled"


def summarize(obj: dict[str, Any]) -> dict[str, str]:
    return {
        "id": obj.get("id", ""),
        "type": obj.get("object", ""),
        "title": title_of(obj),
        "url": obj.get("url", ""),
        "last_edited": obj.get("last_edited_time", ""),
    }


def simplify_property(prop: dict[str, Any]) -> Any:
    """Turn one Notion property value into a plain JSON value."""
    t = prop.get("type")
    v = prop.get(t)
    if v is None:
        return None
    match t:
        case "title" | "rich_text":
            return plain_text(v)
        case "select" | "status":
            return v.get("name")
        case "multi_select":
            return [o.get("name") for o in v]
        case "date":
            return v.get("start") if not v.get("end") else f"{v['start']} → {v['end']}"
        case "people":
            return [p.get("name") or p.get("id") for p in v]
        case "relation":
            return [r.get("id") for r in v]
        case "files":
            return [f.get("name") for f in v]
        case "unique_id":
            return f"{v.get('prefix') or ''}{'-' if v.get('prefix') else ''}{v.get('number')}"
        case "formula":
            return v.get(v.get("type"))
        case "rollup":
            inner = v.get(v.get("type"))
            return [simplify_property(i) for i in inner] if v.get("type") == "array" else inner
        case "created_by" | "last_edited_by":
            return v.get("name") or v.get("id")
        case _:  # number, checkbox, url, email, phone_number, created_time, last_edited_time
            return v


def summarize_row(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": row.get("id", ""),
        "title": title_of(row),
        "url": row.get("url", ""),
        "properties": {name: simplify_property(p) for name, p in (row.get("properties") or {}).items()},
    }


_HEX_ID = re.compile(r"([0-9a-fA-F]{32})$")


def normalize_page_id(value: str) -> str:
    """Accept a bare ID, a dashed UUID, or a Notion URL/slug; return the 32-hex ID.

    "https://app.notion.com/p/My-Page-421aa6dc...956?pvs=204" -> "421aa6dc...956"
    """
    last = value.strip().split("?")[0].split("#")[0].rstrip("/").split("/")[-1]
    match = _HEX_ID.search(last.replace("-", ""))
    return match.group(1).lower() if match else value.strip()


def page_url(page_id: str) -> str:
    return f"https://www.notion.so/{normalize_page_id(page_id)}"


_READ_ONLY_TYPES = {"formula", "rollup", "unique_id", "created_time", "created_by",
                    "last_edited_time", "last_edited_by", "button", "verification"}


def _rich(text: str) -> list[dict[str, Any]]:
    return [{"text": {"content": text}}]


def _names(value: Any) -> list[str]:
    if value is None:
        return []
    return [value] if isinstance(value, str) else [str(v) for v in value]


def _convert_value(name: str, ptype: str, value: Any) -> dict[str, Any]:
    match ptype:
        case "title" | "rich_text":
            return {ptype: _rich(str(value)) if value not in (None, "") else []}
        case "number":
            return {"number": value}
        case "checkbox":
            return {"checkbox": bool(value)}
        case "url" | "email" | "phone_number":
            return {ptype: value}
        case "select" | "status":
            return {ptype: {"name": str(value)} if value not in (None, "") else None}
        case "multi_select":
            return {"multi_select": [{"name": n} for n in _names(value)]}
        case "date":
            if value in (None, ""):
                return {"date": None}
            if isinstance(value, dict):
                return {"date": value}
            return {"date": {"start": str(value)}}
        case "people" | "relation":
            return {ptype: [{"id": normalize_page_id(n) if ptype == "relation" else n} for n in _names(value)]}
    raise PropertyValueError(f"Property '{name}' has type '{ptype}', which this server can't set.")


def to_notion_properties(schema: dict[str, Any], values: dict[str, Any]) -> dict[str, Any]:
    """Turn plain values ({"Status": "Draft", "Tags": ["a"]}) into Notion property objects.

    `schema` is a data source's `properties` map. A value that is already a Notion
    property object (a dict holding the type's own key) is passed through unchanged.
    """
    out: dict[str, Any] = {}
    for name, value in values.items():
        prop = schema.get(name)
        if prop is None:
            raise PropertyValueError(
                f"Unknown property '{name}'. Available: {', '.join(sorted(schema)) or 'none'}."
            )
        ptype = prop.get("type", "")
        if ptype in _READ_ONLY_TYPES:
            raise PropertyValueError(f"Property '{name}' ({ptype}) is read-only.")
        if isinstance(value, dict) and ptype in value:
            out[name] = value
        else:
            out[name] = _convert_value(name, ptype, value)
    return out
