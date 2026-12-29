from __future__ import annotations

import hashlib
import json
from importlib.metadata import version
from unittest.mock import AsyncMock

import httpx2
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from pydantic import SecretStr
from starlette.testclient import TestClient

from docmost_connect import mcp_server
from docmost_connect.config import McpHttpSettings, McpSettings
from docmost_connect.mcp_server import create_http_app, mcp

GATEWAY_TOKEN = "g" * 32
MCP_TOKEN = "m" * 32
SECOND_MCP_TOKEN = "n" * 32


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def http_settings(**overrides: object) -> McpHttpSettings:
    values: dict[str, object] = {
        "GATEWAY_API_TOKEN": SecretStr(GATEWAY_TOKEN),
        "MCP_CLIENT_TOKEN_HASHES": {
            "codex-main": token_hash(MCP_TOKEN),
            "claude-office": token_hash(SECOND_MCP_TOKEN),
        },
        "DOCMOST_GATEWAY_URL": "http://docmost-api:8765",
    }
    values.update(overrides)
    return McpHttpSettings(**values)  # type: ignore[arg-type]


async def test_mcp_exposes_only_expected_tools() -> None:
    tools = await mcp.list_tools()
    assert {tool.name for tool in tools} == {
        "docmost_list_spaces",
        "docmost_get_space",
        "docmost_list_pages",
        "docmost_list_recent_pages",
        "docmost_list_page_history",
        "docmost_get_page_version",
        "docmost_list_backlinks",
        "docmost_list_page_labels",
        "docmost_list_labels",
        "docmost_list_trash",
        "docmost_resolve_comment",
        "docmost_add_page_labels",
        "docmost_remove_page_label",
        "docmost_restore_page",
        "docmost_check_compatibility",
        "docmost_diff_page_versions",
        "docmost_get_page_blocks",
        "docmost_search_pages",
        "docmost_get_page",
        "docmost_get_page_markdown",
        "docmost_get_page_breadcrumbs",
        "docmost_list_page_comments",
        "docmost_create_page_comment",
        "docmost_update_page_comment",
        "docmost_delete_page_comment",
        "docmost_get_current_user",
        "docmost_list_workspace_members",
        "docmost_list_groups",
        "docmost_list_space_members",
        "docmost_create_draft",
        "docmost_validate_page_json",
        "docmost_create_draft_json",
        "docmost_upload_image",
        "docmost_upload_file",
        "docmost_list_page_attachments",
        "docmost_get_attachment_info",
        "docmost_attach_file",
        "docmost_download_attachment",
        "docmost_get_space_tree",
        "docmost_audit_space",
        "docmost_get_pages_batch",
        "docmost_validate_pages_batch",
        "docmost_patch_pages_batch",
        "docmost_set_labels_batch",
        "docmost_patch_page",
        "docmost_update_page",
        "docmost_update_page_json",
        "docmost_duplicate_page",
        "docmost_copy_page_to_space",
        "docmost_move_page",
        "docmost_move_page_to_space",
        "docmost_delete_page",
    }
    delete_tool = next(tool for tool in tools if tool.name == "docmost_delete_page")
    assert set(delete_tool.input_schema["required"]) == {"page_id", "confirm"}
    assert delete_tool.input_schema["properties"]["confirm"]["const"] is True
    delete_comment_tool = next(tool for tool in tools if tool.name == "docmost_delete_page_comment")
    assert set(delete_comment_tool.input_schema["required"]) == {"comment_id", "confirm"}
    assert delete_comment_tool.input_schema["properties"]["confirm"]["const"] is True
    markdown_tool = next(tool for tool in tools if tool.name == "docmost_get_page_markdown")
    assert set(markdown_tool.input_schema["properties"]) == {
        "page_id",
        "heading",
        "start_char",
        "max_chars",
        "include_metadata",
    }
    assert markdown_tool.input_schema["properties"]["max_chars"]["default"] == 12_000
    assert markdown_tool.input_schema["properties"]["include_metadata"]["default"] is False
    json_update_tool = next(tool for tool in tools if tool.name == "docmost_update_page_json")
    assert set(json_update_tool.input_schema["required"]) == {
        "page_id",
        "content",
        "expected_content_sha256",
    }
    assert json_update_tool.input_schema["properties"]["content"]["type"] == "object"
    assert "operation" not in json_update_tool.input_schema["properties"]
    json_validate_tool = next(tool for tool in tools if tool.name == "docmost_validate_page_json")
    assert json_validate_tool.input_schema["properties"]["content"]["type"] == "object"
    json_create_tool = next(tool for tool in tools if tool.name == "docmost_create_draft_json")
    assert json_create_tool.input_schema["properties"]["content"]["type"] == "object"

    upload_tool = next(tool for tool in tools if tool.name == "docmost_upload_file")
    assert set(upload_tool.input_schema["required"]) == {
        "page_id",
        "file_name",
        "mime_type",
        "content_base64",
    }
    assert "file_path" not in upload_tool.input_schema["properties"]
    info_tool = next(tool for tool in tools if tool.name == "docmost_get_attachment_info")
    assert set(info_tool.input_schema["required"]) == {"attachment_id"}


async def test_upload_image_tool_forwards_the_explicit_attachment_request(monkeypatch) -> None:
    client = AsyncMock()
    client.upload_image.return_value = {"markdown": "![Image](/api/files/file-1/image.png)"}
    monkeypatch.setattr(mcp_server, "_client", lambda: client)

    result = await mcp_server.docmost_upload_image(
        "page-1", "image.png", "image/png", "cG5n", "Image"
    )

    assert result == {"markdown": "![Image](/api/files/file-1/image.png)"}
    client.upload_image.assert_awaited_once_with(
        "page-1", "image.png", "image/png", "cG5n", "Image"
    )
    client.close.assert_awaited_once()


async def test_markdown_tool_returns_compact_resumable_content(monkeypatch) -> None:
    client = AsyncMock()
    client.get_page.return_value = {
        "id": "page-1",
        "title": "Page",
        "spaceId": "space-1",
        "updatedAt": "2026-07-21T10:00:00Z",
        "creator": {"name": "Verbose metadata"},
        "content": "# Page\n\n0123456789",
    }
    monkeypatch.setattr(mcp_server, "_client", lambda: client)

    result = await mcp_server.docmost_get_page_markdown("page-1", max_chars=10)

    assert result == {
        "page_id": "page-1",
        "title": "Page",
        "space_id": "space-1",
        "updated_at": "2026-07-21T10:00:00Z",
        "content": "# Page\n\n01",
        "heading": None,
        "start_char": 0,
        "total_chars": 18,
        "truncated": True,
        "next_start_char": 10,
    }
    client.get_page.assert_awaited_once_with("page-1", markdown=True)
    client.close.assert_awaited_once()


async def test_markdown_tool_can_include_full_metadata(monkeypatch) -> None:
    client = AsyncMock()
    client.get_page.return_value = {
        "id": "page-1",
        "title": "Page",
        "spaceId": "space-1",
        "creator": {"name": "Author"},
        "content": "# Page\n\nBody",
    }
    monkeypatch.setattr(mcp_server, "_client", lambda: client)

    result = await mcp_server.docmost_get_page_markdown(
        "page-1", max_chars=None, include_metadata=True
    )

    assert result["creator"] == {"name": "Author"}
    assert result["content"] == "# Page\n\nBody"
    assert result["selection"]["truncated"] is False


def test_mcp_configuration_does_not_require_docmost_credentials() -> None:
    settings = McpSettings(
        GATEWAY_API_TOKEN=SecretStr("m" * 32),
        DOCMOST_GATEWAY_URL="http://127.0.0.1:8765",
    )
    assert settings.gateway_url == "http://127.0.0.1:8765"
    assert not hasattr(settings, "DOCMOST_SERVICE_PASSWORD")


def test_http_mcp_rejects_missing_invalid_duplicate_and_large_tokens() -> None:
    with TestClient(create_http_app(http_settings())) as client:
        requests = (
            {},
            {"Authorization": "Bearer wrong"},
            {"Authorization": "Basic " + MCP_TOKEN},
            {"Authorization": "Bearer " + ("x" * 4097)},
            [("Authorization", "Bearer " + MCP_TOKEN), ("Authorization", "Bearer " + MCP_TOKEN)],
        )
        for headers in requests:
            response = client.post("/mcp", headers=headers)
            assert response.status_code == 401
            assert response.json() == {"error": "Unauthorized"}
            assert response.headers["WWW-Authenticate"] == "Bearer"


def test_http_mcp_each_named_token_is_authenticated_and_audited(caplog) -> None:
    caplog.set_level("INFO", logger="docmost_connect.mcp")
    with TestClient(create_http_app(http_settings())) as client:
        for client_id, token in (
            ("codex-main", MCP_TOKEN),
            ("claude-office", SECOND_MCP_TOKEN),
        ):
            response = client.post(
                "/mcp",
                headers={
                    "Authorization": "Bearer " + token,
                    "Accept": "application/json, text/event-stream",
                    "Content-Type": "application/json",
                },
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-06-18",
                        "capabilities": {},
                        "clientInfo": {"name": "test-client", "version": "1"},
                    },
                },
            )
            assert response.status_code == 200
            assert response.json()["result"]["serverInfo"]["name"] == "Docmost Community"
            assert f"client_id={client_id}" in caplog.text


def test_http_mcp_valid_token_can_list_expected_tools() -> None:
    headers = {
        "Authorization": "Bearer " + MCP_TOKEN,
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
    }
    with TestClient(create_http_app(http_settings())) as client:
        tools_response = client.post(
            "/mcp",
            headers=headers,
            json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        )
        assert tools_response.status_code == 200
        names = {tool["name"] for tool in tools_response.json()["result"]["tools"]}
        assert names == {
            "docmost_list_spaces",
            "docmost_get_space",
            "docmost_list_pages",
            "docmost_list_recent_pages",
            "docmost_list_page_history",
            "docmost_get_page_version",
            "docmost_list_backlinks",
            "docmost_list_page_labels",
            "docmost_list_labels",
            "docmost_list_trash",
            "docmost_resolve_comment",
            "docmost_add_page_labels",
            "docmost_remove_page_label",
            "docmost_restore_page",
            "docmost_check_compatibility",
            "docmost_diff_page_versions",
            "docmost_get_page_blocks",
            "docmost_search_pages",
            "docmost_get_page",
            "docmost_get_page_markdown",
            "docmost_get_page_breadcrumbs",
            "docmost_list_page_comments",
            "docmost_create_page_comment",
            "docmost_update_page_comment",
            "docmost_delete_page_comment",
            "docmost_get_current_user",
            "docmost_list_workspace_members",
            "docmost_list_groups",
            "docmost_list_space_members",
            "docmost_create_draft",
            "docmost_validate_page_json",
            "docmost_create_draft_json",
            "docmost_upload_image",
            "docmost_upload_file",
            "docmost_list_page_attachments",
            "docmost_get_attachment_info",
            "docmost_attach_file",
            "docmost_download_attachment",
            "docmost_get_space_tree",
            "docmost_audit_space",
            "docmost_get_pages_batch",
            "docmost_validate_pages_batch",
            "docmost_patch_pages_batch",
            "docmost_set_labels_batch",
            "docmost_patch_page",
            "docmost_update_page",
            "docmost_update_page_json",
            "docmost_duplicate_page",
            "docmost_copy_page_to_space",
            "docmost_move_page",
            "docmost_move_page_to_space",
            "docmost_delete_page",
        }


def test_http_mcp_token_hashes_must_be_unique() -> None:
    try:
        http_settings(
            MCP_CLIENT_TOKEN_HASHES={
                "client-one": token_hash(MCP_TOKEN),
                "client-two": token_hash(MCP_TOKEN),
            }
        )
    except ValueError as exc:
        assert "must be unique" in str(exc)
    else:
        raise AssertionError("duplicate client tokens must be rejected")


def test_http_mcp_client_token_must_differ_from_gateway_token() -> None:
    try:
        http_settings(MCP_CLIENT_TOKEN_HASHES={"bad-client": token_hash(GATEWAY_TOKEN)})
    except ValueError as exc:
        assert "must differ" in str(exc)
    else:
        raise AssertionError("gateway token must not be accepted as a client token")


def test_http_mcp_rejects_invalid_client_ids_and_hashes() -> None:
    for mapping in (
        {"invalid client": token_hash(MCP_TOKEN)},
        {"valid-client": "not-a-sha256-hash"},
        {},
    ):
        try:
            http_settings(MCP_CLIENT_TOKEN_HASHES=mapping)
        except ValueError:
            pass
        else:
            raise AssertionError(f"invalid client mapping must be rejected: {mapping}")


def test_http_mcp_health_is_available_without_token() -> None:
    with TestClient(create_http_app(http_settings())) as client:
        response = client.get("/health/live")
        assert response.status_code == 200
        assert response.json() == {"status": "live"}
        assert client.post("/health/live").status_code == 401


def test_http_mcp_hash_mapping_can_be_loaded_from_json() -> None:
    settings = http_settings(
        MCP_CLIENT_TOKEN_HASHES=('{"codex-main":"' + token_hash(MCP_TOKEN) + '"}')
    )
    assert settings.MCP_CLIENT_TOKEN_HASHES == {"codex-main": token_hash(MCP_TOKEN)}


async def test_sdk_client_round_trip_over_custom_http_path(monkeypatch):
    gateway = AsyncMock()
    gateway.extension.return_value = {"compatible": True}
    monkeypatch.setattr(mcp_server, "_client", lambda: gateway)
    app = create_http_app(http_settings(MCP_HTTP_PATH="/custom/mcp"))
    async with (
        app.app.router.lifespan_context(app.app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            headers={"Authorization": "Bearer " + MCP_TOKEN},
        ) as http,
        streamable_http_client("http://testserver/custom/mcp", http_client=http) as streams,
        ClientSession(streams[0], streams[1]) as session,
    ):
        result = await session.initialize()
        assert result.server_info.name == "Docmost Community"
        assert result.server_info.title == "Docmost Connect"
        assert result.server_info.version == version("docmost-connect")
        assert "52 tools" in result.server_info.description
        assert result.server_info.website_url == "https://github.com/rkowalskii/docmost-connect"
        assert len((await session.list_tools()).tools) == 52
        reply = await session.call_tool("docmost_check_compatibility", {})
        assert not reply.is_error
        assert json.loads(reply.content[0].text) == {
            "compatible": True,
            "connector_version": version("docmost-connect"),
            "mcp_sdk_version": version("mcp"),
            "tool_count": 52,
        }
        gateway.extension.assert_awaited_once_with("check_compatibility", {})
        gateway.extension.return_value = {"items": []}
        payload = {"items": [{"page_id": "p", "names": ["Team"]}]}
        preview = await session.call_tool("docmost_set_labels_batch", payload)
        assert not preview.is_error
        assert json.loads(preview.content[0].text)["items"][0]["add"] == ["team"]
        gateway.extension.assert_awaited_with(
            "list_page_labels", {"page_id": "p", "limit": 100, "cursor": None}
        )
        denied = await session.call_tool(
            "docmost_set_labels_batch", {**payload, "dry_run": "false"}
        )
        assert denied.is_error
        assert gateway.extension.await_count == 2

        labels = {}

        async def labels_api(name, body):
            current = labels.setdefault(body["page_id"], [])
            if name == "add_page_labels":
                current.extend(body["names"])
            return {"items": [{"name": value} for value in current]}

        gateway.extension.reset_mock()
        gateway.extension.side_effect = labels_api
        bulk = {"items": [{"page_id": f"p{i}", "names": ["team"]} for i in range(66)]}
        for dry_run, status, requests in [
            (True, "preview", 66),
            (False, "saved", 198),
            (False, "unchanged", 66),
        ]:
            reply = await session.call_tool(
                "docmost_set_labels_batch", {**bulk, "dry_run": dry_run}
            )
            assert not reply.is_error
            rows = json.loads(reply.content[0].text)["items"]
            assert len(rows) == 66 and all(row["status"] == status for row in rows)
            assert gateway.extension.await_count == requests
            gateway.extension.reset_mock()
        assert all(values == ["team"] for values in labels.values())


def test_large_file_reaches_gateway_over_legacy_http(monkeypatch):
    gateway = AsyncMock()
    gateway.upload_file.return_value = {"id": "file-1"}
    monkeypatch.setattr(mcp_server, "_client", lambda: gateway)
    args = {
        "page_id": "p",
        "file_name": "test.pdf",
        "mime_type": "application/pdf",
        "content_base64": "A" * (5 * 1024 * 1024),
    }
    with TestClient(create_http_app(http_settings())) as client:
        response = client.post(
            "/mcp",
            headers={
                "Authorization": "Bearer " + MCP_TOKEN,
                "Accept": "application/json, text/event-stream",
                "MCP-Protocol-Version": "2025-06-18",
            },
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "docmost_upload_file", "arguments": args},
            },
        )
        assert response.status_code == 200
        assert json.loads(response.json()["result"]["content"][0]["text"]) == {"id": "file-1"}
    gateway.upload_file.assert_awaited_once_with(
        "p", "test.pdf", "application/pdf", args["content_base64"]
    )
