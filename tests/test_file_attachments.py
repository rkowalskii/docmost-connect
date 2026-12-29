from __future__ import annotations

import base64
import io
import json
import warnings
import zipfile
from unittest.mock import AsyncMock

import httpx
import pytest
from pydantic import SecretStr

from docmost_connect import mcp_server
from docmost_connect.config import McpSettings, Settings
from docmost_connect.docmost_client import DocmostClient
from docmost_connect.errors import DocmostConnectError
from docmost_connect.file_upload import OFFICE_FORMATS, FileUpload
from docmost_connect.gateway import create_app
from docmost_connect.gateway_client import GatewayClient

TOKEN = "t" * 32
PAGE_ID = "00000000-0000-0000-0000-000000000101"
ATTACHMENT_ID = "00000000-0000-0000-0000-000000000102"


def settings(**overrides: object) -> Settings:
    return Settings(
        _env_file=None,
        DOCMOST_BASE_URL="https://docmost.test",
        DOCMOST_SERVICE_EMAIL="bot@example.test",
        DOCMOST_SERVICE_PASSWORD=SecretStr("not-a-real-password"),
        GATEWAY_API_TOKEN=SecretStr(TOKEN),
        **overrides,
    )


def file_payload(name: str, mime: str, content: bytes) -> dict[str, str]:
    return {
        "page_id": PAGE_ID,
        "file_name": name,
        "mime_type": mime,
        "content_base64": base64.b64encode(content).decode("ascii"),
    }


def office_package(
    extension: str, *, manifest: bytes | None = None, extras: dict[str, bytes] | None = None
) -> bytes:
    mime, main_part, main_content_type = OFFICE_FORMATS[extension]
    del mime
    if manifest is None:
        manifest = (
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            f'<Override PartName="/{main_part}" ContentType="{main_content_type}"/>'
            "</Types>"
        ).encode()
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as package:
        package.writestr("[Content_Types].xml", manifest)
        package.writestr("_rels/.rels", b"<Relationships/>")
        package.writestr(main_part, b"<document/>")
        for path, content in (extras or {}).items():
            package.writestr(path, content)
    return output.getvalue()


@pytest.mark.parametrize(
    ("name", "mime", "content"),
    [
        ("scan.pdf", "application/pdf", b"%PDF-1.7\nminimal"),
        *[
            (f"report.{extension}", contract[0], office_package(extension))
            for extension, contract in OFFICE_FORMATS.items()
        ],
        ("photo.png", "image/png", b"\x89PNG\r\n\x1a\nminimal"),
        ("photo.jpg", "image/jpeg", b"\xff\xd8\xff\xe0minimal"),
        ("photo.webp", "image/webp", b"RIFF\x04\x00\x00\x00WEBPminimal"),
    ],
)
def test_file_upload_accepts_supported_bounded_formats(
    name: str, mime: str, content: bytes
) -> None:
    payload = FileUpload(**file_payload(name, mime, content))
    assert payload.decode_and_validate(max_upload_bytes=1024 * 1024) == content


@pytest.mark.parametrize("name", ["../report.pdf", "folder\\report.pdf", "report\n.pdf", "."])
def test_file_upload_rejects_paths_and_control_characters(name: str) -> None:
    payload = FileUpload(**file_payload(name, "application/pdf", b"%PDF-1.7"))
    with pytest.raises(DocmostConnectError, match="FILE_CONTRACT_MISMATCH"):
        payload.decode_and_validate(max_upload_bytes=1024)


@pytest.mark.parametrize(
    ("name", "mime", "content", "code", "status"),
    [
        ("report.pdf", "application/pdf", b"not a PDF", "FILE_CONTRACT_MISMATCH", 422),
        ("report.pdf", OFFICE_FORMATS["docx"][0], b"%PDF-1.7", "FILE_CONTRACT_MISMATCH", 422),
        ("report.docx", OFFICE_FORMATS["docx"][0], b"not a zip", "FILE_CONTRACT_MISMATCH", 422),
        (
            "report.docx",
            OFFICE_FORMATS["docx"][0],
            office_package("docx", extras={"word/vbaProject.bin": b"macro"}),
            "FILE_CONTRACT_MISMATCH",
            422,
        ),
        (
            "report.docx",
            OFFICE_FORMATS["docx"][0],
            office_package("docx", manifest=b"<Types>"),
            "FILE_CONTRACT_MISMATCH",
            422,
        ),
        (
            "report.docx",
            OFFICE_FORMATS["docx"][0],
            office_package("docx", manifest=b"<!DOCTYPE Types><Types/>"),
            "FILE_CONTRACT_MISMATCH",
            422,
        ),
    ],
)
def test_file_upload_rejects_bad_content_contracts(
    name: str, mime: str, content: bytes, code: str, status: int
) -> None:
    payload = FileUpload(**file_payload(name, mime, content))
    with pytest.raises(DocmostConnectError) as error:
        payload.decode_and_validate(max_upload_bytes=1024 * 1024)
    assert (error.value.code, error.value.status_code) == (code, status)


def test_file_upload_rejects_invalid_base64_and_size_limits() -> None:
    invalid = FileUpload(
        page_id=PAGE_ID, file_name="report.pdf", mime_type="application/pdf", content_base64="%%"
    )
    with pytest.raises(DocmostConnectError) as error:
        invalid.decode_and_validate(max_upload_bytes=1024)
    assert (error.value.code, error.value.status_code) == ("FILE_INVALID_BASE64", 400)

    oversized = FileUpload(**file_payload("report.pdf", "application/pdf", b"%PDF-12345"))
    with pytest.raises(DocmostConnectError) as error:
        oversized.decode_and_validate(max_upload_bytes=4)
    assert (error.value.code, error.value.status_code) == ("FILE_TOO_LARGE", 413)


def test_file_upload_rejects_office_package_expanding_beyond_limit() -> None:
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as package:
        package.writestr("[Content_Types].xml", b"<Types/>")
        package.writestr("_rels/.rels", b"<Relationships/>")
        package.writestr("word/document.xml", b"x" * (4 * 1024 * 1024 + 1))
    content = output.getvalue()
    assert len(content) < 1024 * 1024
    payload = FileUpload(**file_payload("bomb.docx", OFFICE_FORMATS["docx"][0], content))
    with pytest.raises(DocmostConnectError, match="expanded size limit"):
        payload.decode_and_validate(max_upload_bytes=1024 * 1024)


def test_file_upload_rejects_duplicate_office_zip_members() -> None:
    package = io.BytesIO()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        with zipfile.ZipFile(package, "w") as archive:
            archive.writestr("[Content_Types].xml", b"<Types/>")
            archive.writestr("[Content_Types].xml", b"<Types/>")
            archive.writestr("_rels/.rels", b"<Relationships/>")
            archive.writestr("word/document.xml", b"<document/>")
    payload = FileUpload(
        **file_payload("report.docx", OFFICE_FORMATS["docx"][0], package.getvalue())
    )
    with pytest.raises(DocmostConnectError, match="FILE_CONTRACT_MISMATCH"):
        payload.decode_and_validate(max_upload_bytes=1024 * 1024)


@pytest.mark.asyncio
async def test_gateway_uploads_file_and_returns_escaped_markdown_contract() -> None:
    fake = AsyncMock()
    fake.upload_file.return_value = {"id": ATTACHMENT_ID, "fileName": "акт & check.pdf"}
    app = create_app(settings=settings(), docmost_client=fake)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/files/upload",
            json=file_payload("report.pdf", "application/pdf", b"%PDF-1.7"),
            headers={"Authorization": f"Bearer {TOKEN}"},
        )
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["attachment"] == fake.upload_file.return_value
    assert (
        data["markdown"]
        == f"[акт &amp; check.pdf](/api/files/{ATTACHMENT_ID}/%D0%B0%D0%BA%D1%82%20%26%20check.pdf)"
    )
    fake.upload_file.assert_awaited_once_with(
        page_id=PAGE_ID, file_name="report.pdf", mime_type="application/pdf", content=b"%PDF-1.7"
    )


@pytest.mark.asyncio
async def test_gateway_upload_rejects_invalid_file_before_upstream_and_preserves_permission_error() -> (
    None
):
    fake = AsyncMock()
    app = create_app(settings=settings(), docmost_client=fake)
    headers = {"Authorization": f"Bearer {TOKEN}"}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        invalid = await client.post(
            "/v1/files/upload",
            json=file_payload("report.pdf", "application/pdf", b"bad"),
            headers=headers,
        )
        fake.upload_file.side_effect = DocmostConnectError(
            "DOCMOST_FORBIDDEN", "denied", status_code=403
        )
        denied = await client.post(
            "/v1/files/upload",
            json=file_payload("report.pdf", "application/pdf", b"%PDF-1.7"),
            headers=headers,
        )
    assert invalid.status_code == 422
    assert invalid.json()["error"]["code"] == "FILE_CONTRACT_MISMATCH"
    assert denied.status_code == 403
    assert denied.json()["error"]["code"] == "DOCMOST_FORBIDDEN"
    assert fake.upload_file.await_count == 1


@pytest.mark.asyncio
async def test_gateway_attachment_reads_forward_pagination_and_normalize_meta() -> None:
    fake = AsyncMock()
    fake.list_page_attachments.return_value = {
        "items": [{"id": ATTACHMENT_ID}],
        "meta": {"nextCursor": "next"},
    }
    fake.get_attachment_info.return_value = {"id": ATTACHMENT_ID, "fileName": "report.pdf"}
    app = create_app(settings=settings(), docmost_client=fake)
    headers = {"Authorization": f"Bearer {TOKEN}"}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        listed = await client.get(
            f"/v1/pages/{PAGE_ID}/attachments",
            params={"limit": 7, "cursor": "after"},
            headers=headers,
        )
        info = await client.get(f"/v1/attachments/{ATTACHMENT_ID}", headers=headers)
    assert listed.json()["data"] == {
        "items": [{"id": ATTACHMENT_ID}],
        "upstream_meta": {"nextCursor": "next"},
    }
    assert info.json()["data"] == fake.get_attachment_info.return_value
    fake.list_page_attachments.assert_awaited_once_with(PAGE_ID, 7, "after")
    fake.get_attachment_info.assert_awaited_once_with(ATTACHMENT_ID)


@pytest.mark.asyncio
async def test_docmost_client_file_upload_is_multipart_and_never_retries_401() -> None:
    uploads = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal uploads
        if request.url.path == "/api/auth/login":
            return httpx.Response(
                200, headers={"set-cookie": "authToken=s; Path=/"}, json={"data": None}
            )
        uploads += 1
        assert request.url.path == "/api/files/upload"
        assert (
            b'name="pageId"' in request.content
            and b'name="file"; filename="report.pdf"' in request.content
        )
        return httpx.Response(401, json={"message": "unauthorized"})

    client = DocmostClient(settings(), transport=httpx.MockTransport(handler))
    try:
        with pytest.raises(DocmostConnectError, match="DOCMOST_AUTH_FAILED"):
            await client.upload_file(
                page_id=PAGE_ID,
                file_name="report.pdf",
                mime_type="application/pdf",
                content=b"%PDF-1.7",
            )
    finally:
        await client.close()
    assert uploads == 1


@pytest.mark.asyncio
async def test_docmost_client_attachment_requests_follow_upstream_contract() -> None:
    calls: list[tuple[str, dict[str, object]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/auth/login":
            return httpx.Response(
                200, headers={"set-cookie": "authToken=s; Path=/"}, json={"data": None}
            )
        calls.append((request.url.path, json.loads(request.content)))
        return httpx.Response(200, json={"data": {"items": [], "meta": {}}})

    client = DocmostClient(settings(), transport=httpx.MockTransport(handler))
    try:
        await client.list_page_attachments(PAGE_ID, 10, "after")
        await client.get_attachment_info(ATTACHMENT_ID)
    finally:
        await client.close()
    assert calls == [
        ("/api/pages/attachments", {"pageId": PAGE_ID, "limit": 10, "cursor": "after"}),
        ("/api/files/info", {"attachmentId": ATTACHMENT_ID}),
    ]


@pytest.mark.asyncio
async def test_gateway_client_forwards_file_and_attachment_calls() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"ok": True, "data": {"id": "result"}})

    client = GatewayClient(
        McpSettings(_env_file=None, GATEWAY_API_TOKEN=SecretStr(TOKEN)),
        transport=httpx.MockTransport(handler),
    )
    try:
        await client.upload_file(PAGE_ID, "report.pdf", "application/pdf", "JVBERi0=")
        await client.list_page_attachments(PAGE_ID, 9, "after")
        await client.get_attachment_info(ATTACHMENT_ID)
    finally:
        await client.close()
    assert [(request.method, request.url.path) for request in requests] == [
        ("POST", "/v1/files/upload"),
        ("GET", f"/v1/pages/{PAGE_ID}/attachments"),
        ("GET", f"/v1/attachments/{ATTACHMENT_ID}"),
    ]
    assert json.loads(requests[0].content) == file_payload(
        "report.pdf", "application/pdf", b"%PDF-"
    )
    assert dict(requests[1].url.params) == {"limit": "9", "cursor": "after"}


@pytest.mark.asyncio
async def test_mcp_attachment_tools_forward_calls_and_close(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = AsyncMock()
    fake.upload_file.return_value = {"id": ATTACHMENT_ID}
    fake.list_page_attachments.return_value = {"items": []}
    fake.get_attachment_info.return_value = {"id": ATTACHMENT_ID}
    monkeypatch.setattr(mcp_server, "_client", lambda: fake)
    assert await mcp_server.docmost_upload_file(
        PAGE_ID, "report.pdf", "application/pdf", "JVBERi0="
    ) == {"id": ATTACHMENT_ID}
    assert await mcp_server.docmost_list_page_attachments(PAGE_ID, limit=999, cursor="after") == {
        "items": []
    }
    assert await mcp_server.docmost_get_attachment_info(ATTACHMENT_ID) == {"id": ATTACHMENT_ID}
    fake.upload_file.assert_awaited_once_with(PAGE_ID, "report.pdf", "application/pdf", "JVBERi0=")
    fake.list_page_attachments.assert_awaited_once_with(PAGE_ID, 100, "after")
    fake.get_attachment_info.assert_awaited_once_with(ATTACHMENT_ID)
    assert fake.close.await_count == 3


@pytest.mark.parametrize("encoding", ["utf-8", "utf-16"])
def test_office_manifest_rejects_dtd_for_supported_xml_encodings(encoding: str) -> None:
    manifest = '<!DOCTYPE Types [<!ENTITY value "text">]><Types/>'
    content = office_package("docx", manifest=manifest.encode(encoding))
    payload = FileUpload(**file_payload("test.docx", OFFICE_FORMATS["docx"][0], content))
    with pytest.raises(DocmostConnectError, match="FILE_CONTRACT_MISMATCH"):
        payload.decode_and_validate(max_upload_bytes=1024 * 1024)


@pytest.mark.asyncio
@pytest.mark.parametrize("chunked", [False, True])
async def test_upload_body_limit_rejects_before_json_parsing(chunked: bool) -> None:
    fake = AsyncMock()
    app = create_app(settings=settings(DOCMOST_MAX_UPLOAD_BYTES=8), docmost_client=fake)
    body = b"x" * (70 * 1024)

    async def chunks():
        for start in range(0, len(body), 8192):
            yield body[start : start + 8192]

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post(
            "/v1/files/upload",
            content=chunks() if chunked else body,
            headers={"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"},
        )
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "FILE_TOO_LARGE"
    fake.upload_file.assert_not_awaited()
