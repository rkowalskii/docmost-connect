from __future__ import annotations

import base64
import binascii
from pathlib import PurePath
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

from .errors import DocmostConnectError


class DraftCreate(BaseModel):
    title: str = Field(min_length=1, max_length=250)
    markdown: str = Field(min_length=1, max_length=1_000_000)
    space_id: str = Field(min_length=1)
    parent_page_id: str | None = None


class PageDuplicate(BaseModel):
    page_id: str = Field(min_length=1)


class PageDelete(PageDuplicate):
    confirm: Literal[True]


class PageCopyToSpace(PageDuplicate):
    space_id: str = Field(min_length=1)


class PageMove(PageDuplicate):
    position: str = Field(min_length=5, max_length=12)
    parent_page_id: str | None = Field(default=None, min_length=1)
    move_to_root: bool = False

    @model_validator(mode="after")
    def validate_parent_destination(self) -> PageMove:
        if self.parent_page_id is not None and self.move_to_root:
            raise ValueError("parent_page_id and move_to_root cannot be used together")
        return self


class PageMoveToSpace(PageCopyToSpace):
    pass


class PageUpdate(BaseModel):
    page_id: str = Field(min_length=1)
    title: str | None = Field(default=None, min_length=1, max_length=250)
    markdown: str | None = Field(default=None, min_length=1, max_length=1_000_000)
    operation: Literal["replace", "append", "prepend"] = "replace"

    @model_validator(mode="after")
    def require_a_change(self) -> PageUpdate:
        if self.title is None and self.markdown is None:
            raise ValueError("title or markdown is required")
        return self


class PageJsonValidate(BaseModel):
    """Read-only validation input for a native Docmost JSON document."""

    content: dict[str, Any]


class DraftCreateJson(BaseModel):
    title: str = Field(min_length=1, max_length=250)
    content: dict[str, Any]
    space_id: str = Field(min_length=1)
    parent_page_id: str | None = None


class PageJsonUpdate(BaseModel):
    page_id: str = Field(min_length=1)
    content: dict[str, Any]
    expected_content_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class ImageUpload(BaseModel):
    """JSON representation of an image upload received by the gateway."""

    page_id: str = Field(min_length=1)
    file_name: str = Field(min_length=1, max_length=255)
    mime_type: str = Field(min_length=1, max_length=100)
    content_base64: str = Field(min_length=1)
    alt_text: str = Field(default="", max_length=500)

    def decode_and_validate(self, *, max_upload_bytes: int) -> bytes:
        """Decode the transport encoding and validate a small, explicit image contract."""
        if (
            PurePath(self.file_name).name != self.file_name
            or "/" in self.file_name
            or "\\" in self.file_name
            or any(ord(character) < 32 for character in self.file_name)
        ):
            raise DocmostConnectError(
                "IMAGE_CONTRACT_MISMATCH",
                "file_name must be a plain image file name",
                status_code=422,
            )

        max_base64_chars = 4 * ((max_upload_bytes + 2) // 3)
        if len(self.content_base64) > max_base64_chars:
            raise DocmostConnectError(
                "IMAGE_TOO_LARGE",
                f"Image exceeds the {max_upload_bytes}-byte upload limit",
                status_code=413,
            )

        try:
            content = base64.b64decode(self.content_base64, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise DocmostConnectError(
                "IMAGE_INVALID_BASE64",
                "content_base64 must be valid standard Base64 image data",
                status_code=400,
            ) from exc

        if len(content) > max_upload_bytes:
            raise DocmostConnectError(
                "IMAGE_TOO_LARGE",
                f"Image exceeds the {max_upload_bytes}-byte upload limit",
                status_code=413,
            )

        extension = self.file_name.rsplit(".", 1)[-1].lower() if "." in self.file_name else ""
        contracts = {
            "image/png": ({"png"}, b"\x89PNG\r\n\x1a\n"),
            "image/jpeg": ({"jpg", "jpeg"}, b"\xff\xd8\xff"),
            "image/webp": ({"webp"}, None),
        }
        contract = contracts.get(self.mime_type.lower())
        if contract is None or extension not in contract[0]:
            raise DocmostConnectError(
                "IMAGE_CONTRACT_MISMATCH",
                "mime_type and file_name extension must describe PNG, JPEG, or WebP",
                status_code=422,
            )

        signature = contract[1]
        matches_signature = (
            content.startswith(signature)
            if signature is not None
            else len(content) >= 12 and content[:4] == b"RIFF" and content[8:12] == b"WEBP"
        )
        if not matches_signature:
            raise DocmostConnectError(
                "IMAGE_CONTRACT_MISMATCH",
                "Image bytes do not match mime_type and file_name extension",
                status_code=422,
            )
        return content


class CommentCreate(BaseModel):
    page_id: str = Field(min_length=1)
    text: str = Field(min_length=1, max_length=20_000)
    parent_comment_id: str | None = Field(default=None, min_length=1)


class CommentUpdate(BaseModel):
    comment_id: str = Field(min_length=1)
    text: str = Field(min_length=1, max_length=20_000)


class CommentDelete(BaseModel):
    comment_id: str = Field(min_length=1)
    confirm: Literal[True]


class PageSummary(BaseModel):
    id: str
    title: str | None = None
    space_id: str
    parent_page_id: str | None = None
    updated_at: str | None = None


class PageData(PageSummary):
    content: Any = None
    format: Literal["json", "markdown", "html"] = "json"


class SearchItem(BaseModel):
    id: str
    title: str | None = None
    highlight: str | None = None
    space_id: str
    space_name: str | None = None
    updated_at: str | None = None
