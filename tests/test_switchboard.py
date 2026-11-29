"""Offline tests. A fake stands in for notion-client's `request(...)`, records
every call, and lets us assert the exact HTTP bodies Notion would receive."""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from mcp import Client
from notion_client.errors import APIResponseError

from notion_switchboard.config import load_workspaces
from notion_switchboard.notion import (
    NotionGateway,
    Switchboard,
    normalize_page_id,
    search_params,
    simplify_property,
    title_of,
    to_notion_properties,
)
from notion_switchboard.server import MAX_WRITE_CHARS, build_server

ID = "421aa6dc94e4814a977ed444649be956"
PARENT = "1111aaaa2222bbbb3333cccc4444dddd"
DB = "5555eeee6666ffff7777000088889999"
DS = "aaaabbbbccccddddeeeeffff00001111"
ROW = "99990000aaaabbbbccccddddeeeeffff"
SCHEMA = {
    "Name": {"type": "title"}, "Status": {"type": "status"}, "Category": {"type": "select"},
    "Tags": {"type": "multi_select"}, "Due": {"type": "date"}, "Done": {"type": "checkbox"},
    "Created": {"type": "created_time"},
}


def not_found() -> APIResponseError:
    return APIResponseError(
        code="object_not_found", message="nope", headers=httpx.Headers(), status=404, raw_body_text="{}"
    )


class FakeRaw:
    """Mimics AsyncClient.request; responses are routed by (method, path)."""

    def __init__(self, workspace: str, offline: bool = False):
        self.workspace = workspace
        self.offline = offline
        self.calls: list[dict[str, Any]] = []

    async def request(self, path: str, method: str, query=None, body=None, **_):
        self.calls.append({"method": method, "path": path, "query": query, "body": body})
        if self.offline:
            raise httpx.ConnectError("no route")
        match method, path:
            case "POST", "search":
                q = (body or {}).get("query", "<all>")
                return {"results": [{"object": "page", "id": ID, "url": f"https://notion.so/{ID}",
                                     "properties": {"Name": {"type": "title", "title": [{"plain_text": f"{self.workspace}: {q}"}]}}}]}
            case "GET", p if p == f"pages/{ID}":
                return {"object": "page", "id": ID, "url": f"https://notion.so/{ID}",
                        "properties": {"title": {"type": "title", "title": [{"plain_text": "Roadmap"}]}}}
            case "GET", p if p == f"pages/{ID}/markdown":
                return {"object": "page_markdown", "id": ID, "markdown": f"# page {ID}\n<unknown id=\"x\"/>",
                        "truncated": False, "unknown_block_ids": ["x"]}
            case "PATCH", p if p.endswith("/markdown"):
                return {"object": "page_markdown", "id": p.split("/")[1], "markdown": "...", "truncated": False}
            case "POST", "pages":
                return {"object": "page", "id": "new-page-id", "url": "https://notion.so/new-page-id"}
            case "GET", p if p == f"pages/{ROW}":
                return {"object": "page", "id": ROW, "parent": {"type": "data_source_id", "data_source_id": DS}}
            case "GET", p if p == f"data_sources/{DS}":
                return {"object": "data_source", "id": DS, "properties": SCHEMA}
            case "GET", p if p == f"data_sources/{DB}":
                raise not_found()
            case "PATCH", p if p.startswith("pages/") and "/" not in p[6:]:
                return {"object": "page", "id": p[6:]}
            case "POST", p if p.endswith("/move"):
                return {"object": "page", "id": p.split("/")[1]}
            case "POST", p if p == f"data_sources/{DB}/query":
                raise not_found()  # a database ID, not a data-source ID
            case "GET", p if p == f"databases/{DB}":
                return {"object": "database", "data_sources": [{"id": DS, "name": "Projects"}]}
            case "POST", p if p == f"data_sources/{DS}/query":
                return {"results": [{"object": "page", "id": "row1", "url": "u",
                                     "properties": {"Name": {"type": "title", "title": [{"plain_text": "Lore"}]},
                                                    "Status": {"type": "status", "status": {"name": "Active"}}}}]}
        raise AssertionError(f"unexpected call {method} {path}")


class Harness:
    def __init__(self, env: dict[str, str], offline: bool = False):
        self.raw: dict[str, FakeRaw] = {}

        def factory(ws):
            self.raw[ws.name] = FakeRaw(ws.name, offline)
            return NotionGateway(self.raw[ws.name])

        self.server = build_server(Switchboard(load_workspaces(env), client_factory=factory))

    def calls(self, ws: str, method: str | None = None) -> list[dict]:
        return [c for c in self.raw[ws].calls if method is None or c["method"] == method]


@pytest.fixture
def h() -> Harness:
    return Harness({"NOTION_TOKEN_PERSONAL": "a", "NOTION_TOKEN_PRODUCT": "b", "NOTION_WRITE_PRODUCT": "1",
                 "NOTION_ALLOW_DESTRUCTIVE_PRODUCT": "1"})


def text(result) -> str:
    return result.content[0].text


# ---- config -----------------------------------------------------------------

def test_load_workspaces_skips_blanks_hides_tokens_and_defaults_read_only():
    ws = load_workspaces({"NOTION_TOKEN_PRODUCT": "tok", "NOTION_TOKEN_EMPTY": " ", "OTHER": "x"})
    assert list(ws) == ["product"]
    assert "tok" not in repr(ws["product"])
    assert ws["product"].writable is False


@pytest.mark.parametrize("flag,expected", [("1", True), ("true", True), ("YES", True), ("0", False), ("", False)])
def test_write_flag(flag, expected):
    ws = load_workspaces({"NOTION_TOKEN_TADKA_METRICS": "t", "NOTION_WRITE_TADKA_METRICS": flag})
    assert ws["tadka_metrics"].writable is expected


# ---- pure helpers -------------------------------------------------------------

@pytest.mark.parametrize("raw", [ID, "421aa6dc-94e4-814a-977e-d444649be956",
                                 f"https://app.notion.com/p/{ID}?pvs=204", f"https://www.notion.so/My-Page-{ID}"])
def test_normalize_page_id(raw):
    assert normalize_page_id(raw) == ID


def test_title_of_data_source():
    assert title_of({"object": "data_source", "title": [{"plain_text": "Recipes"}]}) == "Recipes"


def test_empty_query_is_omitted_not_sent_blank():
    # Regression: query="" returned [] from Notion. Omitting it lists everything.
    assert "query" not in search_params("", 10)
    assert search_params("", 10)["sort"]["timestamp"] == "last_edited_time"
    assert search_params(" roadmap ", 99) == {"page_size": 50, "query": "roadmap"}


def test_literal_quotes_count_as_empty():
    # Regression: the MCP Inspector sent the two characters "" (seen in its protocol log).
    assert "query" not in search_params('""', 10)
    assert search_params('"roadmap"', 10)["query"] == "roadmap"


@pytest.mark.parametrize("prop,expected", [
    ({"type": "status", "status": {"name": "Active"}}, "Active"),
    ({"type": "multi_select", "multi_select": [{"name": "a"}, {"name": "b"}]}, ["a", "b"]),
    ({"type": "number", "number": 3}, 3),
    ({"type": "checkbox", "checkbox": True}, True),
    ({"type": "date", "date": {"start": "2026-12-01", "end": None}}, "2026-12-01"),
    ({"type": "select", "select": None}, None),
    ({"type": "unique_id", "unique_id": {"prefix": "PRJ", "number": 7}}, "PRJ-7"),
    ({"type": "formula", "formula": {"type": "number", "number": 42}}, 42),
])
def test_simplify_property(prop, expected):
    assert simplify_property(prop) == expected


# ---- read tools ---------------------------------------------------------------

@pytest.mark.anyio
async def test_tool_list_and_read_only_annotations(h):
    async with Client(h.server) as c:
        tools = {t.name: t for t in (await c.list_tools()).tools}
    assert set(tools) == {"list_workspaces", "search", "fetch_page", "query_database",
                          "append_to_page", "create_page", "copy_page",
                          "create_database_row", "update_page_properties",
                          "move_page", "archive_page", "replace_page_content"}
    for name in ("list_workspaces", "search", "fetch_page", "query_database"):
        assert tools[name].annotations.read_only_hint is True
    for name in ("append_to_page", "create_page", "copy_page", "create_database_row"):
        assert tools[name].annotations.read_only_hint is False
        assert tools[name].annotations.destructive_hint is False
    for name in ("update_page_properties", "move_page", "archive_page", "replace_page_content"):
        assert tools[name].annotations.destructive_hint is True


@pytest.mark.anyio
async def test_list_workspaces_reports_writability(h):
    async with Client(h.server) as c:
        r = await c.call_tool("list_workspaces", {})
    assert r.structured_content["result"] == [{"name": "personal", "writable": False, "destructive": False},
                                              {"name": "product", "writable": True, "destructive": True}]


@pytest.mark.anyio
async def test_search_routes_to_named_workspace(h):
    async with Client(h.server) as c:
        r = await c.call_tool("search", {"workspace": "Product", "query": "roadmap"})
    assert "product: roadmap" in str(r.structured_content)
    assert "personal" not in h.raw  # the other workspace was never touched


@pytest.mark.anyio
async def test_fetch_page_asks_for_markdown_v2(h):
    async with Client(h.server) as c:
        r = await c.call_tool("fetch_page", {"workspace": "personal", "page_id": f"https://notion.so/x-{ID}"})
    assert f"# page {ID}" in text(r)
    assert h.calls("personal")[0]["query"] == {"markdown_version": "v2"}


@pytest.mark.anyio
async def test_query_database_resolves_database_id_to_data_source(h):
    async with Client(h.server) as c:
        r = await c.call_tool("query_database", {"workspace": "personal", "database_id": DB,
                                                  "filter": {"property": "Status", "status": {"equals": "Active"}}})
    assert not r.is_error, text(r)
    assert r.structured_content["result"] == [{"id": "row1", "title": "Lore", "url": "u",
                                               "properties": {"Name": "Lore", "Status": "Active"}}]
    paths = [c["path"] for c in h.calls("personal")]
    assert paths == [f"data_sources/{DB}/query", f"databases/{DB}", f"data_sources/{DS}/query"]
    assert h.calls("personal")[-1]["body"]["filter"] == {"property": "Status", "status": {"equals": "Active"}}


# ---- write guardrails ------------------------------------------------------------

@pytest.mark.anyio
@pytest.mark.parametrize("tool,args", [
    ("append_to_page", {"workspace": "personal", "page_id": ID, "markdown": "hi"}),
    ("create_page", {"workspace": "personal", "parent_page_id": PARENT, "title": "T"}),
    ("copy_page", {"from_workspace": "product", "page_id": ID, "to_workspace": "personal", "to_parent_page_id": PARENT}),
])
async def test_writes_refused_on_read_only_workspace(h, tool, args):
    async with Client(h.server) as c:
        r = await c.call_tool(tool, args)
    assert r.is_error
    assert "Writes are disabled for workspace 'personal'" in text(r)
    assert "NOTION_WRITE_PERSONAL=1" in text(r)
    assert not [x for x in h.raw.get("personal", FakeRaw("x")).calls if x["method"] in ("POST", "PATCH")]


@pytest.mark.anyio
async def test_oversized_write_refused_before_any_request(h):
    async with Client(h.server) as c:
        r = await c.call_tool("append_to_page", {"workspace": "product", "page_id": ID,
                                                  "markdown": "x" * (MAX_WRITE_CHARS + 1)})
    assert r.is_error and "limit per call" in text(r)
    assert "product" not in h.raw or not h.calls("product")


# ---- write tools -------------------------------------------------------------------

@pytest.mark.anyio
async def test_append_sends_insert_content_v2_and_returns_url(h):
    async with Client(h.server) as c:
        r = await c.call_tool("append_to_page", {"workspace": "product", "page_id": ID, "markdown": "- [ ] ship it"})
    assert not r.is_error, text(r)
    call = h.calls("product", "PATCH")[0]
    assert call["path"] == f"pages/{ID}/markdown"
    assert call["body"] == {"type": "insert_content",
                            "insert_content": {"content": "- [ ] ship it", "position": {"type": "end"}},
                            "markdown_version": "v2"}
    assert r.structured_content["url"] == f"https://www.notion.so/{ID}"


@pytest.mark.anyio
async def test_create_page_body(h):
    async with Client(h.server) as c:
        r = await c.call_tool("create_page", {"workspace": "product", "parent_page_id": PARENT,
                                               "title": " Architecture ", "markdown": "# Overview"})
    assert r.structured_content["url"] == "https://notion.so/new-page-id"
    body = h.calls("product", "POST")[0]["body"]
    assert body["parent"] == {"type": "page_id", "page_id": PARENT}
    assert body["properties"]["title"]["title"][0]["text"]["content"] == "Architecture"
    assert body["markdown"] == "# Overview" and body["markdown_version"] == "v2"


@pytest.mark.anyio
async def test_copy_page_reads_one_workspace_writes_the_other(h):
    async with Client(h.server) as c:
        r = await c.call_tool("copy_page", {"from_workspace": "personal", "page_id": ID,
                                             "to_workspace": "product", "to_parent_page_id": PARENT})
    assert not r.is_error, text(r)
    out = r.structured_content
    assert (out["from_workspace"], out["to_workspace"]) == ("personal", "product")
    assert out["warnings"]  # the fake page had an <unknown> block
    # source workspace: reads only
    assert {c["method"] for c in h.calls("personal")} == {"GET"}
    # target workspace: one create, with the source title and body
    body = h.calls("product", "POST")[0]["body"]
    assert body["properties"]["title"]["title"][0]["text"]["content"] == "Roadmap"
    assert body["markdown"].startswith(f"# page {ID}")


# ---- errors ----------------------------------------------------------------------

@pytest.mark.anyio
async def test_unknown_workspace_is_a_readable_error(h):
    async with Client(h.server) as c:
        r = await c.call_tool("search", {"workspace": "nope", "query": "x"})
    assert r.is_error and "Available: personal, product" in text(r)


@pytest.mark.anyio
async def test_network_failure_is_a_readable_error():
    off = Harness({"NOTION_TOKEN_PRODUCT": "t"}, offline=True)
    async with Client(off.server) as c:
        r = await c.call_tool("search", {"workspace": "product"})
    assert r.is_error and "Couldn't reach Notion" in text(r)


# ---- row, property, move, archive, replace ---------------------------------------------

def test_to_notion_properties_converts_plain_values_by_schema():
    out = to_notion_properties(SCHEMA, {"Name": "Doc", "Status": "Draft", "Category": "Docs",
                                        "Tags": ["a", "b"], "Due": "2026-12-01", "Done": True})
    assert out == {
        "Name": {"title": [{"text": {"content": "Doc"}}]},
        "Status": {"status": {"name": "Draft"}},
        "Category": {"select": {"name": "Docs"}},
        "Tags": {"multi_select": [{"name": "a"}, {"name": "b"}]},
        "Due": {"date": {"start": "2026-12-01"}},
        "Done": {"checkbox": True},
    }
    assert to_notion_properties(SCHEMA, {"Category": None}) == {"Category": {"select": None}}
    raw = {"select": {"name": "X", "color": "red"}}
    assert to_notion_properties(SCHEMA, {"Category": raw}) == {"Category": raw}


@pytest.mark.parametrize("values,message", [({"Nope": 1}, "Unknown property 'Nope'. Available:"),
                                            ({"Created": "x"}, "read-only")])
def test_to_notion_properties_errors(values, message):
    with pytest.raises(ValueError, match=message):
        to_notion_properties(SCHEMA, values)


@pytest.mark.anyio
async def test_create_database_row_resolves_data_source_and_sends_properties(h):
    async with Client(h.server) as c:
        r = await c.call_tool("create_database_row", {
            "workspace": "product", "database_id": DB, "markdown": "# Hello",
            "properties": {"Name": "Setup guide", "Status": "Draft"}})
    assert not r.is_error, text(r)
    assert r.structured_content["url"] == "https://notion.so/new-page-id"
    body = h.calls("product", "POST")[-1]["body"]
    assert body["parent"] == {"type": "data_source_id", "data_source_id": DS}
    assert body["properties"]["Status"] == {"status": {"name": "Draft"}}
    assert body["markdown"] == "# Hello" and body["markdown_version"] == "v2"


@pytest.mark.anyio
async def test_create_database_row_bad_property_sends_nothing(h):
    async with Client(h.server) as c:
        r = await c.call_tool("create_database_row", {"workspace": "product", "database_id": DS,
                                                       "properties": {"Nope": "x"}})
    assert r.is_error and "Unknown property 'Nope'" in text(r)
    assert not h.calls("product", "POST")


@pytest.mark.anyio
async def test_update_page_properties_reads_schema_then_patches(h):
    async with Client(h.server) as c:
        r = await c.call_tool("update_page_properties", {"workspace": "product", "page_id": ROW,
                                                          "properties": {"Status": "Done"}})
    assert not r.is_error, text(r)
    call = h.calls("product", "PATCH")[0]
    assert call["path"] == f"pages/{ROW}"
    assert call["body"] == {"properties": {"Status": {"status": {"name": "Done"}}}}


@pytest.mark.anyio
async def test_update_page_properties_refuses_non_row(h):
    async with Client(h.server) as c:
        r = await c.call_tool("update_page_properties", {"workspace": "product", "page_id": ID,
                                                          "properties": {"Status": "Done"}})
    assert r.is_error and "not a database row" in text(r)
    assert not h.calls("product", "PATCH")


@pytest.mark.anyio
async def test_move_page_to_page_and_to_database(h):
    async with Client(h.server) as c:
        a = await c.call_tool("move_page", {"workspace": "product", "page_id": ID, "new_parent_id": PARENT})
        b = await c.call_tool("move_page", {"workspace": "product", "page_id": ID,
                                             "new_parent_id": DB, "parent_type": "database"})
    assert not a.is_error and not b.is_error, text(a) + text(b)
    moves = [x for x in h.calls("product", "POST") if x["path"].endswith("/move")]
    assert moves[0]["path"] == f"pages/{ID}/move"
    assert moves[0]["body"] == {"parent": {"type": "page_id", "page_id": PARENT}}
    assert moves[1]["body"] == {"parent": {"type": "data_source_id", "data_source_id": DS}}


@pytest.mark.anyio
async def test_archive_page_sends_in_trash(h):
    async with Client(h.server) as c:
        r = await c.call_tool("archive_page", {"workspace": "product", "page_id": ID})
    assert not r.is_error, text(r)
    call = h.calls("product", "PATCH")[0]
    assert (call["path"], call["body"]) == (f"pages/{ID}", {"in_trash": True})


@pytest.mark.anyio
async def test_replace_page_content_body_and_child_page_default(h):
    async with Client(h.server) as c:
        r = await c.call_tool("replace_page_content", {"workspace": "product", "page_id": ID, "markdown": "# New"})
    assert not r.is_error, text(r)
    assert h.calls("product", "PATCH")[0]["body"] == {
        "type": "replace_content",
        "replace_content": {"new_str": "# New", "allow_deleting_content": False},
        "markdown_version": "v2"}


@pytest.mark.anyio
@pytest.mark.parametrize("tool,args", [
    ("move_page", {"page_id": ID, "new_parent_id": PARENT}),
    ("archive_page", {"page_id": ID}),
    ("replace_page_content", {"page_id": ID, "markdown": "x"}),
])
async def test_destructive_tools_need_second_flag(tool, args):
    hh = Harness({"NOTION_TOKEN_PRODUCT": "t", "NOTION_WRITE_PRODUCT": "1"})  # writable, not destructive
    async with Client(hh.server) as c:
        r = await c.call_tool(tool, {"workspace": "product", **args})
    assert r.is_error and "NOTION_ALLOW_DESTRUCTIVE_PRODUCT=1" in text(r)
    assert not hh.calls("product")


@pytest.mark.anyio
async def test_destructive_flag_alone_does_not_enable_writes():
    hh = Harness({"NOTION_TOKEN_PRODUCT": "t", "NOTION_ALLOW_DESTRUCTIVE_PRODUCT": "1"})
    async with Client(hh.server) as c:
        r = await c.call_tool("archive_page", {"workspace": "product", "page_id": ID})
    assert r.is_error and "Writes are disabled" in text(r)


@pytest.mark.anyio
@pytest.mark.parametrize("tool,args", [
    ("create_database_row", {"database_id": DS, "properties": {"Name": "x"}}),
    ("update_page_properties", {"page_id": ROW, "properties": {"Status": "Done"}}),
])
async def test_new_property_writes_refused_on_read_only_workspace(h, tool, args):
    async with Client(h.server) as c:
        r = await c.call_tool(tool, {"workspace": "personal", **args})
    assert r.is_error and "Writes are disabled for workspace 'personal'" in text(r)
    assert "personal" not in h.raw or not h.calls("personal")
