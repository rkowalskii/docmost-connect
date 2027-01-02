from __future__ import annotations

import base64
from unittest.mock import AsyncMock

import httpx
import pytest
from pydantic import SecretStr

from docmost_connect.config import Settings
from docmost_connect.errors import DocmostConnectError
from docmost_connect.gateway import JsonDocumentBodyLimitMiddleware, create_app
from docmost_connect.prosemirror import content_sha256

TOKEN = "t" * 32
SPACE_ID = "00000000-0000-0000-0000-000000000001"
OTHER_SPACE_ID = "00000000-0000-0000-0000-000000000002"
PARENT_ID = "00000000-0000-0000-0000-000000000010"


def settings() -> Settings:
    return Settings(
        _env_file=None,
        DOCMOST_BASE_URL="https://docmost.test",
        DOCMOST_SERVICE_EMAIL="bot@example.test",
        DOCMOST_SERVICE_PASSWORD=SecretStr("not-a-real-password"),
        GATEWAY_API_TOKEN=SecretStr(TOKEN),
    )


def upstream() -> AsyncMock:
    client = AsyncMock()
    client.close = AsyncMock()
    client.version.return_value = {"currentVersion": "0.98.2"}
    client.current_user.return_value = {
        "user": {
            "id": "user-1",
            "name": "Docmost Bot",
            "email": "bot@example.test",
            "role": "member",
            "workspaceId": "workspace-1",
            "settings": {"private": True},
        },
        "workspace": {
            "id": "workspace-1",
            "name": "Workspace",
            "hostname": "docs",
            "settings": {"private": True},
        },
    }
    client.list_spaces.return_value = {
        "items": [
            {"id": SPACE_ID, "name": "Allowed"},
            {"id": OTHER_SPACE_ID, "name": "Also readable"},
        ],
        "meta": {"hasNextPage": False},
    }
    client.list_workspace_members.return_value = {
        "items": [{"id": "member-1", "email": "member@example.test"}],
        "meta": {"hasNextPage": False},
    }
    client.list_groups.return_value = {
        "items": [{"id": "group-1", "name": "engineers"}],
        "meta": {"hasNextPage": False},
    }
    client.list_space_members.return_value = {
        "items": [{"id": "membership-1", "groupId": "group-1", "role": "writer"}],
        "meta": {"hasNextPage": False},
    }
    client.get_space.return_value = {"id": SPACE_ID, "name": "Allowed"}
    client.list_pages.return_value = {
        "items": [{"id": "page-1", "spaceId": SPACE_ID}],
        "meta": {"hasNextPage": False},
    }
    client.recent_pages.return_value = {
        "items": [{"id": "page-1", "spaceId": SPACE_ID}],
        "meta": {"hasNextPage": False},
    }
    client.get_page_breadcrumbs.return_value = [
        {"id": "root", "title": "Root"},
        {"id": "page-1", "title": "Page"},
    ]
    client.list_comments.return_value = {
        "items": [{"id": "comment-1", "pageId": "page-1"}],
        "meta": {"hasNextPage": False},
    }
    client.create_comment.return_value = {"id": "comment-2", "pageId": "page-1"}
    client.update_comment.return_value = {"id": "comment-1", "pageId": "page-1"}
    client.delete_comment.return_value = None
    client.get_page.return_value = {
        "id": "page-1",
        "title": "Page",
        "spaceId": SPACE_ID,
        "content": "# Page",
    }
    client.create_page.return_value = {"id": "draft-1", "spaceId": SPACE_ID}
    client.update_page.return_value = {"id": "page-1", "spaceId": SPACE_ID}
    client.duplicate_page.return_value = {"id": "copy-1", "spaceId": SPACE_ID}
    client.move_page.return_value = {"id": "page-1", "spaceId": SPACE_ID}
    client.move_page_to_space.return_value = {
        "id": "page-1",
        "spaceId": OTHER_SPACE_ID,
    }
    client.delete_page.return_value = None
    return client


@pytest.mark.asyncio
async def test_gateway_requires_token_and_returns_service_account_spaces() -> None:
    fake = upstream()
    app = create_app(settings=settings(), docmost_client=fake)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        assert (await client.get("/v1/spaces")).status_code == 401
        response = await client.get(
            "/v1/spaces",
            params={"limit": 10, "cursor": "next"},
            headers={"Authorization": f"Bearer {TOKEN}"},
        )
    assert response.status_code == 200
    assert [item["id"] for item in response.json()["data"]["items"]] == [
        SPACE_ID,
        OTHER_SPACE_ID,
    ]
    fake.list_spaces.assert_awaited_once_with(limit=10, cursor="next")


@pytest.mark.asyncio
async def test_gateway_exposes_safe_identity_space_and_navigation_reads() -> None:
    fake = upstream()
    app = create_app(settings=settings(), docmost_client=fake)
    headers = {"Authorization": f"Bearer {TOKEN}"}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        identity = await client.get("/v1/current-user", headers=headers)
        members = await client.get(
            "/v1/workspace-members",
            params={"limit": 50, "cursor": "members-next"},
            headers=headers,
        )
        groups = await client.get("/v1/groups", headers=headers)
        space_members = await client.get(f"/v1/spaces/{SPACE_ID}/members", headers=headers)
        space = await client.get(f"/v1/spaces/{SPACE_ID}", headers=headers)
        pages = await client.get(
            f"/v1/spaces/{SPACE_ID}/pages",
            params={
                "parent_page_id": PARENT_ID,
                "limit": 25,
                "cursor": "children-next",
            },
            headers=headers,
        )
        recent = await client.get(
            "/v1/recent-pages",
            params={"space_id": SPACE_ID, "limit": 15, "cursor": "recent-next"},
            headers=headers,
        )
        breadcrumbs = await client.get("/v1/pages/page-1/breadcrumbs", headers=headers)

    assert identity.status_code == 200
    assert identity.json()["data"] == {
        "user": {
            "id": "user-1",
            "name": "Docmost Bot",
            "email": "bot@example.test",
            "role": "member",
            "workspaceId": "workspace-1",
        },
        "workspace": {
            "id": "workspace-1",
            "name": "Workspace",
            "hostname": "docs",
        },
    }
    assert "settings" not in identity.text
    assert members.json()["data"]["items"][0]["email"] == "member@example.test"
    assert groups.json()["data"]["items"][0]["name"] == "engineers"
    assert space_members.json()["data"]["items"][0]["groupId"] == "group-1"
    assert space.json()["data"]["id"] == SPACE_ID
    assert pages.json()["data"]["items"][0]["id"] == "page-1"
    assert recent.json()["data"]["items"][0]["id"] == "page-1"
    assert breadcrumbs.json()["data"][-1]["id"] == "page-1"
    fake.list_pages.assert_awaited_once_with(
        SPACE_ID, parent_page_id=PARENT_ID, limit=25, cursor="children-next"
    )
    fake.recent_pages.assert_awaited_once_with(space_id=SPACE_ID, limit=15, cursor="recent-next")
    fake.get_page_breadcrumbs.assert_awaited_once_with("page-1")
    fake.list_workspace_members.assert_awaited_once_with(limit=50, cursor="members-next")
    fake.list_groups.assert_awaited_once_with(limit=100, cursor=None)
    fake.list_space_members.assert_awaited_once_with(SPACE_ID, limit=100, cursor=None)


@pytest.mark.asyncio
async def test_page_in_any_service_account_space_is_returned() -> None:
    fake = upstream()
    fake.get_page.return_value["spaceId"] = OTHER_SPACE_ID
    app = create_app(settings=settings(), docmost_client=fake)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get(
            "/v1/pages/page-1/markdown",
            headers={"Authorization": f"Bearer {TOKEN}"},
        )
    assert response.status_code == 200
    assert response.json()["data"]["spaceId"] == OTHER_SPACE_ID


@pytest.mark.asyncio
async def test_upstream_denial_is_returned_without_page_content() -> None:
    fake = upstream()
    fake.get_page.side_effect = DocmostConnectError(
        "DOCMOST_FORBIDDEN", "Forbidden", status_code=403
    )
    app = create_app(settings=settings(), docmost_client=fake)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get(
            "/v1/pages/page-1/markdown",
            headers={"Authorization": f"Bearer {TOKEN}"},
        )
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "DOCMOST_FORBIDDEN"
    assert "# Page" not in response.text


@pytest.mark.asyncio
async def test_search_without_space_uses_native_global_pagination() -> None:
    fake = upstream()
    fake.search.return_value = {
        "items": [
            {"id": "page-1", "spaceId": SPACE_ID},
            {"id": "page-2", "spaceId": OTHER_SPACE_ID},
        ]
    }
    app = create_app(settings=settings(), docmost_client=fake)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get(
            "/v1/search",
            params={"q": "page", "limit": 10, "offset": 40},
            headers={"Authorization": f"Bearer {TOKEN}"},
        )
    assert response.status_code == 200
    assert [item["id"] for item in response.json()["data"]["items"]] == [
        "page-1",
        "page-2",
    ]
    fake.search.assert_awaited_once_with("page", space_id=None, limit=10, offset=40)


@pytest.mark.asyncio
async def test_draft_creation_requires_target_space() -> None:
    fake = upstream()
    app = create_app(settings=settings(), docmost_client=fake)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/drafts",
            headers={"Authorization": f"Bearer {TOKEN}"},
            json={"title": "Draft", "markdown": "Text"},
        )
    assert response.status_code == 422
    fake.create_page.assert_not_awaited()


@pytest.mark.asyncio
async def test_comment_reads_and_writes_use_plain_text_adapter() -> None:
    fake = upstream()
    app = create_app(settings=settings(), docmost_client=fake)
    headers = {"Authorization": f"Bearer {TOKEN}"}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        listed = await client.get(
            "/v1/pages/page-1/comments",
            params={"limit": 25, "cursor": "comments-next"},
            headers=headers,
        )
        created = await client.post(
            "/v1/comments",
            headers=headers,
            json={"page_id": "page-1", "text": "First line\nSecond line"},
        )
        updated = await client.post(
            "/v1/comments/update",
            headers=headers,
            json={"comment_id": "comment-1", "text": "Updated"},
        )
        missing_confirmation = await client.post(
            "/v1/comments/delete",
            headers=headers,
            json={"comment_id": "comment-1"},
        )
        deleted = await client.post(
            "/v1/comments/delete",
            headers=headers,
            json={"comment_id": "comment-1", "confirm": True},
        )

    assert listed.status_code == 200
    assert listed.json()["data"]["items"][0]["id"] == "comment-1"
    fake.list_comments.assert_awaited_once_with("page-1", limit=25, cursor="comments-next")
    assert created.status_code == 200
    fake.create_comment.assert_awaited_once_with(
        page_id="page-1",
        content={
            "type": "doc",
            "content": [
                {"type": "paragraph", "content": [{"type": "text", "text": "First line"}]},
                {"type": "paragraph", "content": [{"type": "text", "text": "Second line"}]},
            ],
        },
        parent_comment_id=None,
    )
    assert updated.status_code == 200
    fake.update_comment.assert_awaited_once_with(
        "comment-1",
        content={
            "type": "doc",
            "content": [{"type": "paragraph", "content": [{"type": "text", "text": "Updated"}]}],
        },
    )
    assert missing_confirmation.status_code == 422
    assert deleted.json()["data"] == {"comment_id": "comment-1", "deleted": True}
    fake.delete_comment.assert_awaited_once_with("comment-1")


@pytest.mark.asyncio
async def test_draft_creation_uses_requested_space_and_parent() -> None:
    fake = upstream()
    app = create_app(settings=settings(), docmost_client=fake)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/drafts",
            headers={"Authorization": f"Bearer {TOKEN}"},
            json={
                "title": "Draft",
                "markdown": "Text",
                "space_id": OTHER_SPACE_ID,
                "parent_page_id": PARENT_ID,
            },
        )
    assert response.status_code == 200
    fake.create_page.assert_awaited_once_with(
        space_id=OTHER_SPACE_ID,
        parent_page_id=PARENT_ID,
        title="Draft",
        markdown="Text",
    )


@pytest.mark.asyncio
async def test_page_duplicate_and_copy_to_space() -> None:
    fake = upstream()
    app = create_app(settings=settings(), docmost_client=fake)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        duplicate = await client.post(
            "/v1/pages/duplicate",
            headers={"Authorization": f"Bearer {TOKEN}"},
            json={"page_id": "page-1"},
        )
        copy = await client.post(
            "/v1/pages/copy-to-space",
            headers={"Authorization": f"Bearer {TOKEN}"},
            json={"page_id": "page-1", "space_id": OTHER_SPACE_ID},
        )
    assert duplicate.status_code == 200
    assert copy.status_code == 200
    assert fake.duplicate_page.await_args_list[0].args == ("page-1",)
    assert fake.duplicate_page.await_args_list[1].args == ("page-1",)
    assert fake.duplicate_page.await_args_list[1].kwargs == {"space_id": OTHER_SPACE_ID}


@pytest.mark.asyncio
async def test_page_move_and_move_to_space() -> None:
    fake = upstream()
    app = create_app(settings=settings(), docmost_client=fake)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        move = await client.post(
            "/v1/pages/move",
            headers={"Authorization": f"Bearer {TOKEN}"},
            json={
                "page_id": "page-1",
                "position": "abcde",
                "parent_page_id": PARENT_ID,
            },
        )
        move_space = await client.post(
            "/v1/pages/move-to-space",
            headers={"Authorization": f"Bearer {TOKEN}"},
            json={"page_id": "page-1", "space_id": OTHER_SPACE_ID},
        )
    assert move.status_code == 200
    assert move_space.status_code == 200
    fake.move_page.assert_awaited_once_with(
        "page-1",
        position="abcde",
        parent_page_id=PARENT_ID,
        move_to_root=False,
    )
    fake.move_page_to_space.assert_awaited_once_with("page-1", space_id=OTHER_SPACE_ID)


@pytest.mark.asyncio
async def test_page_move_rejects_ambiguous_parent_destination() -> None:
    fake = upstream()
    app = create_app(settings=settings(), docmost_client=fake)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/pages/move",
            headers={"Authorization": f"Bearer {TOKEN}"},
            json={
                "page_id": "page-1",
                "position": "abcde",
                "parent_page_id": PARENT_ID,
                "move_to_root": True,
            },
        )
    assert response.status_code == 422
    fake.move_page.assert_not_awaited()


@pytest.mark.asyncio
async def test_page_delete_requires_confirmation_and_moves_to_trash() -> None:
    fake = upstream()
    app = create_app(settings=settings(), docmost_client=fake)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        missing_confirmation = await client.post(
            "/v1/pages/delete",
            headers={"Authorization": f"Bearer {TOKEN}"},
            json={"page_id": "page-1"},
        )
        rejected_confirmation = await client.post(
            "/v1/pages/delete",
            headers={"Authorization": f"Bearer {TOKEN}"},
            json={"page_id": "page-1", "confirm": False},
        )
        confirmed = await client.post(
            "/v1/pages/delete",
            headers={"Authorization": f"Bearer {TOKEN}"},
            json={"page_id": "page-1", "confirm": True},
        )
    assert missing_confirmation.status_code == 422
    assert rejected_confirmation.status_code == 422
    assert confirmed.status_code == 200
    assert confirmed.json()["data"] == {"page_id": "page-1", "trashed": True}
    fake.delete_page.assert_awaited_once_with("page-1")


@pytest.mark.asyncio
async def test_page_update_changes_title_and_appends_markdown() -> None:
    fake = upstream()
    app = create_app(settings=settings(), docmost_client=fake)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/pages/update",
            headers={"Authorization": f"Bearer {TOKEN}"},
            json={
                "page_id": "page-1",
                "title": "New title",
                "markdown": "Additional text",
                "operation": "append",
            },
        )
    assert response.status_code == 200
    assert response.json()["data"]["id"] == "page-1"
    fake.update_page.assert_awaited_once_with(
        "page-1",
        title="New title",
        markdown="Additional text",
        operation="append",
    )


@pytest.mark.asyncio
async def test_page_update_requires_title_or_markdown() -> None:
    fake = upstream()
    app = create_app(settings=settings(), docmost_client=fake)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/pages/update",
            headers={"Authorization": f"Bearer {TOKEN}"},
            json={"page_id": "page-1"},
        )
    assert response.status_code == 422
    fake.update_page.assert_not_awaited()


@pytest.mark.asyncio
async def test_json_page_read_includes_canonical_hash_and_contract_version() -> None:
    fake = upstream()
    document = {"type": "doc", "content": [{"type": "paragraph", "attrs": {"id": "abcdefghijkl"}}]}
    fake.get_page.return_value = {"id": "page-1", "spaceId": SPACE_ID, "content": document}
    app = create_app(settings=settings(), docmost_client=fake)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get(
            "/v1/pages/page-1", headers={"Authorization": f"Bearer {TOKEN}"}
        )
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["document_contract_version"] == "0.98.2"
    assert len(data["content_sha256"]) == 64


@pytest.mark.asyncio
async def test_json_validation_reports_hash_shape_and_missing_ids() -> None:
    fake = upstream()
    app = create_app(settings=settings(), docmost_client=fake)
    document = {"type": "doc", "content": [{"type": "paragraph"}]}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/pages/validate-json",
            headers={"Authorization": f"Bearer {TOKEN}"},
            json={"content": document},
        )
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["content_sha256"] == content_sha256(document)
    assert data["node_count"] == 2
    assert data["missing_id_paths"] == ["content.content[0]"]
    assert data["compatible"] is True
    assert data["compatibility_scope"] == "docmost-0.98.2-gateway-contract"
    assert data["validation_level"] == "structural"
    fake.create_page_json.assert_not_awaited()
    fake.update_page_json.assert_not_awaited()


@pytest.mark.asyncio
async def test_invalid_json_returns_structured_validation_error() -> None:
    fake = upstream()
    app = create_app(settings=settings(), docmost_client=fake)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/pages/validate-json",
            headers={"Authorization": f"Bearer {TOKEN}"},
            json={"content": {"type": "doc", "content": [{"type": "unknown"}]}},
        )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "INVALID_PAGE_JSON"


@pytest.mark.asyncio
async def test_json_create_reads_back_and_reports_assigned_ids() -> None:
    fake = upstream()
    fake.create_page_json.return_value = {"id": "draft-json"}

    async def saved_page(page_id: str, *, format: str, include_content: bool):
        assert page_id == "draft-json"
        content = fake.create_page_json.await_args.kwargs["content"]
        return {"id": page_id, "spaceId": SPACE_ID, "content": content}

    fake.get_page.side_effect = saved_page
    app = create_app(settings=settings(), docmost_client=fake)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/drafts/json",
            headers={"Authorization": f"Bearer {TOKEN}"},
            json={
                "title": "Rich draft",
                "space_id": SPACE_ID,
                "content": {"type": "doc", "content": [{"type": "paragraph"}]},
            },
        )
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["verified"] is True
    assert data["assigned_id_count"] == 1
    assert data["input_content_sha256"] == data["saved_content_sha256"]


@pytest.mark.asyncio
@pytest.mark.parametrize("configured,actual", [
    ("0.98.2", "0.98.0"),
    ("0.98.2", "0.99.0"),
    ("0.99.0", "0.98.2"),
    ("0.99.1", "0.99.1"),
    ("0.99.0", None),
])
async def test_json_routes_reject_a_different_live_docmost_contract(configured, actual):
    fake = upstream()
    fake.version.return_value = {"currentVersion": actual}
    config = settings()
    config.DOCMOST_CONTRACT_VERSION = configured
    app = create_app(settings=config, docmost_client=fake)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/drafts/json",
            headers={"Authorization": f"Bearer {TOKEN}"},
            json={
                "title": "Blocked",
                "space_id": SPACE_ID,
                "content": {"type": "doc", "content": [{"type": "paragraph"}]},
            },
        )
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "DOCMOST_CONTRACT_CHANGED"
    fake.create_page_json.assert_not_awaited()


@pytest.mark.asyncio
async def test_json_body_limit_rejects_before_deserialization() -> None:
    fake = upstream()
    app = create_app(settings=settings(), docmost_client=fake)
    maximum = JsonDocumentBodyLimitMiddleware(app).max_body_bytes
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/pages/validate-json",
            headers={
                "Authorization": f"Bearer {TOKEN}",
                "Content-Length": str(maximum + 1),
                "Content-Type": "application/json",
            },
            content=b"{}",
        )
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "JSON_DOCUMENT_TOO_LARGE"
    fake.version.assert_not_awaited()


@pytest.mark.asyncio
async def test_json_body_limit_rejects_chunked_input() -> None:
    inner_called = False

    async def inner(scope, receive, send):
        nonlocal inner_called
        inner_called = True

    middleware = JsonDocumentBodyLimitMiddleware(inner)
    middleware.max_body_bytes = 4
    messages = [
        {"type": "http.request", "body": b"123", "more_body": True},
        {"type": "http.request", "body": b"45", "more_body": False},
    ]
    sent: list[dict[str, object]] = []

    async def receive():
        return messages.pop(0)

    async def send(message):
        sent.append(message)

    await middleware(
        {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": "/v1/pages/validate-json",
            "raw_path": b"/v1/pages/validate-json",
            "query_string": b"",
            "headers": [],
            "client": ("test", 1),
            "server": ("test", 80),
        },
        receive,
        send,
    )
    assert inner_called is False
    assert sent[0]["status"] == 413


@pytest.mark.asyncio
async def test_json_update_rejects_stale_hash_without_upstream_write() -> None:
    fake = upstream()
    fake.get_page.return_value = {
        "id": "page-1",
        "spaceId": SPACE_ID,
        "updatedAt": "2026-09-02T00:00:00Z",
        "content": {
            "type": "doc",
            "content": [{"type": "paragraph", "attrs": {"id": "abcdefghijkl"}}],
        },
    }
    app = create_app(settings=settings(), docmost_client=fake)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/pages/update-json",
            headers={"Authorization": f"Bearer {TOKEN}"},
            json={
                "page_id": "page-1",
                "content": fake.get_page.return_value["content"],
                "expected_content_sha256": "0" * 64,
            },
        )
    assert response.status_code == 409
    error = response.json()["error"]
    assert error["code"] == "PAGE_CONTENT_CONFLICT"
    assert error["details"]["updated_at"] == "2026-09-02T00:00:00Z"
    assert len(error["details"]["actual_content_sha256"]) == 64
    fake.update_page_json.assert_not_awaited()


@pytest.mark.asyncio
async def test_json_update_reads_back_and_reports_verification() -> None:
    fake = upstream()
    original = {"type": "doc", "content": [{"type": "paragraph", "attrs": {"id": "abcdefghijkl"}}]}
    saved = {"type": "doc", "content": [{"type": "paragraph", "attrs": {"id": "zzzzzzzzzzzz"}}]}
    fake.get_page.side_effect = [
        {"id": "page-1", "spaceId": SPACE_ID, "content": original},
        {"id": "page-1", "spaceId": SPACE_ID, "content": saved},
    ]
    app = create_app(settings=settings(), docmost_client=fake)
    from docmost_connect.prosemirror import content_sha256

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/pages/update-json",
            headers={"Authorization": f"Bearer {TOKEN}"},
            json={
                "page_id": "page-1",
                "content": original,
                "expected_content_sha256": content_sha256(original),
            },
        )
    assert response.status_code == 200
    assert response.json()["data"]["verified"] is False
    fake.update_page_json.assert_awaited_once()


@pytest.mark.asyncio
async def test_upload_image_validates_and_returns_canonical_markdown() -> None:
    fake = upstream()
    fake.upload_image.return_value = {"id": "file-1", "fileName": "stored image.png"}
    app = create_app(settings=settings(), docmost_client=fake)
    png = b"\x89PNG\r\n\x1a\nexample"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/images/upload",
            headers={"Authorization": f"Bearer {TOKEN}"},
            json={
                "page_id": "page-1",
                "file_name": "Scheme 1.png",
                "mime_type": "image/png",
                "content_base64": base64.b64encode(png).decode("ascii"),
                "alt_text": "Scheme [v1]",
            },
        )

    assert response.status_code == 200
    assert response.json()["data"] == {
        "attachment": {"id": "file-1", "fileName": "stored image.png"},
        "markdown": "![Scheme \\[v1\\]](/api/files/file-1/stored%20image.png)",
    }
    fake.upload_image.assert_awaited_once_with(
        page_id="page-1",
        file_name="Scheme 1.png",
        mime_type="image/png",
        content=png,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("payload", "code"),
    [
        (
            {
                "file_name": "image.png",
                "mime_type": "image/png",
                "content_base64": "not valid base64!",
            },
            "IMAGE_INVALID_BASE64",
        ),
        (
            {
                "file_name": "image.jpg",
                "mime_type": "image/jpeg",
                "content_base64": base64.b64encode(b"\x89PNG\r\n\x1a\n").decode("ascii"),
            },
            "IMAGE_CONTRACT_MISMATCH",
        ),
        (
            {
                "file_name": "../image.png",
                "mime_type": "image/png",
                "content_base64": base64.b64encode(b"\x89PNG\r\n\x1a\n").decode("ascii"),
            },
            "IMAGE_CONTRACT_MISMATCH",
        ),
    ],
)
async def test_upload_image_rejects_invalid_content_contract(
    payload: dict[str, str], code: str
) -> None:
    fake = upstream()
    app = create_app(settings=settings(), docmost_client=fake)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/images/upload",
            headers={"Authorization": f"Bearer {TOKEN}"},
            json={"page_id": "page-1", "alt_text": "", **payload},
        )
    assert response.status_code in {400, 422}
    assert response.json()["error"]["code"] == code
    fake.upload_image.assert_not_awaited()


@pytest.mark.asyncio
async def test_upload_image_rejects_payload_larger_than_configured_limit() -> None:
    fake = upstream()
    small_limit_settings = settings().model_copy(update={"DOCMOST_MAX_UPLOAD_BYTES": 8})
    app = create_app(settings=small_limit_settings, docmost_client=fake)
    png = b"\x89PNG\r\n\x1a\nexample"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/images/upload",
            headers={"Authorization": f"Bearer {TOKEN}"},
            json={
                "page_id": "page-1",
                "file_name": "image.png",
                "mime_type": "image/png",
                "content_base64": base64.b64encode(png).decode("ascii"),
            },
        )
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "IMAGE_TOO_LARGE"
    fake.upload_image.assert_not_awaited()


@pytest.mark.parametrize(
    ("name", "params", "path", "expected"),
    [
        ("list_page_history", {"page_id": "p"}, "pages/history", {"pageId": "p", "limit": 25}),
        ("get_page_version", {"history_id": "v"}, "pages/history/info", {"historyId": "v"}),
        (
            "list_backlinks",
            {"page_id": "p"},
            "pages/backlinks",
            {"pageId": "p", "direction": "incoming", "limit": 25},
        ),
        ("list_page_labels", {"page_id": "p"}, "pages/labels", {"pageId": "p", "limit": 25}),
        (
            "list_labels",
            {"cursor": "next"},
            "labels",
            {"type": "page", "limit": 25, "cursor": "next"},
        ),
        ("list_trash", {"space_id": "s"}, "pages/trash", {"spaceId": "s", "limit": 25}),
        ("restore_page", {"page_id": "p", "confirm": True}, "pages/restore", {"pageId": "p"}),
        (
            "resolve_comment",
            {"comment_id": "c", "resolved": False},
            "comments/resolve",
            {"commentId": "c", "resolved": False},
        ),
        (
            "add_page_labels",
            {"page_id": "p", "names": ["docs"]},
            "pages/labels/add",
            {"pageId": "p", "names": ["docs"]},
        ),
        (
            "remove_page_label",
            {"page_id": "p", "label_id": "l", "confirm": True},
            "pages/labels/remove",
            {"pageId": "p", "labelId": "l"},
        ),
    ],
)
async def test_extension_routes(name, params, path, expected):
    fake = upstream()
    fake.request.return_value = {"id": "result"}
    app = create_app(settings=settings(), docmost_client=fake)
    url = "/v1/tools/" + name
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        assert (await client.post(url, json=params)).status_code in (401, 403)
        client.headers["Authorization"] = f"Bearer {TOKEN}"
        if "confirm" in params:
            assert (await client.post(url, json={**params, "confirm": False})).status_code == 422
        assert (await client.post(url, json={**params, "unexpected": True})).status_code == 422
        response = await client.post(url, json=params)
        assert response.json()["data"] == {"id": "result"}
    fake.request.assert_awaited_once_with("POST", "/api/" + path, json=expected)


async def test_readiness_catches_stale_validator_even_if_env_matches_server():
    fake = upstream()
    fake.version.return_value = {"currentVersion": "0.99.1"}
    config = settings()
    config.DOCMOST_CONTRACT_VERSION = "0.99.1"
    app = create_app(settings=config, docmost_client=fake)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
        headers={"Authorization": f"Bearer {TOKEN}"},
    ) as client:
        assert (await client.get("/health/ready")).status_code == 503
        result = await client.post("/v1/tools/check_compatibility")
        assert result.json()["data"] == {
            "compatible": False,
            "actual": "0.99.1",
            "configured": "0.99.1",
            "expected": None,
        }


@pytest.mark.parametrize("node", ["htmlBlock", "cloudFile", "cloudFolder"])
async def test_new_editor_nodes_are_readable_but_protected_from_loss(node):
    fake = upstream()
    fake.version.return_value = {"currentVersion": "0.99.0"}
    config = settings()
    config.DOCMOST_CONTRACT_VERSION = "0.99.0"
    app = create_app(settings=config, docmost_client=fake)
    paragraph = {"type": "paragraph"}
    source = {"type": "doc", "content": [{"type": node}, paragraph]}
    fake.get_page.return_value = {"id": "page-1", "spaceId": SPACE_ID, "content": source}
    replacement = {"type": "doc", "content": [paragraph]}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
        headers={"Authorization": f"Bearer {TOKEN}"},
    ) as client:
        read = await client.get("/v1/pages/page-1")
        page = read.json()["data"]
        assert page["content"] == source
        assert page["document_contract_version"] == "0.99.0"
        valid = await client.post("/v1/pages/validate-json", json={"content": replacement})
        assert valid.json()["data"]["compatibility_scope"] == "docmost-0.99.0-gateway-contract"
        invalid = await client.post("/v1/pages/validate-json", json={"content": source})
        assert invalid.status_code == 422
        base = {"page_id": "page-1", "expected_content_sha256": page["content_sha256"]}
        update = await client.post(
            "/v1/pages/update-json", json={**base, "content": replacement}
        )
        assert update.status_code == 422
        edit = {"operation": "delete_block", "path": [0], "confirm": True}
        patch = await client.post("/v1/pages/patch", json={**base, "edits": [edit]})
        assert patch.status_code == 422
        assert patch.json()["error"]["code"] == "INVALID_PAGE_PATCH"
    fake.update_page_json.assert_not_awaited()
