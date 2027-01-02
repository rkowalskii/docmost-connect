"""Bounded, conflict-aware edits to an existing Docmost page document."""

from __future__ import annotations

import copy
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from .errors import DocmostConnectError
from .prosemirror import (
    MAX_DOCUMENT_BYTES,
    DocumentValidation,
    ProseMirrorValidationError,
    canonical_json,
    content_sha256,
    validate_document,
)

Path = Annotated[
    list[Annotated[int, Field(ge=0)]],
    Field(min_length=1, max_length=128),
]


class ReplaceTextEdit(BaseModel):
    """Replace a text node while retaining its marks and attributes."""

    operation: Literal["replace_text"]
    path: Path
    expected_text: str = Field(max_length=MAX_DOCUMENT_BYTES)
    new_text: str = Field(max_length=MAX_DOCUMENT_BYTES)


class ReplaceNodeEdit(BaseModel):
    """Replace an addressable block or table cell with caller-provided content."""

    operation: Literal["replace_node"]
    path: Path
    replacement: dict[str, Any]

    @model_validator(mode="after")
    def require_explicit_content(self) -> ReplaceNodeEdit:
        if "content" not in self.replacement:
            raise ValueError("replacement.content must be explicit")
        return self


class InsertBlock(BaseModel):
    operation: Literal["insert_block"]
    path: Path
    block: dict[str, Any]


class DeleteBlock(BaseModel):
    operation: Literal["delete_block"]
    path: Path
    confirm: Literal[True]


class MoveBlock(BaseModel):
    operation: Literal["move_block"]
    path: Path
    destination: int = Field(ge=0)


PatchEdit = Annotated[
    ReplaceTextEdit | ReplaceNodeEdit | InsertBlock | DeleteBlock | MoveBlock,
    Field(discriminator="operation"),
]


class PagePatch(BaseModel):
    """A compare-before-write set of non-overlapping document edits."""

    page_id: str = Field(min_length=1)
    expected_content_sha256: str = Field(pattern=r"^[0-9a-fA-F]{64}$")
    edits: list[PatchEdit] = Field(min_length=1, max_length=100)

    @field_validator("expected_content_sha256")
    @classmethod
    def normalize_hash(cls, value: str) -> str:
        return value.lower()

    @model_validator(mode="after")
    def validate_edits_are_bounded_and_disjoint(self) -> PagePatch:
        try:
            encoded = canonical_json({"edits": [edit.model_dump() for edit in self.edits]})
        except ProseMirrorValidationError as exc:
            raise ValueError("edits must be JSON-serializable") from exc
        if len(encoded) > MAX_DOCUMENT_BYTES:
            raise ValueError("patch exceeds the 10 MiB document limit")

        paths = [tuple(edit.path) for edit in self.edits]
        for index, path in enumerate(paths):
            for other in paths[index + 1 :]:
                if path[: len(other)] == other or other[: len(path)] == path:
                    raise ValueError("edit paths must not overlap")
        return self


def invalid_patch(message: str, *, details: dict[str, Any] | None = None) -> DocmostConnectError:
    return DocmostConnectError("INVALID_PAGE_PATCH", message, status_code=422, details=details)


def build_page_patch(source: object, payload: PagePatch | dict[str, Any]) -> DocumentValidation:
    """Apply ``patch`` to an independent copy of a page document.

    The content hash is checked before path traversal or copying, so a stale
    client cannot learn or accidentally modify a newer document version.
    """
    patch = payload if isinstance(payload, PagePatch) else PagePatch.model_validate(payload)
    if not isinstance(source, dict):
        raise invalid_patch("page content must be a JSON object")
    try:
        encoded = canonical_json(source)
    except ProseMirrorValidationError as exc:
        raise invalid_patch("page content must be JSON-serializable") from exc
    if len(encoded) > MAX_DOCUMENT_BYTES:
        raise invalid_patch("page content exceeds the 10 MiB document limit")

    if content_sha256(source) != patch.expected_content_sha256:
        raise DocmostConnectError(
            "PAGE_CONTENT_CONFLICT",
            "Page content has changed since it was read",
            status_code=409,
        )

    try:
        document = validate_document(source).content
    except ProseMirrorValidationError as exc:
        raise invalid_patch("source contains unsupported document content") from exc
    for edit in patch.edits:
        if isinstance(edit, (InsertBlock, DeleteBlock, MoveBlock)):
            if len(patch.edits) != 1 or len(edit.path) != 1:
                raise invalid_patch("use one top-level block operation per patch")
            blocks = document.get("content")
            index = edit.path[0]
            if (
                not isinstance(blocks, list)
                or index > len(blocks)
                or (index == len(blocks) and not isinstance(edit, InsertBlock))
            ):
                raise invalid_patch("invalid block index")
            if isinstance(edit, InsertBlock):
                if edit.block.get("type") not in (
                    "paragraph",
                    "heading",
                    "horizontalRule",
                    "subpages",
                    "itemsByLabel",
                    "recentlyUpdated",
                    "linkCard",
                ):
                    raise invalid_patch("unsupported new top-level block")
                blocks.insert(index, copy.deepcopy(edit.block))
            elif isinstance(edit, MoveBlock):
                if edit.destination >= len(blocks):
                    raise invalid_patch("invalid destination")
                blocks.insert(edit.destination, blocks.pop(index))
            else:
                blocks.pop(index)
            continue
        target = _resolve_path(document, edit.path)
        if isinstance(edit, ReplaceTextEdit):
            _replace_text(target, edit)
        else:
            _replace_node(target, edit)

    try:
        return validate_document(document, assign_missing_ids=False)
    except ProseMirrorValidationError as exc:
        raise invalid_patch("patched content is not a valid Docmost document") from exc


def _resolve_path(document: dict[str, Any], path: list[int]) -> dict[str, Any]:
    node: object = document
    for index in path:
        if not isinstance(node, dict):
            raise invalid_patch("edit path does not address a document node")
        children = node.get("content")
        if not isinstance(children, list) or index >= len(children):
            raise invalid_patch("edit path is outside page content")
        node = children[index]
    if not isinstance(node, dict):
        raise invalid_patch("edit path does not address a document node")
    return node


def _replace_text(target: dict[str, Any], edit: ReplaceTextEdit) -> None:
    if target.get("type") != "text":
        raise invalid_patch("replace_text requires a text node")
    if target.get("text") != edit.expected_text:
        raise DocmostConnectError(
            "PAGE_CONTENT_CONFLICT",
            "Text at the requested path has changed",
            status_code=409,
        )
    target["text"] = edit.new_text


def _replace_node(target: dict[str, Any], edit: ReplaceNodeEdit) -> None:
    allowed = {"paragraph", "tableCell", "tableHeader"}
    target_type = target.get("type")
    if target_type not in allowed:
        raise invalid_patch("replace_node requires a paragraph, tableCell, or tableHeader")
    if edit.replacement.get("type") != target_type:
        raise invalid_patch("replacement.type must match the targeted node type")

    replacement = copy.deepcopy(edit.replacement)
    replacement_attrs = replacement.get("attrs")
    if replacement_attrs is not None and not isinstance(replacement_attrs, dict):
        raise invalid_patch("replacement.attrs must be an object")
    existing_attrs = target.get("attrs")
    if existing_attrs is not None and not isinstance(existing_attrs, dict):
        raise invalid_patch("target attrs must be an object")

    attrs = copy.deepcopy(existing_attrs) if isinstance(existing_attrs, dict) else {}
    if isinstance(replacement_attrs, dict):
        attrs.update(replacement_attrs)
    if isinstance(existing_attrs, dict) and "id" in existing_attrs:
        attrs["id"] = existing_attrs["id"]
    if attrs:
        replacement["attrs"] = attrs
    else:
        replacement.pop("attrs", None)

    target.clear()
    target.update(replacement)
