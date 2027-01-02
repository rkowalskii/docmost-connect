"""Small, defensive boundary for Docmost ProseMirror documents.

This module deliberately validates the JSON *shape*, rather than attempting to
reimplement ProseMirror's content-expression validation.  The latter remains
the responsibility of the matching Docmost server schema.
"""

from __future__ import annotations

import copy
import hashlib
import json
import secrets
import string
from dataclasses import dataclass
from typing import Any

DOCUMENT_CONTRACT_VERSION = "0.99.0"
SUPPORTED_CONTRACTS = ("0.98.2", DOCUMENT_CONTRACT_VERSION)
MAX_DOCUMENT_BYTES = 10 * 1024 * 1024
MAX_DOCUMENT_DEPTH = 128
MAX_DOCUMENT_NODES = 100_000

# Shared subset of the verified Docmost editor schemas. Keeping this allow-list at the gateway boundary prevents
# arbitrary extension payloads from silently entering a page document.
NODE_TYPES = frozenset(
    {
        "doc",
        "text",
        "paragraph",
        "heading",
        "hardBreak",
        "blockquote",
        "bulletList",
        "orderedList",
        "listItem",
        "taskList",
        "taskItem",
        "codeBlock",
        "horizontalRule",
        "image",
        "table",
        "tableRow",
        "tableHeader",
        "tableCell",
        "callout",
        "details",
        "detailsSummary",
        "detailsContent",
        "columns",
        "column",
        "video",
        "audio",
        "pdf",
        "youtube",
        "pageBreak",
        "attachment",
        "embed",
        "mention",
        "status",
        "mathBlock",
        "mathInline",
        "drawio",
        "excalidraw",
        "subpages",
        "itemsByLabel",
        "recentlyUpdated",
        "linkCard",
        "linkMention",
        "tabs",
        "tab",
        "tabLabel",
        "tabPanel",
        "integrationCard",
        "integrationMention",
        "transclusionSource",
        "transclusionReference",
        "base",
        "footnotes",
        "footnote",
        "footnoteReference",
    }
)
MARK_TYPES = frozenset(
    {
        "bold",
        "italic",
        "strike",
        "code",
        "link",
        "underline",
        "highlight",
        "textStyle",
        "subscript",
        "superscript",
        "comment",
    }
)
ID_NODE_TYPES = frozenset({"paragraph", "heading", "tab", "transclusionSource"})
_ID_ALPHABET = string.ascii_lowercase

# Attribute names from the schema built by Docmost 0.98.2 and 0.99.0's collaboration.util.
# Values are preserved verbatim; rejecting unknown names prevents ProseMirror
# from silently dropping them during Node.fromJSON()/toJSON().
NODE_ATTRIBUTES: dict[str, frozenset[str]] = {node_type: frozenset() for node_type in NODE_TYPES}
NODE_ATTRIBUTES.update(
    {
        "paragraph": frozenset({"id", "indent", "textAlign"}),
        "codeBlock": frozenset({"language"}),
        "mention": frozenset(
            {"id", "label", "entityType", "entityId", "slugId", "creatorId", "anchorId"}
        ),
        "orderedList": frozenset({"start", "type"}),
        "heading": frozenset({"id", "indent", "textAlign", "level"}),
        "taskItem": frozenset({"checked"}),
        "mathInline": frozenset({"text"}),
        "mathBlock": frozenset({"text"}),
        "details": frozenset({"open"}),
        "tableCell": frozenset(
            {"colspan", "rowspan", "colwidth", "align", "backgroundColor", "backgroundColorName"}
        ),
        "tableHeader": frozenset(
            {"colspan", "rowspan", "colwidth", "align", "backgroundColor", "backgroundColorName"}
        ),
        "youtube": frozenset({"src", "start", "width", "height"}),
        "image": frozenset(
            {
                "src",
                "href",
                "alt",
                "attachmentId",
                "width",
                "height",
                "align",
                "size",
                "aspectRatio",
                "placeholder",
            }
        ),
        "video": frozenset(
            {
                "src",
                "alt",
                "attachmentId",
                "width",
                "height",
                "size",
                "align",
                "aspectRatio",
                "placeholder",
            }
        ),
        "audio": frozenset({"src", "attachmentId", "size", "placeholder"}),
        "pdf": frozenset({"src", "name", "attachmentId", "size", "width", "height", "placeholder"}),
        "callout": frozenset({"type", "icon"}),
        "attachment": frozenset({"url", "name", "mime", "attachmentId", "size", "placeholder"}),
        "drawio": frozenset(
            {
                "src",
                "title",
                "alt",
                "attachmentId",
                "width",
                "height",
                "size",
                "aspectRatio",
                "align",
            }
        ),
        "excalidraw": frozenset(
            {
                "src",
                "title",
                "alt",
                "attachmentId",
                "width",
                "height",
                "size",
                "aspectRatio",
                "align",
            }
        ),
        "embed": frozenset({"src", "provider", "align", "width", "height"}),
        "columns": frozenset({"layout", "widthMode"}),
        "column": frozenset({"width"}),
        "subpages": frozenset({"sortBy", "heading", "hideHeading"}),
        "itemsByLabel": frozenset(
            [
                "labels",
                "match",
                "excludeLabels",
                "scope",
                "spaceIds",
                "sortBy",
                "sortDirection",
                "limit",
                "heading",
                "showLabels",
                "showSpace",
                "excludeCurrentPage",
            ]
        ),
        "recentlyUpdated": frozenset(
            [
                "labels",
                "match",
                "excludeLabels",
                "scope",
                "spaceIds",
                "excludeSpaceIds",
                "limit",
                "hideHeading",
            ]
        ),
        "linkCard": frozenset(["url", "title", "description", "image", "icon"]),
        "linkMention": frozenset(["url", "title", "description", "image", "icon"]),
        "tab": frozenset({"id"}),
        "integrationCard": frozenset({"url", "provider"}),
        "integrationMention": frozenset({"url", "provider"}),
        "status": frozenset({"text", "color"}),
        "transclusionSource": frozenset({"id"}),
        "transclusionReference": frozenset({"sourcePageId", "transclusionId"}),
        "base": frozenset({"pageId", "pendingKey"}),
        "footnotes": frozenset({"class"}),
        "footnote": frozenset({"id", "data-id"}),
        "footnoteReference": frozenset({"class", "data-id", "referenceNumber", "href"}),
    }
)
# Docmost 0.96 enables Tiptap TextDirection with direction='auto', which adds
# dir to every node schema except text.
NODE_ATTRIBUTES = {
    node_type: attributes | frozenset({"dir"}) if node_type != "text" else attributes
    for node_type, attributes in NODE_ATTRIBUTES.items()
}
MARK_ATTRIBUTES: dict[str, frozenset[str]] = {mark_type: frozenset() for mark_type in MARK_TYPES}
MARK_ATTRIBUTES.update(
    {
        "link": frozenset(
            {"href", "target", "rel", "class", "title", "internal", "integrationProvider"}
        ),
        "textStyle": frozenset({"color"}),
        "comment": frozenset({"commentId", "resolved"}),
        "highlight": frozenset({"color", "colorName"}),
    }
)


class ProseMirrorValidationError(ValueError):
    """The document is not safe to send to the Docmost JSON endpoint."""


@dataclass(frozen=True)
class DocumentValidation:
    content: dict[str, Any]
    content_sha256: str
    byte_size: int
    node_count: int
    missing_id_paths: tuple[str, ...]
    assigned_id_count: int = 0


def canonical_json(document: dict[str, Any]) -> bytes:
    """Serialize JSON deterministically for compare-before-write hashes."""
    try:
        return json.dumps(
            document,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ProseMirrorValidationError("content must be JSON-serializable") from exc


def content_sha256(document: dict[str, Any]) -> str:
    return hashlib.sha256(canonical_json(document)).hexdigest()


def validate_document(content: object, *, assign_missing_ids: bool = False) -> DocumentValidation:
    """Validate and optionally enrich a Docmost JSON document.

    The returned content is an independent deep copy, so callers can safely
    hand it to an HTTP client without mutating their Pydantic input model.
    """
    if not isinstance(content, dict):
        raise ProseMirrorValidationError("content must be a JSON object, not a JSON string")
    document = copy.deepcopy(content)
    encoded = canonical_json(document)
    if len(encoded) > MAX_DOCUMENT_BYTES:
        raise ProseMirrorValidationError("content exceeds the 10 MiB document limit")
    if document.get("type") != "doc":
        raise ProseMirrorValidationError("content root must have type 'doc'")
    root_content = document.get("content")
    if not isinstance(root_content, list) or not root_content:
        raise ProseMirrorValidationError("content root must contain at least one block")

    node_count = 0
    missing_ids: list[str] = []
    seen_ids: set[str] = set()
    assigned = 0

    def visit(node: object, path: str, depth: int) -> None:
        nonlocal node_count, assigned
        if depth > MAX_DOCUMENT_DEPTH:
            raise ProseMirrorValidationError("content exceeds the maximum nesting depth of 128")
        if not isinstance(node, dict):
            raise ProseMirrorValidationError(f"{path} must be an object")
        unknown_fields = node.keys() - {"type", "attrs", "content", "marks", "text"}
        if unknown_fields:
            raise ProseMirrorValidationError(
                f"{path} contains unsupported fields: {', '.join(sorted(unknown_fields))}"
            )
        node_count += 1
        if node_count > MAX_DOCUMENT_NODES:
            raise ProseMirrorValidationError("content exceeds the maximum of 100000 nodes")
        node_type = node.get("type")
        if not isinstance(node_type, str) or node_type not in NODE_TYPES:
            raise ProseMirrorValidationError(f"{path}.type is not a supported Docmost node")
        attrs = node.get("attrs")
        if attrs is not None and not isinstance(attrs, dict):
            raise ProseMirrorValidationError(f"{path}.attrs must be an object")
        if isinstance(attrs, dict):
            unknown_attrs = attrs.keys() - NODE_ATTRIBUTES[node_type]
            if unknown_attrs:
                raise ProseMirrorValidationError(
                    f"{path}.attrs contains unsupported attributes: "
                    f"{', '.join(sorted(unknown_attrs))}"
                )
        if node_type == "text":
            if not isinstance(node.get("text"), str):
                raise ProseMirrorValidationError(f"{path}.text must be a string")
        elif "text" in node:
            raise ProseMirrorValidationError(f"{path}.text is only valid for text nodes")

        if node_type in ID_NODE_TYPES:
            identifier = attrs.get("id") if attrs is not None else None
            if attrs is None and assign_missing_ids:
                attrs = {}
                node["attrs"] = attrs
            if identifier is None or identifier == "":
                missing_ids.append(path)
                if assign_missing_ids:
                    identifier = _new_id(seen_ids)
                    attrs["id"] = identifier
                    assigned += 1
            if identifier is not None and identifier != "":
                if not isinstance(identifier, str):
                    raise ProseMirrorValidationError(f"{path}.attrs.id must be a string")
                if identifier in seen_ids:
                    raise ProseMirrorValidationError(f"duplicate attrs.id: {identifier}")
                seen_ids.add(identifier)

        marks = node.get("marks")
        if marks is not None:
            if node_type != "text":
                raise ProseMirrorValidationError(f"{path}.marks are only valid for text nodes")
            if not isinstance(marks, list):
                raise ProseMirrorValidationError(f"{path}.marks must be an array")
            for mark_index, mark in enumerate(marks):
                if not isinstance(mark, dict):
                    raise ProseMirrorValidationError(
                        f"{path}.marks[{mark_index}] must be an object"
                    )
                unknown_mark_fields = mark.keys() - {"type", "attrs"}
                if unknown_mark_fields:
                    raise ProseMirrorValidationError(
                        f"{path}.marks[{mark_index}] contains unsupported fields: "
                        f"{', '.join(sorted(unknown_mark_fields))}"
                    )
                mark_type = mark.get("type")
                if not isinstance(mark_type, str) or mark_type not in MARK_TYPES:
                    raise ProseMirrorValidationError(
                        f"{path}.marks[{mark_index}].type is not a supported Docmost mark"
                    )
                mark_attrs = mark.get("attrs")
                if mark_attrs is not None and not isinstance(mark_attrs, dict):
                    raise ProseMirrorValidationError(
                        f"{path}.marks[{mark_index}].attrs must be an object"
                    )
                if isinstance(mark_attrs, dict):
                    unknown_mark_attrs = mark_attrs.keys() - MARK_ATTRIBUTES[mark_type]
                    if unknown_mark_attrs:
                        raise ProseMirrorValidationError(
                            f"{path}.marks[{mark_index}].attrs contains unsupported attributes: "
                            f"{', '.join(sorted(unknown_mark_attrs))}"
                        )
                _validate_mark_attributes(
                    mark_type, mark_attrs or {}, f"{path}.marks[{mark_index}]"
                )
        children = node.get("content")
        if node_type == "text" and children is not None:
            raise ProseMirrorValidationError(f"{path}.content is not valid for text nodes")
        if children is not None:
            if not isinstance(children, list):
                raise ProseMirrorValidationError(f"{path}.content must be an array")
            for index, child in enumerate(children):
                visit(child, f"{path}.content[{index}]", depth + 1)

        _validate_node_attributes(node_type, attrs or {}, path)

    visit(document, "content", 0)
    encoded = canonical_json(document)
    # Assignment has a small but measurable effect, so check the actual outgoing body.
    if len(encoded) > MAX_DOCUMENT_BYTES:
        raise ProseMirrorValidationError("content exceeds the 10 MiB document limit")
    return DocumentValidation(
        content=document,
        content_sha256=hashlib.sha256(encoded).hexdigest(),
        byte_size=len(encoded),
        node_count=node_count,
        missing_id_paths=tuple(missing_ids),
        assigned_id_count=assigned,
    )


def _new_id(existing: set[str]) -> str:
    while True:
        candidate = "".join(secrets.choice(_ID_ALPHABET) for _ in range(12))
        if candidate not in existing:
            return candidate


def _optional_string(attrs: dict[str, Any], name: str, path: str) -> None:
    value = attrs.get(name)
    if value is not None and not isinstance(value, str):
        raise ProseMirrorValidationError(f"{path}.attrs.{name} must be a string or null")


def _optional_number(attrs: dict[str, Any], name: str, path: str) -> None:
    value = attrs.get(name)
    if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float))):
        raise ProseMirrorValidationError(f"{path}.attrs.{name} must be a number or null")


def _optional_string_or_number(attrs: dict[str, Any], name: str, path: str) -> None:
    value = attrs.get(name)
    if value is not None and (isinstance(value, bool) or not isinstance(value, (str, int, float))):
        raise ProseMirrorValidationError(f"{path}.attrs.{name} must be a string, number, or null")


def _validate_node_attributes(node_type: str, attrs: dict[str, Any], path: str) -> None:
    if (
        "dir" in attrs
        and attrs["dir"] is not None
        and (not isinstance(attrs["dir"], str) or attrs["dir"] not in {"auto", "ltr", "rtl"})
    ):
        raise ProseMirrorValidationError(f"{path}.attrs.dir is not supported")
    if node_type in ("linkCard", "linkMention"):
        for key in ("url", "title", "description", "image", "icon"):
            _optional_string(attrs, key, path)
        if not (attrs.get("url") or "").lower().startswith(("https://", "http://")):
            raise ProseMirrorValidationError(f"{path} requires an HTTP(S) URL")
    if node_type in ("subpages", "itemsByLabel", "recentlyUpdated"):
        _optional_string(attrs, "heading", path)
        for key in ("hideHeading", "showLabels", "showSpace", "excludeCurrentPage"):
            if key in attrs and not isinstance(attrs[key], bool):
                raise ProseMirrorValidationError(f"{path}.{key} must be boolean")
        for key in ("labels", "excludeLabels", "spaceIds", "excludeSpaceIds"):
            values = attrs.get(key, [])
            if (
                not isinstance(values, list)
                or len(values) > 100
                or not all(
                    isinstance(x, str)
                    and 0 < len(x) <= (256 if node_type == "recentlyUpdated" else 100)
                    for x in values
                )
            ):
                raise ProseMirrorValidationError(f"{path}.{key} invalid filters")
        if node_type == "itemsByLabel" and (
            attrs.get("sortBy", "title") not in ("title", "updatedAt", "createdAt")
            or attrs.get("sortDirection", "asc") not in ("asc", "desc")
        ):
            raise ProseMirrorValidationError(f"{path} invalid report ordering")
        limit = attrs.get("limit", 1)
        if type(limit) is not int or not 1 <= limit <= (
            200 if node_type == "recentlyUpdated" else 500
        ):
            raise ProseMirrorValidationError(f"{path} invalid limit")
        if attrs.get("match", "any") not in ("any", "all") or attrs.get("scope", "current") not in (
            "current",
            "workspace",
            "spaces",
        ):
            raise ProseMirrorValidationError(f"{path} invalid scope or match")
    string_attributes = {
        "codeBlock": ("language",),
        "mention": ("id", "label", "entityType", "entityId", "slugId", "creatorId", "anchorId"),
        "youtube": ("src",),
        "image": ("href", "src", "alt", "attachmentId"),
        "video": ("src", "alt", "attachmentId"),
        "audio": ("src", "attachmentId"),
        "pdf": ("src", "name", "attachmentId"),
        "attachment": ("url", "name", "mime", "attachmentId", "placeholder"),
        "drawio": ("src", "title", "alt", "attachmentId"),
        "excalidraw": ("src", "title", "alt", "attachmentId"),
        "embed": ("src", "provider"),
        "integrationCard": ("url", "provider"),
        "integrationMention": ("url", "provider"),
        "footnotes": ("class",),
        "footnote": ("id", "data-id"),
        "footnoteReference": ("class", "data-id", "referenceNumber", "href"),
    }
    for name in string_attributes.get(node_type, ()):
        _optional_string(attrs, name, path)
    if node_type in {"mathBlock", "mathInline", "status"}:
        _optional_string(attrs, "text", path)
    if node_type == "status" and attrs.get("color", "gray") not in {
        "gray",
        "blue",
        "green",
        "yellow",
        "red",
        "purple",
    }:
        raise ProseMirrorValidationError(f"{path}.attrs.color is not a supported status color")
    if node_type == "callout":
        if attrs.get("type", "info") not in {
            "default",
            "info",
            "note",
            "success",
            "warning",
            "danger",
        }:
            raise ProseMirrorValidationError(f"{path}.attrs.type is not a supported callout type")
        _optional_string(attrs, "icon", path)
    if node_type == "details" and "open" in attrs and not isinstance(attrs["open"], bool):
        raise ProseMirrorValidationError(f"{path}.attrs.open must be a boolean")
    if node_type in {"paragraph", "heading"} and attrs.get("textAlign") not in {
        None,
        "left",
        "center",
        "right",
        "justify",
    }:
        raise ProseMirrorValidationError(f"{path}.attrs.textAlign is not supported")
    if node_type in {"paragraph", "heading"} and type(attrs.get("indent", 0)) is not int:
        raise ProseMirrorValidationError(f"{path}.attrs.indent must be an integer")
    if node_type == "heading" and type(attrs.get("level", 1)) is not int:
        raise ProseMirrorValidationError(f"{path}.attrs.level must be an integer")
    if node_type == "heading" and attrs.get("level", 1) not in {1, 2, 3, 4, 5, 6}:
        raise ProseMirrorValidationError(f"{path}.attrs.level must be between 1 and 6")
    if node_type in {"tableCell", "tableHeader"}:
        for name in ("colspan", "rowspan"):
            value = attrs.get(name, 1)
            if type(value) is not int or value < 1:
                raise ProseMirrorValidationError(f"{path}.attrs.{name} must be a positive integer")
        colwidth = attrs.get("colwidth")
        if colwidth is not None and (
            not isinstance(colwidth, list)
            or any(type(value) is not int or value < 1 for value in colwidth)
        ):
            raise ProseMirrorValidationError(
                f"{path}.attrs.colwidth must be null or an array of positive integers"
            )
        for name in ("backgroundColor", "backgroundColorName"):
            _optional_string(attrs, name, path)
        _optional_string(attrs, "align", path)
    if node_type == "orderedList":
        start = attrs.get("start", 1)
        if type(start) is not int or start < 1:
            raise ProseMirrorValidationError(f"{path}.attrs.start must be a positive integer")
        _optional_string(attrs, "type", path)
    if node_type == "taskItem" and "checked" in attrs and not isinstance(attrs["checked"], bool):
        raise ProseMirrorValidationError(f"{path}.attrs.checked must be a boolean")
    if node_type == "columns":
        if attrs.get("layout", "two_equal") not in {
            "two_equal",
            "two_left_sidebar",
            "two_right_sidebar",
            "three_equal",
            "three_left_wide",
            "three_right_wide",
            "three_with_sidebars",
            "four_equal",
            "five_equal",
        }:
            raise ProseMirrorValidationError(f"{path}.attrs.layout is not supported")
        if attrs.get("widthMode", "normal") not in {"normal", "wide"}:
            raise ProseMirrorValidationError(f"{path}.attrs.widthMode is not supported")
    if node_type == "column":
        _optional_number(attrs, "width", path)
    if node_type == "subpages" and attrs.get("sortBy", "default") not in {
        "default",
        "title-asc",
        "recent",
    }:
        raise ProseMirrorValidationError(f"{path}.attrs.sortBy is not supported")
    if node_type in {"image", "video", "drawio", "excalidraw"}:
        _optional_string_or_number(attrs, "width", path)
        for name in ("height", "size", "aspectRatio"):
            _optional_number(attrs, name, path)
        if attrs.get("align", "center") not in {"left", "center", "right"}:
            raise ProseMirrorValidationError(f"{path}.attrs.align is not supported")
        placeholder = attrs.get("placeholder")
        if placeholder is not None and not isinstance(placeholder, dict):
            raise ProseMirrorValidationError(f"{path}.attrs.placeholder must be an object or null")
    if node_type in {"audio", "pdf"}:
        _optional_number(attrs, "size", path)
        placeholder = attrs.get("placeholder")
        if placeholder is not None and not isinstance(placeholder, dict):
            raise ProseMirrorValidationError(f"{path}.attrs.placeholder must be an object or null")
    if node_type in {"pdf", "embed", "youtube"}:
        for name in ("width", "height"):
            _optional_number(attrs, name, path)
    if node_type == "youtube":
        _optional_number(attrs, "start", path)
    if node_type == "embed" and attrs.get("align", "center") not in {
        "left",
        "center",
        "right",
    }:
        raise ProseMirrorValidationError(f"{path}.attrs.align is not supported")
    if node_type == "base":
        _optional_string(attrs, "pageId", path)
        _optional_string(attrs, "pendingKey", path)
    if node_type == "transclusionReference":
        _optional_string(attrs, "sourcePageId", path)
        _optional_string(attrs, "transclusionId", path)


def _validate_mark_attributes(mark_type: str, attrs: dict[str, Any], path: str) -> None:
    if mark_type == "link":
        for name in ("href", "target", "rel", "class", "title", "integrationProvider"):
            _optional_string(attrs, name, path)
        if "internal" in attrs and not isinstance(attrs["internal"], bool):
            raise ProseMirrorValidationError(f"{path}.attrs.internal must be a boolean")
    if mark_type == "highlight":
        _optional_string(attrs, "color", path)
        _optional_string(attrs, "colorName", path)
    if mark_type == "textStyle":
        _optional_string(attrs, "color", path)
    if mark_type == "comment":
        _optional_string(attrs, "commentId", path)
        if "resolved" in attrs and not isinstance(attrs["resolved"], bool):
            raise ProseMirrorValidationError(f"{path}.attrs.resolved must be a boolean")
