"""Tests run fully offline: a fake Notion client stands in for the real API."""

from __future__ import annotations

import pytest
from mcp import Client

from notion_switchboard.config import load_workspaces
from notion_switchboard.notion import Switchboard, normalize_page_id, search_params, title_of
from notion_switchboard.server import build_server

ID = "421aa6dc94e4814a977ed444649be956"


class FakePages:
    async def retrieve_markdown(self, page_id: str):
        return {"object": "page_markdown", "id": page_id, "markdown": f"# page {page_id}", "truncated": False}


class FakeNotion:
    def __init__(self, workspace: str):
        self.workspace = workspace
        self.pages = FakePages()

    async def search(self, page_size: int, query: str = "<none>", sort=None):
        return {
            "results": [
                {
                    "object": "page",
                    "id": ID,
                    "url": f"https://notion.so/{ID}",
                    "properties": {"Name": {"type": "title", "title": [{"plain_text": f"{self.workspace}: {query}"}]}},
                }
            ]
        }


@pytest.fixture
def server():
    ws = load_workspaces({"NOTION_TOKEN_PERSONAL": "secret-a", "NOTION_TOKEN_PRODUCT": "secret-b"})
    return build_server(Switchboard(ws, client_factory=lambda w: FakeNotion(w.name)))


def test_load_workspaces_skips_blanks_and_hides_tokens():
    ws = load_workspaces({"NOTION_TOKEN_PRODUCT": "tok", "NOTION_TOKEN_EMPTY": " ", "OTHER": "x"})
    assert list(ws) == ["product"]
    assert "tok" not in repr(ws["product"])


@pytest.mark.parametrize(
    "raw",
    [
        ID,
        "421aa6dc-94e4-814a-977e-d444649be956",
        f"https://app.notion.com/p/{ID}?pvs=204",
        f"https://www.notion.so/My-Page-{ID}",
    ],
)
def test_normalize_page_id(raw):
    assert normalize_page_id(raw) == ID


def test_title_of_data_source():
    assert title_of({"object": "data_source", "title": [{"plain_text": "Recipes"}]}) == "Recipes"


@pytest.mark.anyio
async def test_tools_route_to_the_named_workspace(server):
    async with Client(server) as client:
        names = {t.name for t in (await client.list_tools()).tools}
        assert names == {"list_workspaces", "search", "fetch_page"}

        hits = await client.call_tool("search", {"workspace": "Product", "query": "roadmap"})
        assert not hits.is_error
        assert "product: roadmap" in str(hits.structured_content)

        page = await client.call_tool("fetch_page", {"workspace": "personal", "page_id": f"https://notion.so/x-{ID}"})
        assert f"# page {ID}" in page.content[0].text


@pytest.mark.anyio
async def test_unknown_workspace_is_a_readable_error(server):
    async with Client(server) as client:
        result = await client.call_tool("search", {"workspace": "nope", "query": "x"})
        assert result.is_error
        assert "Available: personal, product" in result.content[0].text


@pytest.mark.anyio
async def test_network_failure_is_a_readable_error():
    import httpx

    class Offline(FakeNotion):
        async def search(self, **kwargs):
            raise httpx.ConnectError("no route")

    ws = load_workspaces({"NOTION_TOKEN_PRODUCT": "t"})
    srv = build_server(Switchboard(ws, client_factory=lambda w: Offline(w.name)))
    async with Client(srv) as client:
        result = await client.call_tool("search", {"workspace": "product", "query": "x"})
        assert result.is_error and "Couldn't reach Notion" in result.content[0].text


def test_empty_query_is_omitted_not_sent_blank():
    # Regression: query="" returned [] from Notion. Omitting it lists everything.
    assert "query" not in search_params("", 10)
    assert "query" not in search_params("   ", 10)
    assert search_params("", 10)["sort"]["timestamp"] == "last_edited_time"
    assert search_params(" roadmap ", 99) == {"page_size": 50, "query": "roadmap"}


def test_literal_quotes_count_as_empty():
    # Regression: the MCP Inspector sent the two characters "" (seen in its protocol log).
    assert "query" not in search_params('""', 10)
    assert "query" not in search_params("''", 10)
    assert search_params('"roadmap"', 10)["query"] == "roadmap"


@pytest.mark.anyio
async def test_query_is_optional(server):
    async with Client(server) as client:
        tool = next(t for t in (await client.list_tools()).tools if t.name == "search")
        assert tool.input_schema["required"] == ["workspace"]
        result = await client.call_tool("search", {"workspace": "product"})
        assert not result.is_error
