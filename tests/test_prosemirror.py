from __future__ import annotations

import pytest
from pydantic import ValidationError

from docmost_connect.models import DraftCreateJson, PageJsonUpdate
from docmost_connect.prosemirror import (
    MARK_TYPES,
    MAX_DOCUMENT_DEPTH,
    NODE_TYPES,
    ProseMirrorValidationError,
    content_sha256,
    validate_document,
)


@pytest.mark.parametrize("provider", [None, "github"])
def test_docmost097_link_integration_provider_is_preserved(provider) -> None:
    source = {
        "type": "doc",
        "content": [
            {
                "type": "paragraph",
                "content": [
                    {
                        "type": "text",
                        "text": "Link",
                        "marks": [
                            {
                                "type": "link",
                                "attrs": {
                                    "href": "https://example.test",
                                    "integrationProvider": provider,
                                },
                            }
                        ],
                    },
                ],
            }
        ],
    }
    assert validate_document(source).content == source


def test_docmost097_link_integration_provider_rejects_invalid_type() -> None:
    source = {
        "type": "doc",
        "content": [
            {
                "type": "paragraph",
                "content": [
                    {
                        "type": "text",
                        "text": "Link",
                        "marks": [
                            {
                                "type": "link",
                                "attrs": {
                                    "href": "https://example.test",
                                    "integrationProvider": 42,
                                },
                            }
                        ],
                    },
                ],
            }
        ],
    }
    with pytest.raises(ProseMirrorValidationError):
        validate_document(source)


def document() -> dict[str, object]:
    return {
        "type": "doc",
        "content": [
            {
                "type": "paragraph",
                "content": [
                    {
                        "type": "text",
                        "text": "Hello",
                        "marks": [
                            {"type": "bold"},
                            {"type": "underline"},
                            {"type": "highlight", "attrs": {"color": "#fde68a"}},
                            {"type": "textStyle", "attrs": {"color": "#dc2626"}},
                        ],
                    }
                ],
            }
        ],
    }


def test_hash_is_canonical_across_key_order() -> None:
    first = document()
    second = {"content": first["content"], "type": "doc"}
    assert content_sha256(first) == content_sha256(second)


def test_validation_supports_rich_nodes_and_marks() -> None:
    rich = {
        "type": "doc",
        "content": [
            {"type": "callout", "attrs": {"type": "info"}, "content": [{"type": "paragraph"}]},
            {
                "type": "details",
                "content": [{"type": "detailsSummary"}, {"type": "detailsContent"}],
            },
            {
                "type": "table",
                "content": [
                    {
                        "type": "tableRow",
                        "content": [
                            {
                                "type": "tableCell",
                                "attrs": {"backgroundColor": "red"},
                                "content": [{"type": "paragraph"}],
                            }
                        ],
                    }
                ],
            },
            {
                "type": "columns",
                "content": [
                    {
                        "type": "column",
                        "content": [
                            {"type": "status", "attrs": {"text": "Ready", "color": "green"}}
                        ],
                    }
                ],
            },
            {"type": "mathBlock", "attrs": {"text": "x^2"}},
            {"type": "attachment", "attrs": {"url": "https://example.test/x"}},
            {"type": "transclusionSource"},
            {
                "type": "transclusionReference",
                "attrs": {"sourcePageId": "page", "transclusionId": "reference"},
            },
            {"type": "base", "attrs": {"pageId": "base-page"}},
        ],
    }
    result = validate_document(rich)
    assert result.node_count > 10
    assert len(result.missing_id_paths) == 3


def test_validation_supports_docmost_096_footnotes() -> None:
    footnotes = {
        "type": "doc",
        "attrs": {"dir": "auto"},
        "content": [
            {
                "type": "paragraph",
                "attrs": {"dir": "ltr"},
                "content": [
                    {"type": "text", "text": "Text"},
                    {
                        "type": "footnoteReference",
                        "attrs": {
                            "class": "footnote-ref",
                            "data-id": "note-1",
                            "referenceNumber": "1",
                            "href": "#fn:1",
                        },
                    },
                ],
            },
            {
                "type": "footnotes",
                "attrs": {"class": "footnotes", "dir": "auto"},
                "content": [
                    {
                        "type": "footnote",
                        "attrs": {"id": "fn:1", "data-id": "note-1"},
                        "content": [{"type": "paragraph"}],
                    }
                ],
            },
        ],
    }
    assert validate_document(footnotes).node_count == 7

    footnotes["content"][0]["attrs"]["dir"] = "diagonal"
    with pytest.raises(ProseMirrorValidationError, match="attrs.dir"):
        validate_document(footnotes)


def test_validation_supports_docmost_097_tabs_and_subpages_sorting() -> None:
    document_with_tabs = {
        "type": "doc",
        "content": [
            {
                "type": "tabs",
                "content": [
                    {
                        "type": "tab",
                        "attrs": {"id": "preserved-tab"},
                        "content": [
                            {
                                "type": "tabLabel",
                                "content": [{"type": "text", "text": "Overview"}],
                            },
                            {
                                "type": "tabPanel",
                                "content": [{"type": "paragraph", "attrs": {"id": "panel-copy"}}],
                            },
                        ],
                    }
                ],
            },
            {"type": "subpages", "attrs": {"sortBy": "title-asc"}},
        ],
    }

    result = validate_document(document_with_tabs, assign_missing_ids=True)
    tab = result.content["content"][0]["content"][0]
    assert tab["attrs"]["id"] == "preserved-tab"
    assert result.assigned_id_count == 0


def test_validation_assigns_missing_tab_ids_and_rejects_invalid_tab_attributes() -> None:
    tab_without_id = {
        "type": "doc",
        "content": [
            {
                "type": "tabs",
                "content": [
                    {
                        "type": "tab",
                        "attrs": {"id": ""},
                        "content": [
                            {"type": "tabLabel", "content": [{"type": "text", "text": "One"}]},
                            {
                                "type": "tabPanel",
                                "content": [{"type": "paragraph", "attrs": {"id": "panel-copy"}}],
                            },
                        ],
                    }
                ],
            }
        ],
    }
    result = validate_document(tab_without_id, assign_missing_ids=True)
    identifier = result.content["content"][0]["content"][0]["attrs"]["id"]
    assert isinstance(identifier, str) and len(identifier) == 12 and identifier.islower()
    assert result.assigned_id_count == 1

    with pytest.raises(ProseMirrorValidationError, match="unsupported attributes"):
        validate_document(
            {
                "type": "doc",
                "content": [
                    {"type": "tabs", "attrs": {"selected": 0}, "content": []},
                ],
            }
        )


@pytest.mark.parametrize("sort_by", ["alphabetical", "title-desc", 1, None])
def test_validation_rejects_unsupported_subpages_sorting(sort_by: object) -> None:
    with pytest.raises(ProseMirrorValidationError, match="attrs.sortBy"):
        validate_document(
            {
                "type": "doc",
                "content": [{"type": "subpages", "attrs": {"sortBy": sort_by}}],
            }
        )


def test_validation_rejects_bad_root_unknown_types_and_duplicate_ids() -> None:
    with pytest.raises(ProseMirrorValidationError, match="JSON object"):
        validate_document('{"type":"doc"}')
    with pytest.raises(ProseMirrorValidationError, match="root"):
        validate_document({"type": "paragraph", "content": [{}]})
    with pytest.raises(ProseMirrorValidationError, match="supported Docmost node"):
        validate_document({"type": "doc", "content": [{"type": "evil"}]})
    with pytest.raises(ProseMirrorValidationError, match="duplicate"):
        validate_document(
            {
                "type": "doc",
                "content": [
                    {"type": "paragraph", "attrs": {"id": "same"}},
                    {"type": "heading", "attrs": {"id": "same"}},
                ],
            }
        )


def test_validation_rejects_non_prosemirror_fields() -> None:
    with pytest.raises(ProseMirrorValidationError, match="unsupported fields"):
        validate_document(
            {"type": "doc", "content": [{"type": "paragraph", "payload": "unexpected"}]}
        )
    with pytest.raises(ProseMirrorValidationError, match="unsupported fields"):
        validate_document(
            {
                "type": "doc",
                "content": [
                    {
                        "type": "paragraph",
                        "content": [
                            {
                                "type": "text",
                                "text": "x",
                                "marks": [{"type": "bold", "content": []}],
                            }
                        ],
                    }
                ],
            }
        )


def test_enrichment_assigns_ids_without_changing_existing_ids() -> None:
    source = document()
    source["content"][0]["attrs"] = {"id": "preserved"}  # type: ignore[index]
    result = validate_document(source, assign_missing_ids=True)
    assert result.assigned_id_count == 0
    assert result.content["content"][0]["attrs"]["id"] == "preserved"
    created = DraftCreateJson(title="JSON", space_id="space", content=document())
    enriched = validate_document(created.content, assign_missing_ids=True)
    identifier = enriched.content["content"][0]["attrs"]["id"]
    assert isinstance(identifier, str) and len(identifier) == 12 and identifier.islower()


def test_json_models_require_an_object_and_sha() -> None:
    with pytest.raises(ValidationError):
        DraftCreateJson(title="x", space_id="x", content='{"type":"doc"}')  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        PageJsonUpdate(page_id="x", content=document(), expected_content_sha256="not-a-hash")


def test_depth_limit() -> None:
    nested: dict[str, object] = {"type": "paragraph"}
    cursor = nested
    for _ in range(MAX_DOCUMENT_DEPTH + 1):
        child: dict[str, object] = {"type": "paragraph"}
        cursor["content"] = [child]
        cursor = child
    with pytest.raises(ProseMirrorValidationError, match="nesting"):
        validate_document({"type": "doc", "content": [nested]})


def test_contract_lists_all_supported_nodes_and_marks() -> None:
    assert NODE_TYPES == {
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
        "linkCard",
        "linkMention",
        "itemsByLabel",
        "recentlyUpdated",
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
    assert MARK_TYPES == {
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


def test_validation_rejects_non_finite_values_and_bad_rich_attributes() -> None:
    with pytest.raises(ProseMirrorValidationError, match="JSON-serializable"):
        validate_document(
            {"type": "doc", "content": [{"type": "paragraph", "attrs": {"value": float("nan")}}]}
        )
    with pytest.raises(ProseMirrorValidationError, match="status color"):
        validate_document(
            {
                "type": "doc",
                "content": [{"type": "status", "attrs": {"text": "x", "color": "orange"}}],
            }
        )
    with pytest.raises(ProseMirrorValidationError, match="unsupported attributes"):
        validate_document(
            {
                "type": "doc",
                "content": [
                    {
                        "type": "paragraph",
                        "content": [
                            {
                                "type": "text",
                                "text": "x",
                                "marks": [{"type": "link", "attrs": {"bogus": True}}],
                            }
                        ],
                    }
                ],
            }
        )


def test_validation_rejects_attributes_docmost_would_silently_drop() -> None:
    with pytest.raises(ProseMirrorValidationError, match="unsupported attributes"):
        validate_document(
            {
                "type": "doc",
                "content": [
                    {
                        "type": "paragraph",
                        "content": [{"type": "text", "text": "x", "attrs": {"bogus": 1}}],
                    }
                ],
            }
        )


@pytest.mark.parametrize(
    "node",
    [
        {"type": "paragraph", "attrs": {"indent": True}},
        {"type": "heading", "attrs": {"level": True}},
        {"type": "orderedList", "attrs": {"start": True}},
        {"type": "tableCell", "attrs": {"colspan": True}},
        {"type": "tableHeader", "attrs": {"colwidth": [True]}},
    ],
)
def test_boolean_is_not_accepted_as_an_integer_attribute(node: dict[str, object]) -> None:
    with pytest.raises(ProseMirrorValidationError):
        validate_document({"type": "doc", "content": [node]})


def test_repeated_mention_identity_is_not_a_unique_node_id() -> None:
    validate_document(
        {
            "type": "doc",
            "content": [
                {"type": "mention", "attrs": {"id": "same-user"}},
                {"type": "mention", "attrs": {"id": "same-user"}},
            ],
        }
    )


def test_node_and_size_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    from docmost_connect import prosemirror

    monkeypatch.setattr(prosemirror, "MAX_DOCUMENT_NODES", 2)
    with pytest.raises(ProseMirrorValidationError, match="maximum of"):
        validate_document(
            {"type": "doc", "content": [{"type": "paragraph"}, {"type": "paragraph"}]}
        )

    monkeypatch.setattr(prosemirror, "MAX_DOCUMENT_NODES", 100_000)
    monkeypatch.setattr(prosemirror, "MAX_DOCUMENT_BYTES", 30)
    with pytest.raises(ProseMirrorValidationError, match="10 MiB"):
        validate_document(document())
