from __future__ import annotations

import base64
import hashlib

import httpx
import pytest
from pydantic import SecretStr

from docmost_connect.attachment_download import download_attachment
from docmost_connect.config import Settings
from docmost_connect.docmost_client import DocmostClient
from docmost_connect.errors import DocmostConnectError

TOKEN = "t" * 32
PAGE_ID = "00000000-0000-0000-0000-000000000101"
ATTACHMENT_ID = "00000000-0000-0000-0000-000000000102"


def settings() -> Settings:
    return Settings(
        _env_file=None,
        DOCMOST_BASE_URL="https://docmost.test",
        DOCMOST_SERVICE_EMAIL="bot@example.test",
        DOCMOST_SERVICE_PASSWORD=SecretStr("not-a-real-password"),
        GATEWAY_API_TOKEN=SecretStr(TOKEN),
    )


def metadata(**overrides: object) -> dict[str, object]:
    value: dict[str, object] = {
        "id": ATTACHMENT_ID,
        "pageId": PAGE_ID,
        "fileName": "report.pdf",
        "fileSize": 5,
    }
    value.update(overrides)
    return value


def client_for(handler: httpx.AsyncBaseTransport) -> DocmostClient:
    return DocmostClient(settings(), transport=handler)


@pytest.mark.asyncio
async def test_downloads_only_canonical_same_origin_route_and_returns_hash() -> None:
    calls: list[httpx.Request] = []
    content = b"hello"
    info = metadata(fileName="report & check.pdf", fileSize=len(content), url="https://evil.test/x")

    async def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if request.url.path == "/api/auth/login":
            return httpx.Response(200, headers={"set-cookie": "authToken=ok"}, json={})
        if request.url.path == "/api/files/info":
            return httpx.Response(200, json={"data": info})
        assert request.url == httpx.URL(
            f"https://docmost.test/api/files/{ATTACHMENT_ID}/report%20%26%20check.pdf"
        )
        return httpx.Response(200, headers={"content-length": str(len(content))}, content=content)

    client = client_for(httpx.MockTransport(handler))
    try:
        result = await download_attachment(client, ATTACHMENT_ID, 1024)
    finally:
        await client.close()

    assert [call.url.host for call in calls] == ["docmost.test"] * 3
    assert result == {
        "attachment": info,
        "content_base64": base64.b64encode(content).decode("ascii"),
        "byte_size": len(content),
        "sha256": hashlib.sha256(content).hexdigest(),
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad_metadata",
    [
        metadata(id="00000000-0000-0000-0000-000000000999"),
        metadata(pageId="not-a-uuid"),
        metadata(fileName="../private.pdf"),
        metadata(fileName="folder\\private.pdf"),
        metadata(fileName="private\x00.pdf"),
        metadata(fileSize=True),
        metadata(fileSize=-1),
    ],
)
async def test_rejects_untrusted_attachment_metadata_without_downloading(
    bad_metadata: dict[str, object],
) -> None:
    downloaded = False

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal downloaded
        if request.url.path == "/api/auth/login":
            return httpx.Response(200, headers={"set-cookie": "authToken=ok"}, json={})
        if request.url.path == "/api/files/info":
            return httpx.Response(200, json={"data": bad_metadata})
        downloaded = True
        return httpx.Response(200, content=b"never")

    client = client_for(httpx.MockTransport(handler))
    try:
        with pytest.raises(DocmostConnectError) as error:
            await download_attachment(client, ATTACHMENT_ID, 1024)
    finally:
        await client.close()
    assert error.value.code == "DOCMOST_CONTRACT_CHANGED"
    assert not downloaded


@pytest.mark.asyncio
async def test_enforces_declared_and_streamed_size_limits_and_content_length() -> None:
    content = b"x" * (64 * 1024 + 1)
    info = metadata(fileSize=len(content))

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/auth/login":
            return httpx.Response(200, headers={"set-cookie": "authToken=ok"}, json={})
        if request.url.path == "/api/files/info":
            return httpx.Response(200, json={"data": info})
        return httpx.Response(200, headers={"content-length": str(len(content))}, content=content)

    client = client_for(httpx.MockTransport(handler))
    try:
        with pytest.raises(DocmostConnectError) as error:
            await download_attachment(client, ATTACHMENT_ID, len(content) - 1)
    finally:
        await client.close()
    assert (error.value.code, error.value.status_code) == ("ATTACHMENT_TOO_LARGE", 413)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("headers", "content", "expected_code"),
    [
        ({}, b"abcdef", "ATTACHMENT_TOO_LARGE"),
        ({"content-length": "4"}, b"hello", "DOCMOST_CONTRACT_CHANGED"),
    ],
)
async def test_enforces_actual_bytes_when_content_length_is_missing_or_wrong(
    headers: dict[str, str], content: bytes, expected_code: str
) -> None:
    info = metadata(fileSize=5)

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/auth/login":
            return httpx.Response(200, headers={"set-cookie": "authToken=ok"}, json={})
        if request.url.path == "/api/files/info":
            return httpx.Response(200, json={"data": info})
        return httpx.Response(200, headers=headers, content=content)

    client = client_for(httpx.MockTransport(handler))
    try:
        with pytest.raises(DocmostConnectError) as error:
            await download_attachment(client, ATTACHMENT_ID, 5)
    finally:
        await client.close()
    assert error.value.code == expected_code


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [302, 403])
async def test_rejects_redirects_and_non_success_responses(status: int) -> None:
    info = metadata()

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/auth/login":
            return httpx.Response(200, headers={"set-cookie": "authToken=ok"}, json={})
        if request.url.path == "/api/files/info":
            return httpx.Response(200, json={"data": info})
        return httpx.Response(status, headers={"location": "https://evil.test/file"})

    client = client_for(httpx.MockTransport(handler))
    try:
        with pytest.raises(DocmostConnectError) as error:
            await download_attachment(client, ATTACHMENT_ID, 1024)
    finally:
        await client.close()
    assert error.value.status_code == (403 if status == 403 else 502)


@pytest.mark.asyncio
async def test_normalizes_download_timeout() -> None:
    info = metadata()

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/auth/login":
            return httpx.Response(200, headers={"set-cookie": "authToken=ok"}, json={})
        if request.url.path == "/api/files/info":
            return httpx.Response(200, json={"data": info})
        raise httpx.ReadTimeout("upstream did not respond", request=request)

    client = client_for(httpx.MockTransport(handler))
    try:
        with pytest.raises(DocmostConnectError) as error:
            await download_attachment(client, ATTACHMENT_ID, 1024)
    finally:
        await client.close()
    assert (error.value.code, error.value.status_code) == ("DOCMOST_UNAVAILABLE", 503)
