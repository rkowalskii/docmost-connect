from __future__ import annotations

import asyncio
import json

import httpx
import pytest
from pydantic import SecretStr

from docmost_connect.config import Settings
from docmost_connect.docmost_client import DocmostClient
from docmost_connect.errors import DocmostConnectError


def settings() -> Settings:
    return Settings(
        _env_file=None,
        DOCMOST_BASE_URL="https://docmost.test",
        DOCMOST_SERVICE_EMAIL="bot@example.test",
        DOCMOST_SERVICE_PASSWORD=SecretStr("not-a-real-password"),
        GATEWAY_API_TOKEN=SecretStr("g" * 32),
    )


@pytest.mark.asyncio
async def test_login_cookie_and_read_request() -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.path == "/api/auth/login":
            body = json.loads(request.content)
            assert body["email"] == "bot@example.test"
            return httpx.Response(
                200,
                headers={"set-cookie": "authToken=session-value; Path=/; Secure; HttpOnly"},
                json={"success": True, "data": None},
            )
        assert request.headers["cookie"] == "authToken=session-value"
        return httpx.Response(200, json={"success": True, "data": {"items": []}})

    client = DocmostClient(settings(), transport=httpx.MockTransport(handler))
    try:
        assert await client.list_spaces() == {"items": []}
        await client.list_workspace_members()
        await client.list_groups()
        await client.list_space_members("space-1")
        assert calls == [
            "/api/auth/login",
            "/api/spaces",
            "/api/workspace/members",
            "/api/groups",
            "/api/spaces/members",
        ]
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_read_request_reauthenticates_once_after_401() -> None:
    logins = 0
    reads = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal logins, reads
        if request.url.path == "/api/auth/login":
            logins += 1
            return httpx.Response(
                200,
                headers={"set-cookie": f"authToken=s{logins}; Path=/; Secure; HttpOnly"},
                json={"success": True, "data": None},
            )
        reads += 1
        if reads == 1:
            return httpx.Response(401, json={"message": "unauthorized"})
        return httpx.Response(200, json={"success": True, "data": {"items": []}})

    client = DocmostClient(settings(), transport=httpx.MockTransport(handler))
    try:
        await client.list_spaces()
        assert logins == 2
        assert reads == 2
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_write_request_is_not_retried_after_401() -> None:
    creates = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal creates
        if request.url.path == "/api/auth/login":
            return httpx.Response(
                200,
                headers={"set-cookie": "authToken=s1; Path=/; Secure; HttpOnly"},
                json={"success": True, "data": None},
            )
        creates += 1
        return httpx.Response(401, json={"message": "unauthorized"})

    client = DocmostClient(settings(), transport=httpx.MockTransport(handler))
    try:
        with pytest.raises(DocmostConnectError):
            await client.create_page(
                space_id="space",
                parent_page_id="parent",
                title="Draft",
                markdown="Text",
            )
        assert creates == 1
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_duplicate_copy_and_move_requests_follow_pinned_contract() -> None:
    requests: list[tuple[str, dict[str, object]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/auth/login":
            return httpx.Response(
                200,
                headers={"set-cookie": "authToken=s1; Path=/; Secure; HttpOnly"},
                json={"success": True, "data": None},
            )
        requests.append((request.url.path, json.loads(request.content)))
        return httpx.Response(200, json={"success": True, "data": None})

    client = DocmostClient(settings(), transport=httpx.MockTransport(handler))
    try:
        await client.duplicate_page("page-1")
        await client.duplicate_page("page-1", space_id="space-2")
        await client.move_page("page-1", position="abcde")
        await client.move_page(
            "page-1", position="fghij", parent_page_id="parent-2"
        )
        await client.move_page("page-1", position="klmno", move_to_root=True)
        await client.move_page_to_space("page-1", space_id="space-2")
        await client.delete_page("page-1")
    finally:
        await client.close()

    assert requests == [
        ("/api/pages/duplicate", {"pageId": "page-1"}),
        ("/api/pages/duplicate", {"pageId": "page-1", "spaceId": "space-2"}),
        ("/api/pages/move", {"pageId": "page-1", "position": "abcde"}),
        (
            "/api/pages/move",
            {"pageId": "page-1", "position": "fghij", "parentPageId": "parent-2"},
        ),
        (
            "/api/pages/move",
            {"pageId": "page-1", "position": "klmno", "parentPageId": None},
        ),
        ("/api/pages/move-to-space", {"pageId": "page-1", "spaceId": "space-2"}),
        (
            "/api/pages/delete",
            {"pageId": "page-1", "permanentlyDelete": False},
        ),
    ]


@pytest.mark.asyncio
async def test_page_structure_writes_are_not_retried_after_401() -> None:
    writes = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal writes
        if request.url.path == "/api/auth/login":
            return httpx.Response(
                200,
                headers={"set-cookie": "authToken=s1; Path=/; Secure; HttpOnly"},
                json={"success": True, "data": None},
            )
        writes += 1
        return httpx.Response(401, json={"message": "unauthorized"})

    client = DocmostClient(settings(), transport=httpx.MockTransport(handler))
    try:
        with pytest.raises(DocmostConnectError):
            await client.duplicate_page("page-1")
        with pytest.raises(DocmostConnectError):
            await client.duplicate_page("page-1", space_id="space-2")
        with pytest.raises(DocmostConnectError):
            await client.move_page("page-1", position="abcde")
        with pytest.raises(DocmostConnectError):
            await client.move_page_to_space("page-1", space_id="space-2")
    finally:
        await client.close()

    assert writes == 4


@pytest.mark.asyncio
async def test_update_page_supports_title_only_and_markdown_operations() -> None:
    requests: list[tuple[str, dict[str, object]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/auth/login":
            return httpx.Response(
                200,
                headers={"set-cookie": "authToken=s1; Path=/; Secure; HttpOnly"},
                json={"success": True, "data": None},
            )
        requests.append((request.url.path, json.loads(request.content)))
        return httpx.Response(200, json={"success": True, "data": {"id": "page-1"}})

    client = DocmostClient(settings(), transport=httpx.MockTransport(handler))
    try:
        await client.update_page("page-1", title="New title")
        await client.update_page(
            "page-1",
            title="Another title",
            markdown="Additional text",
            operation="append",
        )
    finally:
        await client.close()

    assert requests == [
        ("/api/pages/update", {"pageId": "page-1", "title": "New title"}),
        (
            "/api/pages/update",
            {
                "pageId": "page-1",
                "title": "Another title",
                "content": "Additional text",
                "format": "markdown",
                "operation": "append",
            },
        ),
    ]


@pytest.mark.asyncio
async def test_json_page_writes_preserve_content_as_an_object() -> None:
    requests: list[tuple[str, dict[str, object]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/auth/login":
            return httpx.Response(
                200,
                headers={"set-cookie": "authToken=s1; Path=/; Secure; HttpOnly"},
                json={"success": True, "data": None},
            )
        requests.append((request.url.path, json.loads(request.content)))
        return httpx.Response(200, json={"success": True, "data": {"id": "page-1"}})

    document = {"type": "doc", "content": [{"type": "paragraph"}]}
    client = DocmostClient(settings(), transport=httpx.MockTransport(handler))
    try:
        await client.create_page_json(
            space_id="space-1", parent_page_id=None, title="JSON", content=document
        )
        await client.update_page_json("page-1", content=document)
    finally:
        await client.close()

    assert requests == [
        (
            "/api/pages/create",
            {"spaceId": "space-1", "title": "JSON", "content": document, "format": "json"},
        ),
        (
            "/api/pages/update",
            {"pageId": "page-1", "content": document, "format": "json", "operation": "replace"},
        ),
    ]


@pytest.mark.asyncio
async def test_update_page_is_not_retried_after_401() -> None:
    updates = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal updates
        if request.url.path == "/api/auth/login":
            return httpx.Response(
                200,
                headers={"set-cookie": "authToken=s1; Path=/; Secure; HttpOnly"},
                json={"success": True, "data": None},
            )
        updates += 1
        return httpx.Response(401, json={"message": "unauthorized"})

    client = DocmostClient(settings(), transport=httpx.MockTransport(handler))
    try:
        with pytest.raises(DocmostConnectError):
            await client.update_page("page-1", title="New title")
        assert updates == 1
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_upload_image_uses_docmost_multipart_contract_without_auth_retry() -> None:
    uploads = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal uploads
        if request.url.path == "/api/auth/login":
            return httpx.Response(
                200,
                headers={"set-cookie": "authToken=s1; Path=/; Secure; HttpOnly"},
                json={"success": True, "data": None},
            )
        uploads += 1
        assert request.url.path == "/api/files/upload"
        assert request.headers["content-type"].startswith("multipart/form-data;")
        assert b'name="pageId"' in request.content
        assert b"page-1" in request.content
        assert b'name="file"; filename="image.png"' in request.content
        assert b"Content-Type: image/png" in request.content
        assert b"PNG-CONTENT" in request.content
        return httpx.Response(200, json={"success": True, "data": {"id": "file-1"}})

    client = DocmostClient(settings(), transport=httpx.MockTransport(handler))
    try:
        assert await client.upload_image(
            page_id="page-1",
            file_name="image.png",
            mime_type="image/png",
            content=b"PNG-CONTENT",
        ) == {"id": "file-1"}
    finally:
        await client.close()

    assert uploads == 1


@pytest.mark.asyncio
async def test_upload_image_rejects_upstream_response_without_attachment_id() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/auth/login":
            return httpx.Response(
                200,
                headers={"set-cookie": "authToken=s1; Path=/; Secure; HttpOnly"},
                json={"success": True, "data": None},
            )
        return httpx.Response(200, json={"success": True, "data": {"name": "image.png"}})

    client = DocmostClient(settings(), transport=httpx.MockTransport(handler))
    try:
        with pytest.raises(DocmostConnectError, match="attachment metadata"):
            await client.upload_image(
                page_id="page-1",
                file_name="image.png",
                mime_type="image/png",
                content=b"PNG-CONTENT",
            )
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_repeated_401_stops_after_one_relogin() -> None:
    logins = 0
    reads = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal logins, reads
        if request.url.path == "/api/auth/login":
            logins += 1
            return httpx.Response(
                200,
                headers={"set-cookie": f"authToken=s{logins}; Path=/; Secure; HttpOnly"},
                json={"success": True, "data": None},
            )
        reads += 1
        return httpx.Response(401, json={"message": "unauthorized"})

    client = DocmostClient(settings(), transport=httpx.MockTransport(handler))
    try:
        with pytest.raises(DocmostConnectError):
            await client.list_spaces()
        assert logins == 2
        assert reads == 2
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_parallel_401_requests_share_single_relogin() -> None:
    logins = 0
    old_session_requests = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal logins, old_session_requests
        if request.url.path == "/api/auth/login":
            logins += 1
            return httpx.Response(
                200,
                headers={"set-cookie": f"authToken=s{logins}; Path=/; Secure; HttpOnly"},
                json={"success": True, "data": None},
            )
        cookie = request.headers.get("cookie", "")
        if "authToken=s1" in cookie:
            old_session_requests += 1
            await asyncio.sleep(0.01)
            return httpx.Response(401, json={"message": "unauthorized"})
        return httpx.Response(200, json={"success": True, "data": {"items": []}})

    client = DocmostClient(settings(), transport=httpx.MockTransport(handler))
    try:
        await client.login()
        await asyncio.gather(client.list_spaces(), client.list_spaces(), client.list_spaces())
        assert old_session_requests == 3
        assert logins == 2
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_navigation_requests_follow_pinned_contract() -> None:
    requests: list[tuple[str, dict[str, object]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/auth/login":
            return httpx.Response(
                200,
                headers={"set-cookie": "authToken=s1; Path=/; Secure; HttpOnly"},
                json={"success": True, "data": None},
            )
        requests.append((request.url.path, json.loads(request.content)))
        return httpx.Response(200, json={"success": True, "data": {"items": []}})

    client = DocmostClient(settings(), transport=httpx.MockTransport(handler))
    try:
        await client.recent_pages(
            space_id="space-1", limit=25, cursor="recent-next"
        )
        await client.get_page_breadcrumbs("page-1")
        await client.search("query", limit=30, offset=60)
    finally:
        await client.close()

    assert requests == [
        (
            "/api/pages/recent",
            {"limit": 25, "spaceId": "space-1", "cursor": "recent-next"},
        ),
        ("/api/pages/breadcrumbs", {"pageId": "page-1"}),
        ("/api/search", {"query": "query", "limit": 30, "offset": 60}),
    ]


@pytest.mark.asyncio
async def test_comment_requests_follow_pinned_contract() -> None:
    requests: list[tuple[str, dict[str, object]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/auth/login":
            return httpx.Response(
                200,
                headers={"set-cookie": "authToken=s1; Path=/; Secure; HttpOnly"},
                json={"success": True, "data": None},
            )
        requests.append((request.url.path, json.loads(request.content)))
        return httpx.Response(200, json={"success": True, "data": {"items": []}})

    content = {"type": "doc", "content": [{"type": "paragraph"}]}
    client = DocmostClient(settings(), transport=httpx.MockTransport(handler))
    try:
        await client.list_comments("page-1", limit=25, cursor="comments-next")
        await client.create_comment(
            page_id="page-1", content=content, parent_comment_id="comment-1"
        )
        await client.update_comment("comment-1", content=content)
        await client.delete_comment("comment-1")
    finally:
        await client.close()

    encoded = json.dumps(content)
    assert requests == [
        (
            "/api/comments",
            {"pageId": "page-1", "limit": 25, "cursor": "comments-next"},
        ),
        (
            "/api/comments/create",
            {
                "pageId": "page-1",
                "content": encoded,
                "type": "page",
                "parentCommentId": "comment-1",
            },
        ),
        ("/api/comments/update", {"commentId": "comment-1", "content": encoded}),
        ("/api/comments/delete", {"commentId": "comment-1"}),
    ]
