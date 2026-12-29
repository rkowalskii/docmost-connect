from __future__ import annotations

import pytest

from docmost_connect.markdown_selection import select_markdown

MARKDOWN = """# Page

Intro.

## 1\\. Target section

First paragraph.

### Details

More text.

## Next section

Not selected.
"""


def test_select_markdown_extracts_exact_section_and_ignores_markdown_escapes() -> None:
    result = select_markdown(
        MARKDOWN,
        heading="1. target section",
        start_char=0,
        max_chars=None,
    )

    assert result.content.startswith("## 1\\. Target section")
    assert "### Details" in result.content
    assert "## Next section" not in result.content
    assert result.truncated is False
    assert result.next_start_char is None


def test_select_markdown_returns_a_resumable_character_window() -> None:
    first = select_markdown(MARKDOWN, heading=None, start_char=0, max_chars=20)
    second = select_markdown(
        MARKDOWN,
        heading=None,
        start_char=first.next_start_char or 0,
        max_chars=20,
    )

    assert first.content + second.content == MARKDOWN[:40]
    assert first.truncated is True
    assert first.next_start_char == 20
    assert second.start_char == 20


def test_select_markdown_reports_available_headings_for_a_missing_section() -> None:
    with pytest.raises(ValueError, match="Available headings: Page, 1\\\\. Target section"):
        select_markdown(MARKDOWN, heading="Missing", start_char=0, max_chars=None)


@pytest.mark.parametrize(
    ("start_char", "max_chars", "message"),
    (
        (-1, 100, "start_char"),
        (0, 0, "max_chars"),
        (0, 50_001, "max_chars"),
    ),
)
def test_select_markdown_rejects_invalid_windows(
    start_char: int, max_chars: int, message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        select_markdown(
            MARKDOWN,
            heading=None,
            start_char=start_char,
            max_chars=max_chars,
        )
