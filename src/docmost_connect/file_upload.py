"""Bounded validation of page attachments; no extraction or file execution."""

from __future__ import annotations

import base64
import binascii
import io
import zipfile
import zlib
from xml.etree import ElementTree

from pydantic import BaseModel, Field

from .errors import DocmostConnectError
from .models import ImageUpload

OFFICE_FORMATS = {
    "docx": (
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "word/document.xml",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml",
    ),
    "xlsx": (
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "xl/workbook.xml",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml",
    ),
    "pptx": (
        "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        "ppt/presentation.xml",
        "application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml",
    ),
}


def invalid_file(message: str) -> DocmostConnectError:
    return DocmostConnectError("FILE_CONTRACT_MISMATCH", message, status_code=422)


class _ManifestBuilder(ElementTree.TreeBuilder):
    def doctype(self, name: str, pubid: str | None, system: str | None) -> None:
        # The parser calls this also for UTF-16 manifests; byte searches do not.
        raise invalid_file("Office manifest must not contain a document type declaration")


class FileUpload(BaseModel):
    page_id: str = Field(min_length=1)
    file_name: str = Field(min_length=1, max_length=255)
    mime_type: str = Field(min_length=1, max_length=100)
    content_base64: str = Field(min_length=1)

    def decode_and_validate(self, *, max_upload_bytes: int) -> bytes:
        if (
            self.file_name in {".", ".."}
            or any(c in self.file_name for c in "/\\:")
            or any(ord(c) < 32 or ord(c) == 127 for c in self.file_name)
        ):
            raise invalid_file("file_name must be a plain file name without control characters")
        if len(self.content_base64) > 4 * ((max_upload_bytes + 2) // 3):
            raise DocmostConnectError(
                "FILE_TOO_LARGE", "File exceeds upload limit", status_code=413
            )
        try:
            content = base64.b64decode(self.content_base64, validate=True)
        except (ValueError, binascii.Error) as exc:
            raise DocmostConnectError(
                "FILE_INVALID_BASE64", "content_base64 must be standard Base64", status_code=400
            ) from exc
        if len(content) > max_upload_bytes:
            raise DocmostConnectError(
                "FILE_TOO_LARGE", "File exceeds upload limit", status_code=413
            )
        extension = self.file_name.rsplit(".", 1)[-1].lower()
        mime = self.mime_type.lower()
        if mime in {"image/png", "image/jpeg", "image/webp"}:
            return ImageUpload(**self.model_dump()).decode_and_validate(
                max_upload_bytes=max_upload_bytes
            )
        if extension == "pdf" and mime == "application/pdf" and content.startswith(b"%PDF-"):
            return content
        office = OFFICE_FORMATS.get(extension)
        if office is None or mime != office[0]:
            raise invalid_file("Supported files: PDF, DOCX, XLSX, PPTX, PNG, JPEG, WebP")
        try:
            with zipfile.ZipFile(io.BytesIO(content)) as package:
                names = package.namelist()
                if len(names) > 10000 or len(names) != len(set(names)):
                    raise invalid_file("Office container has too many or duplicate entries")
                expanded_limit = min(4 * max_upload_bytes, 200 * 1024 * 1024)
                entries = package.infolist()
                if (
                    sum(entry.file_size for entry in entries) > expanded_limit
                    or any(entry.file_size > expanded_limit for entry in entries)
                    or any(entry.flag_bits & 1 for entry in entries)
                ):
                    raise invalid_file(
                        "Office container exceeds expanded size limit or is encrypted"
                    )
                if office[1] not in names or "_rels/.rels" not in names:
                    raise invalid_file("Office container is missing required document parts")
                if any(n.lower().endswith("vbaproject.bin") for n in names):
                    raise invalid_file("Macro-enabled Office attachments are not supported")
                types = package.getinfo("[Content_Types].xml")
                if types.file_size > 256 * 1024:
                    raise invalid_file("Office content-type manifest is too large")
                data = package.read(types)
                if b"<!DOCTYPE" in data.upper() or b"<!ENTITY" in data.upper():
                    raise invalid_file("Office manifest must not contain entity declarations")
                root = ElementTree.fromstring(
                    data, parser=ElementTree.XMLParser(target=_ManifestBuilder())
                )
                if not any(
                    item.tag
                    == "{http://schemas.openxmlformats.org/package/2006/content-types}Override"
                    and item.get("PartName") == "/" + office[1]
                    and item.get("ContentType") == office[2]
                    for item in root
                ):
                    raise invalid_file("Office main document content type does not match extension")
        except (
            zipfile.BadZipFile,
            KeyError,
            RuntimeError,
            ElementTree.ParseError,
            NotImplementedError,
            OSError,
            ValueError,
            zlib.error,
        ) as exc:
            raise invalid_file("File is not a supported Office container") from exc
        return content
