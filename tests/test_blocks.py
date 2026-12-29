from unittest.mock import AsyncMock

import pytest

from docmost_connect import mcp_server
from docmost_connect.errors import DocmostConnectError
from docmost_connect.page_patch import build_page_patch
from docmost_connect.prosemirror import content_sha256

A = {"type": "paragraph"}
B = {"type": "subpages", "attrs": {"heading": "Test", "hideHeading": False}}
SOURCE = {"type": "doc", "content": [A, B]}


@pytest.mark.parametrize(
    ("edit", "expected"),
    [
        ({"operation": "insert_block", "path": [2], "block": A}, [A, B, A]),
        ({"operation": "delete_block", "path": [1], "confirm": True}, [A]),
        ({"operation": "move_block", "path": [0], "destination": 1}, [B, A]),
    ],
)
def test_structural_patch(edit, expected):
    payload = {"page_id": "p", "expected_content_sha256": content_sha256(SOURCE), "edits": [edit]}
    assert build_page_patch(SOURCE, payload).content["content"] == expected
    assert SOURCE["content"] == [A, B]
    with pytest.raises(DocmostConnectError):
        build_page_patch(SOURCE, {**payload, "expected_content_sha256": "0" * 64})


async def test_diff_and_range(monkeypatch):
    first = {"pageId": "a", "content": SOURCE}
    second = {"pageId": "a", "content": {"type": "doc", "content": [A]}}
    monkeypatch.setattr(
        mcp_server,
        "docmost_get_page_version",
        AsyncMock(side_effect=[first, second, first, {"pageId": "b"}]),
    )
    assert (await mcp_server.docmost_diff_page_versions("v1", "v2"))["changed_indices"] == [1]
    with pytest.raises(ValueError):
        await mcp_server.docmost_diff_page_versions("v1", "v3")
    monkeypatch.setattr(
        mcp_server, "docmost_get_page", AsyncMock(return_value={**first, "content_sha256": "hash"})
    )
    assert (await mcp_server.docmost_get_page_blocks("a", 1))["blocks"] == [B]


@pytest.mark.parametrize(
    "edit",
    [
        {"operation": "delete_block", "path": [0], "confirm": False},
        {"operation": "delete_block", "path": [0]},
        {"operation": "move_block", "path": [0], "destination": 2},
        {"operation": "insert_block", "path": [3], "block": A},
        {"operation": "insert_block", "path": [0], "block": {"type": "text", "text": "x"}},
    ],
)
def test_reject_invalid_structural_edits(edit):
    with pytest.raises((DocmostConnectError, ValueError)):
        build_page_patch(
            SOURCE,
            {"page_id": "p", "expected_content_sha256": content_sha256(SOURCE), "edits": [edit]},
        )
