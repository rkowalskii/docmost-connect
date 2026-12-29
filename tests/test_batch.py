from unittest.mock import AsyncMock, call

import pytest
from pydantic import ValidationError

from docmost_connect import batch, mcp_server
from docmost_connect.errors import DocmostConnectError
from docmost_connect.prosemirror import content_sha256

DOC = {
    "type": "doc",
    "content": [
        {"type": "heading", "attrs": {"level": 1}, "content": [{"type": "text", "text": "Title"}]},
        {"type": "paragraph"},
    ],
}
HASH = content_sha256(DOC)
EDIT = {"operation": "delete_block", "path": [0], "confirm": True}


@pytest.fixture
def client(monkeypatch):
    gateway = AsyncMock()
    monkeypatch.setattr(mcp_server, "_client", lambda: gateway)
    gateway.get_page.return_value = {
        "id": "p",
        "title": "Title",
        "content": DOC,
        "content_sha256": HASH,
        "document_contract_version": "0.98.2",
        "spaceId": "s",
        "parentPageId": None,
    }
    return gateway


async def test_combined_read_and_close(client):
    page = client.get_page.return_value
    client.get_page.side_effect = [page, dict(page, content="# Title")]
    client.get_page_breadcrumbs.return_value = [{"id": "p"}]
    result = await mcp_server.docmost_get_pages_batch(["p"], True, True)
    row = result["items"][0]
    assert row["markdown"] == "# Title"
    assert row["breadcrumbs"] == [{"id": "p"}]
    assert row["content_sha256"] == HASH
    assert row["content"] == DOC
    client.close.assert_awaited_once()


async def test_invalid_batch_never_writes(client):
    item = batch.Labels(page_id="p", names=["tag"])
    with pytest.raises(ValueError):
        await mcp_server.docmost_set_labels_batch([item, item], dry_run=False)
    with pytest.raises(ValueError):
        await mcp_server.docmost_get_pages_batch([str(i) for i in range(26)])
    with pytest.raises(ValidationError):
        batch.Change(page_id="p", edits=[EDIT], content=DOC, expected_content_sha256=HASH)
    client.extension.assert_not_awaited()
    client.get_page.assert_not_awaited()


async def test_preview_conflict_and_partial_write(client):
    changes = [
        batch.Change(page_id="p", edits=[EDIT], expected_content_sha256=HASH),
        batch.Change(page_id="q", content=DOC, expected_content_sha256="0" * 64),
    ]
    preview = await mcp_server.docmost_patch_pages_batch(changes)
    assert preview["items"][0]["preview_content_sha256"] != HASH
    assert preview["items"][1]["code"] == "PAGE_CONTENT_CONFLICT"
    client.patch_page.assert_not_awaited()
    client.update_page_json.assert_not_awaited()
    client.patch_page.return_value = {
        "verified": False,
        "previous_content_sha256": HASH,
        "content_sha256": "a" * 64,
        "expected_content_sha256": "b" * 64,
    }
    client.update_page_json.side_effect = DocmostConnectError("PAGE_CONTENT_CONFLICT", "stale")
    result = await mcp_server.docmost_patch_pages_batch(changes, dry_run=False)
    assert result["attention"] == 2
    assert result["items"][0]["status"] == "unverified"
    assert result["items"][1]["code"] == "PAGE_CONTENT_CONFLICT"
    client.patch_page.assert_awaited_once_with("p", HASH, [EDIT])
    client.update_page_json.assert_awaited_once_with("q", DOC, "0" * 64)


async def test_validate_keeps_results_after_denial(client):
    client.validate_page_json.side_effect = [
        DocmostConnectError("DENIED", "private"),
        {"content_sha256": HASH},
    ]
    result = await mcp_server.docmost_validate_pages_batch(
        [batch.Document(page_id=k, content=DOC) for k in ("a", "b")]
    )
    assert result["items"][0] == {"page_id": "a", "status": "error", "code": "DENIED"}
    assert result["items"][1]["content_sha256"] == HASH
    assert result["attention"] == 1


async def test_labels_follow_cursor_verify_and_skip_replay(client):
    first = {"items": [{"name": "old"}], "meta": {"nextCursor": "next"}}
    last = {"items": [{"name": "keep"}]}
    saved = {"items": [{"name": n} for n in ("old", "keep", "new")]}
    client.extension.side_effect = [first, last, first, last, {}, saved, saved]
    items = [batch.Labels(page_id="p", names=["Keep", "new", "NEW"])]
    preview = await mcp_server.docmost_set_labels_batch(items)
    assert preview["items"][0]["add"] == ["new"]
    for status in ("saved", "unchanged"):
        result = await mcp_server.docmost_set_labels_batch(items, dry_run=False)
        assert result["items"][0]["status"] == status
    writes = [c for c in client.extension.await_args_list if c.args[0] == "add_page_labels"]
    assert writes == [call("add_page_labels", {"page_id": "p", "names": ["new"]})]


async def test_tree_and_audit(client):
    root = {"id": "p", "parentPageId": None, "title": "Title", "spaceId": "s", "hasChildren": True}
    child = dict(root, id="c", parentPageId="p", title="Child", hasChildren=False)
    pages = [{"items": [root]}, {"items": [child]}]
    client.list_pages.side_effect = pages * 3
    tree = await mcp_server.docmost_get_space_tree("s")
    assert tree["items"][1]["path"] == ["Title", "Child"]
    assert not tree["truncated"]
    report = await mcp_server.docmost_audit_space("s", limit=1)
    assert report["truncated"] and report["items"][0]["duplicate_title"]
    client.get_page.assert_awaited_once_with("p", markdown=False)
    client.list_pages.side_effect = [{"items": [root]}, {"items": [root]}]
    with pytest.raises(ValueError, match="Inconsistent"):
        await mcp_server.docmost_get_space_tree("s")


async def test_audit_missing_child_links_and_pagination(client):
    root = {"id": "p", "parentPageId": None, "title": "Title", "spaceId": "s", "hasChildren": True}
    child = dict(root, id="c", parentPageId="p", title="Child", hasChildren=False)
    sibling = dict(child, id="other", title="Other")
    client.list_pages.side_effect = [
        {"items": [root]},
        {"items": [child], "upstream_meta": {"nextCursor": "next"}},
        {"items": [sibling]},
    ]
    page = client.get_page.return_value
    linked = {
        "type": "text",
        "text": "Other",
        "marks": [{"type": "link", "attrs": {"href": "/s/test/p/other#intro"}}],
    }
    client.get_page.side_effect = [
        dict(page, content={"content": [{"type": "paragraph", "content": [linked]}]}),
        dict(page, id="c", parentPageId="p"),
        DocmostConnectError("DENIED", "private"),
    ]
    report = await mcp_server.docmost_audit_space("s")
    assert report["attention"] == 1
    assert report["items"][0]["children_without_direct_link"] == ["c"]
    client.list_pages.assert_awaited_with("s", "p", 100, "next")


async def test_nested_subpages(client):
    client.list_pages.return_value = {
        "items": [
            {
                "id": "p",
                "title": "Title",
                "spaceId": "s",
                "parentPageId": None,
                "hasChildren": False,
            }
        ]
    }
    client.get_page.return_value["content"] = {
        "content": [{"type": "callout", "content": [{"type": "subpages"}]}]
    }
    result = await mcp_server.docmost_audit_space("s")
    assert result["items"][0]["subpages"] is True


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("/s/test/p/child?q=1#heading", "child"),
        ("https://wiki.example.org/s/test/p/child/", "child"),
        ("https://external.example.org/s/test/p/child", None),
        ("https://external.example.org/child", None),
        ("//external.example.org/s/test/p/child", None),
        ("/other/child", None),
    ],
)
def test_link_scope(url, expected):
    assert batch.page_destination(url, ("https", "wiki.example.org")) == expected
