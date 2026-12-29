from __future__ import annotations

import asyncio
import base64
import copy
import json
from unittest.mock import AsyncMock

import httpx
import pytest
from pydantic import SecretStr

from docmost_connect import gateway, mcp_server
from docmost_connect.config import McpSettings, Settings
from docmost_connect.errors import DocmostConnectError
from docmost_connect.file_attach import FileAttach, attach_file_to_page
from docmost_connect.gateway import create_app
from docmost_connect.gateway_client import GatewayClient
from docmost_connect.prosemirror import content_sha256

TOKEN = "t" * 32
PAGE_ID = "00000000-0000-0000-0000-000000000101"
ATTACHMENT_ID = "00000000-0000-0000-0000-000000000102"
SPACE_ID = "00000000-0000-0000-0000-000000000001"


@pytest.mark.asyncio
async def test_gateway_serializes_concurrent_patches_and_rejects_stale_writer() -> None:
    state = document()
    original_hash = content_sha256(state)
    fake = AsyncMock()
    fake.version.return_value = {"currentVersion": "0.98.2"}

    async def read(*args, **kwargs):
        await asyncio.sleep(0)
        return page(copy.deepcopy(state))

    async def write(page_id, *, content):
        await asyncio.sleep(0)
        state.clear()
        state.update(copy.deepcopy(content))

    fake.get_page.side_effect = read
    fake.update_page_json.side_effect = write
    app = create_app(settings=settings(), docmost_client=fake)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as http:
        responses = await asyncio.gather(
            *[
                http.post(
                    "/v1/pages/patch",
                    headers={"Authorization": f"Bearer {TOKEN}"},
                    json={
                        "page_id": PAGE_ID,
                        "expected_content_sha256": original_hash,
                        "edits": [
                            {
                                "operation": "replace_text",
                                "path": [0, 0],
                                "expected_text": "Before",
                                "new_text": value,
                            }
                        ],
                    },
                )
                for value in ("First writer", "Second writer")
            ]
        )
    assert sorted(response.status_code for response in responses) == [200, 409]
    fake.update_page_json.assert_awaited_once()


@pytest.mark.asyncio
async def test_attach_returns_recovery_id_when_second_page_read_is_invalid() -> None:
    source = document()
    fake = AsyncMock()
    fake.get_page.side_effect = [page(source), page({"type": "doc"})]
    fake.upload_file.return_value = attachment()
    fake.get_attachment_info.return_value = attachment()
    with pytest.raises(DocmostConnectError) as error:
        await attach_file_to_page(fake, payload(content_sha256(source)), max_upload_bytes=1024)
    assert error.value.code == "FILE_ATTACH_PARTIAL"
    assert error.value.details["attachment_id"] == ATTACHMENT_ID
    fake.update_page_json.assert_not_awaited()


def settings(**overrides: object) -> Settings:
    return Settings(
        _env_file=None,
        DOCMOST_BASE_URL="https://docmost.test",
        DOCMOST_SERVICE_EMAIL="bot@example.test",
        DOCMOST_SERVICE_PASSWORD=SecretStr("not-a-real-password"),
        GATEWAY_API_TOKEN=SecretStr(TOKEN),
        **overrides,
    )


def document(*, first: str = "Before", second: str = "Keep") -> dict[str, object]:
    return {
        "type": "doc",
        "content": [
            {
                "type": "paragraph",
                "attrs": {"id": "first"},
                "content": [{"type": "text", "text": first, "marks": [{"type": "bold"}]}],
            },
            {
                "type": "paragraph",
                "attrs": {"id": "second"},
                "content": [{"type": "text", "text": second}],
            },
        ],
    }


def page(content: dict[str, object]) -> dict[str, object]:
    return {"id": PAGE_ID, "spaceId": SPACE_ID, "content": content}


def attachment() -> dict[str, object]:
    return {"id": ATTACHMENT_ID, "pageId": PAGE_ID, "fileName": "report.pdf"}


def payload(expected: str) -> FileAttach:
    return FileAttach(
        page_id=PAGE_ID,
        file_name="report.pdf",
        mime_type="application/pdf",
        content_base64=base64.b64encode(b"%PDF-1.7\nfile").decode(),
        expected_content_sha256=expected,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("sparse", [False, True])
async def test_attach_appends_native_block_and_confirms_saved_page(sparse: bool) -> None:
    source = document()
    if sparse:
        source["content"][0].pop("attrs")
    saved = copy.deepcopy(source)
    saved["content"].append(
        {
            "type": "attachment",
            "attrs": {
                "dir": "auto",
                "attachmentId": ATTACHMENT_ID,
                "name": "report.pdf",
                "mime": "application/pdf",
                "size": len(b"%PDF-1.7\nfile"),
                "url": f"/api/files/{ATTACHMENT_ID}/report.pdf",
            },
        }
    )
    client = AsyncMock()
    client.get_page.side_effect = [
        page(copy.deepcopy(source)),
        page(copy.deepcopy(source)),
        page(saved),
    ]
    client.upload_file.return_value = attachment()
    client.get_attachment_info.return_value = attachment()

    result = await attach_file_to_page(
        client, payload(content_sha256(source)), max_upload_bytes=1024
    )

    assert result["attached"] is True
    assert result["verified"] is True
    assert result["content_sha256"] == content_sha256(saved)
    client.update_page_json.assert_awaited_once_with(PAGE_ID, content=saved)


@pytest.mark.asyncio
async def test_attach_stale_hash_rejects_before_upload() -> None:
    source = document()
    client = AsyncMock()
    client.get_page.return_value = page(source)

    with pytest.raises(DocmostConnectError) as error:
        await attach_file_to_page(client, payload("0" * 64), max_upload_bytes=1024)

    assert (error.value.code, error.value.status_code) == ("PAGE_CONTENT_CONFLICT", 409)
    client.upload_file.assert_not_awaited()


@pytest.mark.asyncio
async def test_attach_page_change_after_upload_is_partial_and_does_not_overwrite() -> None:
    source = document()
    changed = document(first="Someone else changed this")
    client = AsyncMock()
    client.get_page.side_effect = [page(source), page(changed)]
    client.upload_file.return_value = attachment()
    client.get_attachment_info.return_value = attachment()

    with pytest.raises(DocmostConnectError) as error:
        await attach_file_to_page(client, payload(content_sha256(source)), max_upload_bytes=1024)

    assert (error.value.code, error.value.status_code) == ("FILE_ATTACH_PARTIAL", 409)
    assert error.value.details == {
        "attachment_id": ATTACHMENT_ID,
        "page_id": PAGE_ID,
        "phase": "check_page_conflict",
        "cause": "PAGE_CONTENT_CONFLICT",
    }
    client.update_page_json.assert_not_awaited()
    assert client.upload_file.await_count == 1


@pytest.mark.asyncio
async def test_attach_failure_after_upload_reports_recovery_and_never_retries() -> None:
    source = document()
    client = AsyncMock()
    client.get_page.return_value = page(source)
    client.upload_file.return_value = attachment()
    client.get_attachment_info.side_effect = DocmostConnectError(
        "DOCMOST_UNAVAILABLE", "down", status_code=503
    )

    with pytest.raises(DocmostConnectError) as error:
        await attach_file_to_page(client, payload(content_sha256(source)), max_upload_bytes=1024)

    assert error.value.code == "FILE_ATTACH_PARTIAL"
    assert error.value.details["attachment_id"] == ATTACHMENT_ID
    assert error.value.details["phase"] == "verify_upload"
    assert error.value.details["cause"] == "DOCMOST_UNAVAILABLE"
    assert client.upload_file.await_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "saved_node",
    [
        {"type": "attachment", "attrs": {"attachmentId": ATTACHMENT_ID, "name": "report.pdf"}},
        {
            "type": "paragraph",
            "attrs": {"id": "saved"},
            "content": [{"type": "text", "text": "lost"}],
        },
    ],
)
async def test_attach_readback_reports_unverified_or_missing_link(
    saved_node: dict[str, object],
) -> None:
    source = document()
    after_upload = copy.deepcopy(source)
    after_upload["content"].append(saved_node)
    client = AsyncMock()
    client.get_page.side_effect = [
        page(copy.deepcopy(source)),
        page(copy.deepcopy(source)),
        page(after_upload),
    ]
    client.upload_file.return_value = attachment()
    client.get_attachment_info.return_value = attachment()

    result = await attach_file_to_page(
        client, payload(content_sha256(source)), max_upload_bytes=1024
    )

    assert result["verified"] is False
    assert result["attached"] is (saved_node["type"] == "attachment")


@pytest.mark.asyncio
async def test_gateway_attach_and_download_routes_use_composite_actions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = AsyncMock()
    fake.version.return_value = {"currentVersion": "0.98.2"}
    attach_result = {"page_id": PAGE_ID, "attached": True, "verified": True}
    download_result = {"attachment": attachment(), "content_base64": "aGVsbG8="}
    attach = AsyncMock(return_value=attach_result)
    download = AsyncMock(return_value=download_result)
    monkeypatch.setattr(gateway, "attach_file_to_page", attach)
    monkeypatch.setattr(gateway, "download_attachment", download)
    app = create_app(settings=settings(), docmost_client=fake)
    headers = {"Authorization": f"Bearer {TOKEN}"}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as http:
        attached = await http.post(
            "/v1/files/attach",
            json={
                "page_id": PAGE_ID,
                "file_name": "report.pdf",
                "mime_type": "application/pdf",
                "content_base64": base64.b64encode(b"%PDF-1.7").decode(),
                "expected_content_sha256": "a" * 64,
            },
            headers=headers,
        )
        downloaded = await http.get(f"/v1/attachments/{ATTACHMENT_ID}/download", headers=headers)
    assert attached.json()["data"] == attach_result
    assert downloaded.json()["data"] == download_result
    attach.assert_awaited_once()
    download.assert_awaited_once_with(
        fake, ATTACHMENT_ID, max_download_bytes=settings().DOCMOST_MAX_DOWNLOAD_BYTES
    )


@pytest.mark.asyncio
async def test_gateway_patch_second_read_race_performs_no_write() -> None:
    source, changed = document(), document(second="concurrent")
    fake = AsyncMock()
    fake.version.return_value = {"currentVersion": "0.98.2"}
    fake.get_page.side_effect = [page(source), page(changed)]
    app = create_app(settings=settings(), docmost_client=fake)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as http:
        response = await http.post(
            "/v1/pages/patch",
            json={
                "page_id": PAGE_ID,
                "expected_content_sha256": content_sha256(source),
                "edits": [
                    {
                        "operation": "replace_text",
                        "path": [0, 0],
                        "expected_text": "Before",
                        "new_text": "After",
                    }
                ],
            },
            headers={"Authorization": f"Bearer {TOKEN}"},
        )
    assert (response.status_code, response.json()["error"]["code"]) == (
        409,
        "PAGE_CONTENT_CONFLICT",
    )
    fake.update_page_json.assert_not_awaited()


@pytest.mark.asyncio
async def test_gateway_patch_preserves_other_block_and_marks() -> None:
    source = document()
    expected = copy.deepcopy(source)
    expected["content"][0]["content"][0]["text"] = "After"
    fake = AsyncMock()
    fake.version.return_value = {"currentVersion": "0.98.2"}
    fake.get_page.side_effect = [
        page(copy.deepcopy(source)),
        page(copy.deepcopy(source)),
        page(expected),
    ]
    app = create_app(settings=settings(), docmost_client=fake)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as http:
        response = await http.post(
            "/v1/pages/patch",
            json={
                "page_id": PAGE_ID,
                "expected_content_sha256": content_sha256(source),
                "edits": [
                    {
                        "operation": "replace_text",
                        "path": [0, 0],
                        "expected_text": "Before",
                        "new_text": "After",
                    }
                ],
            },
            headers={"Authorization": f"Bearer {TOKEN}"},
        )
    assert response.json()["data"]["verified"] is True
    sent = fake.update_page_json.await_args.kwargs["content"]
    assert sent["content"][0]["content"][0]["marks"] == [{"type": "bold"}]
    assert sent["content"][1] == source["content"][1]


@pytest.mark.asyncio
async def test_gateway_patch_readback_mismatch_is_not_verified() -> None:
    source, saved = document(), document(first="Unexpected")
    fake = AsyncMock()
    fake.version.return_value = {"currentVersion": "0.98.2"}
    fake.get_page.side_effect = [
        page(copy.deepcopy(source)),
        page(copy.deepcopy(source)),
        page(saved),
    ]
    app = create_app(settings=settings(), docmost_client=fake)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as http:
        response = await http.post(
            "/v1/pages/patch",
            json={
                "page_id": PAGE_ID,
                "expected_content_sha256": content_sha256(source),
                "edits": [
                    {
                        "operation": "replace_text",
                        "path": [0, 0],
                        "expected_text": "Before",
                        "new_text": "After",
                    }
                ],
            },
            headers={"Authorization": f"Bearer {TOKEN}"},
        )
    assert response.status_code == 200
    assert response.json()["data"]["verified"] is False


@pytest.mark.asyncio
async def test_gateway_client_forwards_new_actions() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"ok": True, "data": {"ok": True}})

    client = GatewayClient(
        McpSettings(_env_file=None, GATEWAY_API_TOKEN=SecretStr(TOKEN)),
        transport=httpx.MockTransport(handler),
    )
    try:
        await client.attach_file(PAGE_ID, "report.pdf", "application/pdf", "JVBERi0=", "a" * 64)
        await client.download_attachment(ATTACHMENT_ID)
        await client.patch_page(
            PAGE_ID,
            "b" * 64,
            [{"operation": "replace_text", "path": [0, 0], "expected_text": "a", "new_text": "b"}],
        )
    finally:
        await client.close()
    assert [(request.method, request.url.path) for request in requests] == [
        ("POST", "/v1/files/attach"),
        ("GET", f"/v1/attachments/{ATTACHMENT_ID}/download"),
        ("POST", "/v1/pages/patch"),
    ]
    assert json.loads(requests[2].content)["edits"][0]["operation"] == "replace_text"


@pytest.mark.asyncio
async def test_mcp_new_actions_forward_calls_and_close(monkeypatch: pytest.MonkeyPatch) -> None:
    client = AsyncMock()
    client.attach_file.return_value = {"attached": True}
    client.download_attachment.return_value = {"content_base64": "aGVsbG8="}
    client.patch_page.return_value = {"verified": True}
    monkeypatch.setattr(mcp_server, "_client", lambda: client)

    assert await mcp_server.docmost_attach_file(
        PAGE_ID, "report.pdf", "application/pdf", "JVBERi0=", "a" * 64
    ) == {"attached": True}
    assert await mcp_server.docmost_download_attachment(ATTACHMENT_ID) == {
        "content_base64": "aGVsbG8="
    }
    assert await mcp_server.docmost_patch_page(
        PAGE_ID,
        "b" * 64,
        [{"operation": "replace_text", "path": [0, 0], "expected_text": "a", "new_text": "b"}],
    ) == {"verified": True}
    client.attach_file.assert_awaited_once_with(
        PAGE_ID, "report.pdf", "application/pdf", "JVBERi0=", "a" * 64
    )
    client.download_attachment.assert_awaited_once_with(ATTACHMENT_ID)
    assert client.patch_page.await_args.args[2][0]["operation"] == "replace_text"
    assert client.close.await_count == 3
