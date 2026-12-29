from __future__ import annotations

import copy

import pytest
from pydantic import ValidationError

from docmost_connect.errors import DocmostConnectError
from docmost_connect.page_patch import PagePatch, build_page_patch
from docmost_connect.prosemirror import content_sha256


def document() -> dict[str, object]:
    return {
        "type": "doc",
        "content": [
            {
                "type": "paragraph",
                "attrs": {"id": "opening", "textAlign": "center"},
                "content": [
                    {
                        "type": "text",
                        "text": "Before",
                        "marks": [{"type": "bold"}, {"type": "link", "attrs": {"href": "x"}}],
                    }
                ],
            },
            {
                "type": "table",
                "content": [
                    {
                        "type": "tableRow",
                        "content": [
                            {
                                "type": "tableCell",
                                "attrs": {"colspan": 1, "colwidth": [180], "align": "right"},
                                "content": [
                                    {
                                        "type": "paragraph",
                                        "attrs": {"id": "cell-copy"},
                                        "content": [{"type": "text", "text": "Cell"}],
                                    }
                                ],
                            },
                            {
                                "type": "tableHeader",
                                "attrs": {"colspan": 1, "backgroundColor": "#ccc"},
                                "content": [{"type": "paragraph", "content": [{"type": "text", "text": "Head"}]}],
                            },
                        ],
                    }
                ],
            },
        ],
    }


def patch(source: dict[str, object], edits: list[dict[str, object]]) -> PagePatch:
    return PagePatch(page_id="page", expected_content_sha256=content_sha256(source), edits=edits)


def test_replaces_text_without_changing_marks_or_source() -> None:
    source = document()
    original = copy.deepcopy(source)
    result = build_page_patch(
        source,
        patch(source, [{"operation": "replace_text", "path": [0, 0], "expected_text": "Before", "new_text": "After"}]),
    )
    text = result.content["content"][0]["content"][0]
    assert text["text"] == "After"
    assert text["marks"] == original["content"][0]["content"][0]["marks"]
    assert source == original


def test_patch_does_not_assign_ids_to_unrelated_sparse_nodes() -> None:
    source = document()
    source["content"].append({"type": "paragraph", "content": [{"type": "text", "text": "Untouched"}]})
    result = build_page_patch(
        source,
        patch(
            source,
            [
                {
                    "operation": "replace_text",
                    "path": [0, 0],
                    "expected_text": "Before",
                    "new_text": "After",
                }
            ],
        ),
    )
    untouched = result.content["content"][2]
    assert untouched == source["content"][2]
    assert "attrs" not in untouched
    assert result.assigned_id_count == 0
    assert "content.content[2]" in result.missing_id_paths


def test_replaces_table_cell_and_preserves_existing_attrs_and_unrelated_cell() -> None:
    source = document()
    result = build_page_patch(
        source,
        patch(
            source,
            [
                {
                    "operation": "replace_node",
                    "path": [1, 0, 0],
                    "replacement": {
                        "type": "tableCell",
                        "attrs": {"colspan": 2},
                        "content": [{"type": "paragraph", "content": [{"type": "text", "text": "Updated"}]}],
                    },
                }
            ],
        ),
    )
    row = result.content["content"][1]["content"][0]
    cell, header = row["content"]
    assert cell["attrs"] == {"colspan": 2, "colwidth": [180], "align": "right"}
    assert cell["content"][0]["content"][0]["text"] == "Updated"
    assert header["attrs"] == {"colspan": 1, "backgroundColor": "#ccc"}
    assert header["content"][0]["content"][0]["text"] == "Head"


def test_replacement_cannot_change_existing_node_id() -> None:
    source = document()
    result = build_page_patch(
        source,
        patch(
            source,
            [
                {
                    "operation": "replace_node",
                    "path": [0],
                    "replacement": {
                        "type": "paragraph",
                        "attrs": {"id": "attacker", "textAlign": "left"},
                        "content": [{"type": "text", "text": "Changed"}],
                    },
                }
            ],
        ),
    )
    assert result.content["content"][0]["attrs"] == {"id": "opening", "textAlign": "left"}


def test_hash_is_checked_before_paths_and_text_conflicts_do_not_mutate_source() -> None:
    source = document()
    original = copy.deepcopy(source)
    stale = PagePatch(
        page_id="page",
        expected_content_sha256="0" * 64,
        edits=[{"operation": "replace_text", "path": [999], "expected_text": "x", "new_text": "y"}],
    )
    with pytest.raises(DocmostConnectError, match="PAGE_CONTENT_CONFLICT") as exc_info:
        build_page_patch(source, stale)
    assert exc_info.value.status_code == 409

    changed = patch(source, [{"operation": "replace_text", "path": [0, 0], "expected_text": "old", "new_text": "new"}])
    with pytest.raises(DocmostConnectError, match="PAGE_CONTENT_CONFLICT"):
        build_page_patch(source, changed)
    assert source == original


@pytest.mark.parametrize(
    "edits",
    [
        [{"operation": "replace_text", "path": [9], "expected_text": "x", "new_text": "y"}],
        [{"operation": "replace_text", "path": [0], "expected_text": "x", "new_text": "y"}],
        [{"operation": "replace_node", "path": [0], "replacement": {"type": "heading", "content": []}}],
        [{"operation": "replace_node", "path": [0], "replacement": {"type": "paragraph"}}],
    ],
)
def test_invalid_patch_operations_are_422(edits: list[dict[str, object]]) -> None:
    source = document()
    replacement = edits[0].get("replacement")
    if isinstance(replacement, dict) and "content" not in replacement:
        with pytest.raises(ValidationError):
            patch(source, edits)
        return
    with pytest.raises(DocmostConnectError, match="INVALID_PAGE_PATCH") as exc_info:
        build_page_patch(source, patch(source, edits))
    assert exc_info.value.status_code == 422


def test_model_rejects_root_paths_overlaps_and_invalid_path_indexes() -> None:
    source = document()
    with pytest.raises(ValidationError):
        patch(source, [{"operation": "replace_text", "path": [], "expected_text": "x", "new_text": "y"}])
    with pytest.raises(ValidationError, match="overlap"):
        patch(
            source,
            [
                {"operation": "replace_node", "path": [0], "replacement": {"type": "paragraph", "content": []}},
                {"operation": "replace_text", "path": [0, 0], "expected_text": "Before", "new_text": "After"},
            ],
        )
    with pytest.raises(ValidationError):
        patch(source, [{"operation": "replace_text", "path": [-1], "expected_text": "x", "new_text": "y"}])
