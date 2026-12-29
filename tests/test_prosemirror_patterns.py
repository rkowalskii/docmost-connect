import json
from pathlib import Path

from docmost_connect.prosemirror import (
    DOCUMENT_CONTRACT_VERSION,
    MARK_TYPES,
    NODE_TYPES,
    validate_document,
)

CATALOG_PATH = (
    Path(__file__).parents[1]
    / ".agents"
    / "skills"
    / "docmost-manage-pages"
    / "references"
    / "prosemirror-patterns.json"
)


def _types(document: dict) -> tuple[set[str], set[str]]:
    nodes: set[str] = set()
    marks: set[str] = set()

    def visit(node: dict) -> None:
        nodes.add(node["type"])
        marks.update(mark["type"] for mark in node.get("marks", []))
        for child in node.get("content", []):
            visit(child)

    visit(document)
    return nodes, marks


def test_catalog_patterns_validate_and_cover_contract() -> None:
    catalog = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
    assert catalog["document_contract_version"] == DOCUMENT_CONTRACT_VERSION

    pattern_ids: set[str] = set()
    covered_nodes: set[str] = set()
    covered_marks: set[str] = set()

    for pattern in catalog["patterns"]:
        assert pattern["id"] not in pattern_ids
        pattern_ids.add(pattern["id"])
        assert pattern["title"]
        assert pattern["use_when"]
        assert isinstance(pattern["placeholders"], list)
        assert isinstance(pattern["cautions"], list)

        result = validate_document(pattern["document"])
        assert result.node_count > 1
        nodes, marks = _types(result.content)
        covered_nodes.update(nodes)
        covered_marks.update(marks)

    assert covered_nodes == set(NODE_TYPES)
    assert covered_marks == set(MARK_TYPES)
