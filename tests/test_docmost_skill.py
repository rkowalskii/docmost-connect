from __future__ import annotations

import importlib.util
import re
from pathlib import Path
from types import ModuleType

import pytest

from docmost_connect.mcp_server import _TOOLS

ROOT = Path(__file__).parents[1]
SKILL_ROOT = ROOT / ".agents" / "skills" / "docmost-manage-pages"


def test_legacy_directory_points_to_canonical_skill() -> None:
    legacy = ROOT / "skills" / "docmost-manage-pages" / "README.md"
    assert "../../.agents/skills/docmost-manage-pages/SKILL.md" in legacy.read_text(
        encoding="utf-8"
    )
    assert SKILL_ROOT.joinpath("SKILL.md").is_file()


def load_position_helper() -> ModuleType:
    path = SKILL_ROOT / "scripts" / "generate_position.py"
    spec = importlib.util.spec_from_file_location("docmost_generate_position", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_skill_reference_matches_exported_mcp_tools() -> None:
    reference = (SKILL_ROOT / "references" / "mcp-tools.md").read_text(encoding="utf-8")
    documented = set(re.findall(r"`(docmost_[a-z_]+)`", reference))
    exported = {tool.__name__ for tool in _TOOLS}
    assert documented == exported


def test_skill_documents_write_safety_scenarios() -> None:
    skill = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8").lower()
    required_phrases = (
        "явному запросу",
        "режим «без правок»",
        "не атомарна",
        "всё поддерево",
        "confirm=true",
        "перемещение страницы и поддерева в корзину",
        "если правка или проверка не удалась, ничего не удалять",
    )
    assert all(phrase in skill for phrase in required_phrases)
    assert all(operation in skill for operation in ("`append`", "`prepend`", "`replace`"))


@pytest.mark.parametrize(
    ("lower", "upper"),
    (
        (None, None),
        (None, "a0000"),
        ("a0000", None),
        ("a0000", "a1000"),
    ),
)
def test_position_helper_generates_bounded_ordered_keys(
    lower: str | None, upper: str | None
) -> None:
    helper = load_position_helper()
    result = helper.generate_position(lower, upper, random_offset=12345)
    assert 5 <= len(result) <= 12
    if lower is not None:
        assert lower < result
    if upper is not None:
        assert result < upper


def test_position_helper_rejects_reversed_neighbors() -> None:
    helper = load_position_helper()
    with pytest.raises(ValueError, match="lower position must sort before"):
        helper.generate_position("a1000", "a0000", random_offset=0)


def test_position_helper_rejects_generated_key_over_limit() -> None:
    helper = load_position_helper()
    lower = "a0" + "0" * 10
    upper = "a0" + "0" * 9 + "1"
    with pytest.raises(ValueError, match="5-12 character limit"):
        helper.generate_position(lower, upper, random_offset=0)
