from __future__ import annotations

import json

import httpx
import pytest
from pydantic import SecretStr

from docmost_connect.config import McpSettings
from docmost_connect.errors import DocmostConnectError
from docmost_connect.gateway_client import GatewayClient


def settings() -> McpSettings:
    return McpSettings(
        _env_file=None,
        GATEWAY_API_TOKEN=SecretStr("g" * 32),
        DOCMOST_GATEWAY_URL="http://gateway.test",
    )


@pytest.mark.asyncio
async def test_gateway_client_maps_paginated_navigation_requests() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"ok": True, "data": {"items": []}})

    client = GatewayClient(settings(), transport=httpx.MockTransport(handler))
    try:
        await client.get_current_user()
        await client.list_workspace_members(100, "members-next")
        await client.list_groups(100, "groups-next")
        await client.list_space_members("space-1", 100, "members-next")
        await client.list_spaces(10, "spaces-next")
        await client.get_space("space-1")
        await client.list_pages("space-1", "parent-1", 25, "pages-next")
        await client.list_recent_pages("space-1", 15, "recent-next")
        await client.search_pages("query", "space-1", 30, 60)
        await client.get_page_breadcrumbs("page-1")
        await client.list_comments("page-1", 20, "comments-next")
    finally:
        await client.close()

    assert [(request.url.path, dict(request.url.params)) for request in requests] == [
        ("/v1/current-user", {}),
        ("/v1/workspace-members", {"limit": "100", "cursor": "members-next"}),
        ("/v1/groups", {"limit": "100", "cursor": "groups-next"}),
        ("/v1/spaces/space-1/members", {"limit": "100", "cursor": "members-next"}),
        ("/v1/spaces", {"limit": "10", "cursor": "spaces-next"}),
        ("/v1/spaces/space-1", {}),
        (
            "/v1/spaces/space-1/pages",
            {
                "limit": "25",
                "parent_page_id": "parent-1",
                "cursor": "pages-next",
            },
        ),
        (
            "/v1/recent-pages",
            {"limit": "15", "space_id": "space-1", "cursor": "recent-next"},
        ),
        (
            "/v1/search",
            {"q": "query", "limit": "30", "offset": "60", "space_id": "space-1"},
        ),
        ("/v1/pages/page-1/breadcrumbs", {}),
        ("/v1/pages/page-1/comments", {"limit": "20", "cursor": "comments-next"}),
    ]


@pytest.mark.asyncio
async def test_gateway_client_maps_write_requests() -> None:
    requests: list[tuple[str, dict[str, object]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append((request.url.path, json.loads(request.content)))
        return httpx.Response(200, json={"ok": True, "data": {}})

    client = GatewayClient(settings(), transport=httpx.MockTransport(handler))
    try:
        await client.create_draft("Draft", "Text", "space-1", "parent-1")
        await client.validate_page_json({"type": "doc", "content": [{"type": "paragraph"}]})
        await client.create_draft_json(
            "JSON draft", {"type": "doc", "content": [{"type": "paragraph"}]}, "space-1", None
        )
        await client.upload_image("page-1", "image.png", "image/png", "cG5n", "Image")
        await client.update_page("page-1", "New title", "Text", "replace")
        await client.update_page_json(
            "page-1", {"type": "doc", "content": [{"type": "paragraph"}]}, "a" * 64
        )
        await client.duplicate_page("page-1")
        await client.copy_page_to_space("page-1", "space-2")
        await client.move_page("page-1", "abcde", "parent-2", False)
        await client.move_page_to_space("page-1", "space-2")
        await client.delete_page("page-1")
        await client.create_comment("page-1", "Comment", "comment-1")
        await client.update_comment("comment-1", "Updated")
        await client.delete_comment("comment-1")
    finally:
        await client.close()

    assert requests == [
        (
            "/v1/drafts",
            {
                "title": "Draft",
                "markdown": "Text",
                "space_id": "space-1",
                "parent_page_id": "parent-1",
            },
        ),
        (
            "/v1/pages/validate-json",
            {"content": {"type": "doc", "content": [{"type": "paragraph"}]}},
        ),
        (
            "/v1/drafts/json",
            {
                "title": "JSON draft",
                "content": {"type": "doc", "content": [{"type": "paragraph"}]},
                "space_id": "space-1",
                "parent_page_id": None,
            },
        ),
        (
            "/v1/images/upload",
            {
                "page_id": "page-1",
                "file_name": "image.png",
                "mime_type": "image/png",
                "content_base64": "cG5n",
                "alt_text": "Image",
            },
        ),
        (
            "/v1/pages/update",
            {
                "page_id": "page-1",
                "title": "New title",
                "markdown": "Text",
                "operation": "replace",
            },
        ),
        (
            "/v1/pages/update-json",
            {
                "page_id": "page-1",
                "content": {"type": "doc", "content": [{"type": "paragraph"}]},
                "expected_content_sha256": "a" * 64,
            },
        ),
        ("/v1/pages/duplicate", {"page_id": "page-1"}),
        (
            "/v1/pages/copy-to-space",
            {"page_id": "page-1", "space_id": "space-2"},
        ),
        (
            "/v1/pages/move",
            {
                "page_id": "page-1",
                "position": "abcde",
                "parent_page_id": "parent-2",
                "move_to_root": False,
            },
        ),
        (
            "/v1/pages/move-to-space",
            {"page_id": "page-1", "space_id": "space-2"},
        ),
        ("/v1/pages/delete", {"page_id": "page-1", "confirm": True}),
        (
            "/v1/comments",
            {"page_id": "page-1", "text": "Comment", "parent_comment_id": "comment-1"},
        ),
        ("/v1/comments/update", {"comment_id": "comment-1", "text": "Updated"}),
        ("/v1/comments/delete", {"comment_id": "comment-1", "confirm": True}),
    ]


@pytest.mark.asyncio
async def test_gateway_client_preserves_conflict_details_for_mcp() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            409,
            json={
                "ok": False,
                "error": {
                    "code": "PAGE_CONTENT_CONFLICT",
                    "message": "stale",
                    "retryable": False,
                    "details": {
                        "actual_content_sha256": "b" * 64,
                        "updated_at": "2026-09-02T00:00:00Z",
                    },
                },
            },
        )

    client = GatewayClient(settings(), transport=httpx.MockTransport(handler))
    try:
        with pytest.raises(DocmostConnectError) as caught:
            await client.update_page_json(
                "page-1", {"type": "doc", "content": [{"type": "paragraph"}]}, "a" * 64
            )
    finally:
        await client.close()

    assert caught.value.code == "PAGE_CONTENT_CONFLICT"
    assert caught.value.details["actual_content_sha256"] == "b" * 64
    assert "updated_at" in str(caught.value)
