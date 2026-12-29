"""One upload and one guarded page edit, with explicit partial-success recovery."""

from __future__ import annotations

import hmac
from typing import Any
from urllib.parse import quote
from uuid import UUID

from pydantic import Field

from .docmost_client import DocmostClient
from .errors import DocmostConnectError
from .file_upload import FileUpload
from .prosemirror import content_sha256, validate_document


class FileAttach(FileUpload):
    expected_content_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


async def read_json_page(client: DocmostClient, page_id: str) -> dict[str, Any]:
    page = await client.get_page(page_id, format="json", include_content=True)
    if not isinstance(page, dict) or not isinstance(page.get("content"), dict):
        raise DocmostConnectError(
            "DOCMOST_CONTRACT_CHANGED", "Expected JSON page content", status_code=502
        )
    return page


async def attach_file_to_page(
    client: DocmostClient, payload: FileAttach, *, max_upload_bytes: int
) -> dict[str, Any]:
    page = await read_json_page(client, payload.page_id)
    original_hash = content_sha256(page["content"])
    if not hmac.compare_digest(original_hash, payload.expected_content_sha256):
        raise DocmostConnectError(
            "PAGE_CONTENT_CONFLICT",
            "Read the current page before attaching a file",
            status_code=409,
            details={"actual_content_sha256": original_hash},
        )
    # Fail before upload if the existing document cannot be safely preserved.
    validate_document(page["content"])
    content = payload.decode_and_validate(max_upload_bytes=max_upload_bytes)
    attachment = await client.upload_file(
        page_id=payload.page_id,
        file_name=payload.file_name,
        mime_type=payload.mime_type.lower(),
        content=content,
    )
    attachment_id = attachment.get("id")
    phase = "verify_upload"
    try:
        if not isinstance(attachment_id, str):
            raise ValueError("Missing attachment id")  # noqa: TRY004 - preserve partial upload status
        UUID(attachment_id)
        info = await client.get_attachment_info(attachment_id)
        if (
            not isinstance(info, dict)
            or info.get("id") != attachment_id
            or info.get("pageId") != payload.page_id
            or not isinstance(info.get("fileName"), str)
        ):
            raise ValueError("Attachment metadata does not match page")
        phase = "check_page_conflict"
        current = await read_json_page(client, payload.page_id)
        if not hmac.compare_digest(content_sha256(current["content"]), original_hash):
            raise DocmostConnectError(
                "PAGE_CONTENT_CONFLICT", "Page changed during upload", status_code=409
            )
        document = validate_document(current["content"]).content
        document["content"].append(
            {
                "type": "attachment",
                "attrs": {
                    "attachmentId": attachment_id,
                    "name": info["fileName"],
                    "mime": payload.mime_type.lower(),
                    "size": len(content),
                    "url": f"/api/files/{attachment_id}/{quote(info['fileName'], safe='')}",
                    "dir": "auto",
                },
            }
        )
        validation = validate_document(document)
        phase = "update_page"
        await client.update_page_json(payload.page_id, content=validation.content)
        phase = "verify_page"
        saved = await read_json_page(client, payload.page_id)
        linked = any(
            node.get("type") == "attachment"
            and node.get("attrs", {}).get("attachmentId") == attachment_id
            for node in saved["content"].get("content", [])
        )
        saved_hash = content_sha256(saved["content"])
        return {
            "page_id": payload.page_id,
            "attachment": info,
            "attached": linked,
            "verified": linked and hmac.compare_digest(saved_hash, validation.content_sha256),
            "previous_content_sha256": original_hash,
            "content_sha256": saved_hash,
            "expected_content_sha256": validation.content_sha256,
        }
    except (DocmostConnectError, ValueError) as exc:
        raise DocmostConnectError(
            "FILE_ATTACH_PARTIAL",
            "File was uploaded; page linking was not confirmed. Inspect page and attachment before recovery; do not repeat upload.",
            status_code=exc.status_code if isinstance(exc, DocmostConnectError) else 502,
            details={
                "attachment_id": attachment_id,
                "page_id": payload.page_id,
                "phase": phase,
                "cause": exc.code
                if isinstance(exc, DocmostConnectError)
                else "DOCMOST_CONTRACT_CHANGED",
            },
        ) from exc
