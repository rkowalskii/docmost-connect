"""Safely fetch a Docmost attachment through its canonical file route."""

from __future__ import annotations

import base64
import hashlib
from typing import Any
from urllib.parse import quote
from uuid import UUID

import httpx

from .docmost_client import DocmostClient
from .errors import DocmostConnectError, upstream_error

_STREAM_CHUNK_BYTES = 64 * 1024


def _contract_error(message: str) -> DocmostConnectError:
    return DocmostConnectError("DOCMOST_CONTRACT_CHANGED", message, status_code=502)


def _parse_uuid(value: object, *, field: str) -> str:
    if not isinstance(value, str):
        raise _contract_error(f"Docmost attachment metadata has no valid {field}")
    try:
        return str(UUID(value))
    except (ValueError, AttributeError) as exc:
        raise _contract_error(f"Docmost attachment metadata has no valid {field}") from exc


def _validate_file_name(value: object) -> str:
    if not isinstance(value, str) or not value or len(value) > 255:
        raise _contract_error("Docmost attachment metadata has no valid fileName")
    if (
        value in {".", ".."}
        or any(character in value for character in "/\\:")
        or any(ord(character) < 32 or ord(character) == 127 for character in value)
    ):
        raise _contract_error("Docmost attachment metadata has an unsafe fileName")
    return value


def _validate_metadata(
    metadata: Any, *, attachment_id: str, max_download_bytes: int
) -> tuple[str, str, int]:
    if not isinstance(metadata, dict):
        raise _contract_error("Docmost attachment metadata is not an object")
    try:
        requested_id = str(UUID(attachment_id))
    except (ValueError, AttributeError) as exc:
        raise DocmostConnectError(
            "ATTACHMENT_INVALID_ID", "attachment_id must be a UUID", status_code=422
        ) from exc
    metadata_id = _parse_uuid(metadata.get("id"), field="id")
    if metadata_id != requested_id:
        raise _contract_error("Docmost attachment metadata id does not match the request")
    _parse_uuid(metadata.get("pageId"), field="pageId")
    file_name = _validate_file_name(metadata.get("fileName"))
    file_size = metadata.get("fileSize")
    if isinstance(file_size, bool) or not isinstance(file_size, int) or file_size < 0:
        raise _contract_error("Docmost attachment metadata has no valid fileSize")
    if file_size > max_download_bytes:
        raise DocmostConnectError(
            "ATTACHMENT_TOO_LARGE", "Attachment exceeds download limit", status_code=413
        )
    return requested_id, file_name, file_size


def _content_length(response: httpx.Response, *, max_download_bytes: int) -> int | None:
    header = response.headers.get("content-length")
    if header is None:
        return None
    try:
        size = int(header)
    except ValueError as exc:
        raise _contract_error("Docmost attachment response has an invalid Content-Length") from exc
    if size < 0:
        raise _contract_error("Docmost attachment response has an invalid Content-Length")
    if size > max_download_bytes:
        raise DocmostConnectError(
            "ATTACHMENT_TOO_LARGE", "Attachment exceeds download limit", status_code=413
        )
    return size


async def download_attachment(
    client: DocmostClient, attachment_id: str, max_download_bytes: int
) -> dict[str, Any]:
    """Download one attachment without trusting externally supplied file URLs."""
    if (
        isinstance(max_download_bytes, bool)
        or not isinstance(max_download_bytes, int)
        or max_download_bytes < 0
    ):
        raise DocmostConnectError(
            "DOWNLOAD_INVALID_LIMIT",
            "Download limit must be a non-negative integer",
            status_code=500,
        )

    # get_attachment_info authenticates the client before the direct stream below.
    metadata = await client.get_attachment_info(attachment_id)
    verified_id, file_name, expected_size = _validate_metadata(
        metadata, attachment_id=attachment_id, max_download_bytes=max_download_bytes
    )
    path = f"/api/files/{verified_id}/{quote(file_name, safe='')}"
    content = bytearray()

    try:
        async with client._client.stream(
            "GET", path, follow_redirects=False, headers={"Accept-Encoding": "identity"}
        ) as response:
            if response.status_code < 200 or response.status_code >= 300:
                raise upstream_error(response.status_code)
            declared_size = _content_length(response, max_download_bytes=max_download_bytes)
            async for chunk in response.aiter_bytes(chunk_size=_STREAM_CHUNK_BYTES):
                content.extend(chunk)
                if len(content) > max_download_bytes:
                    raise DocmostConnectError(
                        "ATTACHMENT_TOO_LARGE", "Attachment exceeds download limit", status_code=413
                    )
    except httpx.TimeoutException as exc:
        raise DocmostConnectError(
            "DOCMOST_UNAVAILABLE",
            "Docmost attachment download timed out",
            status_code=503,
            retryable=True,
        ) from exc
    except httpx.HTTPError as exc:
        raise DocmostConnectError(
            "DOCMOST_UNAVAILABLE",
            "Docmost attachment download failed due to a network error",
            status_code=503,
            retryable=True,
        ) from exc

    if declared_size is not None and declared_size != len(content):
        raise _contract_error("Docmost attachment response Content-Length does not match its body")
    if len(content) != expected_size:
        raise _contract_error("Docmost attachment body does not match metadata fileSize")
    raw_content = bytes(content)
    return {
        "attachment": metadata,
        "content_base64": base64.b64encode(raw_content).decode("ascii"),
        "byte_size": len(raw_content),
        "sha256": hashlib.sha256(raw_content).hexdigest(),
    }
