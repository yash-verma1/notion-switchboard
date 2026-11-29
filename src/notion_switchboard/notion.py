"""One Notion API client per workspace, plus helpers that flatten Notion's
verbose JSON into the small shapes Claude actually needs."""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from notion_client import AsyncClient

from .config import Workspace

# 2026-03-11 is the only version the page-markdown endpoint accepts
# (https://developers.notion.com/reference/retrieve-page-markdown).
NOTION_VERSION = "2026-03-11"

ClientFactory = Callable[[Workspace], Any]


def default_client_factory(ws: Workspace) -> AsyncClient:
    return AsyncClient(auth=ws.token, notion_version=NOTION_VERSION)


class UnknownWorkspaceError(KeyError):
    pass


class Switchboard:
    """Routes each request to the right workspace's client.

    Stateless by design: every tool call names its workspace, so there's no
    "current workspace" to get out of sync between calls.
    """

    def __init__(
        self,
        workspaces: dict[str, Workspace],
        client_factory: ClientFactory = default_client_factory,
    ) -> None:
        self._workspaces = workspaces
        self._factory = client_factory
        self._clients: dict[str, Any] = {}

    @property
    def names(self) -> list[str]:
        return list(self._workspaces)

    def client(self, name: str) -> Any:
        key = name.strip().lower()
        if key not in self._workspaces:
            raise UnknownWorkspaceError(key)
        if key not in self._clients:  # create lazily, reuse after
            self._clients[key] = self._factory(self._workspaces[key])
        return self._clients[key]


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


_HEX_ID = re.compile(r"([0-9a-fA-F]{32})$")


def normalize_page_id(value: str) -> str:
    """Accept a bare ID, a dashed UUID, or a Notion URL/slug; return the 32-hex ID.

    "https://app.notion.com/p/My-Page-421aa6dc...956?pvs=204" -> "421aa6dc...956"
    """
    last = value.strip().split("?")[0].split("#")[0].rstrip("/").split("/")[-1]
    match = _HEX_ID.search(last.replace("-", ""))
    return match.group(1).lower() if match else value.strip()


def search_params(query: str, limit: int) -> dict[str, Any]:
    """Build the body for POST /v1/search.

    An empty `query` must be OMITTED, not sent as "": Notion treats "" as a title
    filter that matches nothing. Omitted = "no title filter", so we get everything
    the token can see, newest first.
    """
    params: dict[str, Any] = {"page_size": max(1, min(limit, 50))}
    # Clients (and models) sometimes send a literal `""` meaning "empty".
    # Strip whitespace and wrapping quotes so that still means "no filter".
    cleaned = query.strip().strip("\"'").strip()
    if cleaned:
        params["query"] = cleaned
    else:
        params["sort"] = {"direction": "descending", "timestamp": "last_edited_time"}
    return params
