from __future__ import annotations

import re
from dataclasses import dataclass

_HEADING_RE = re.compile(r"^(#{1,6})[ \t]+(.+?)[ \t]*#*[ \t]*$", re.MULTILINE)
_MARKDOWN_ESCAPE_RE = re.compile(r"\\([\\`*{}\[\]()#+\-.!_>])")


@dataclass(frozen=True)
class MarkdownSelection:
    content: str
    heading: str | None
    start_char: int
    total_chars: int
    truncated: bool
    next_start_char: int | None


def _normalized_heading(value: str) -> str:
    unescaped = _MARKDOWN_ESCAPE_RE.sub(r"\1", value)
    return " ".join(unescaped.split()).casefold()


def _section(markdown: str, heading: str) -> str:
    matches = list(_HEADING_RE.finditer(markdown))
    wanted = _normalized_heading(heading)
    for index, match in enumerate(matches):
        if _normalized_heading(match.group(2)) != wanted:
            continue
        level = len(match.group(1))
        end = len(markdown)
        for following in matches[index + 1 :]:
            if len(following.group(1)) <= level:
                end = following.start()
                break
        return markdown[match.start() : end].rstrip()

    available = [match.group(2) for match in matches[:10]]
    suffix = f" Available headings: {', '.join(available)}" if available else ""
    raise ValueError(f"Markdown heading not found: {heading}.{suffix}")


def select_markdown(
    markdown: str,
    *,
    heading: str | None,
    start_char: int,
    max_chars: int | None,
) -> MarkdownSelection:
    if start_char < 0:
        raise ValueError("start_char must be zero or greater")
    if max_chars is not None and not 1 <= max_chars <= 50_000:
        raise ValueError("max_chars must be between 1 and 50000, or null for all content")

    selected = _section(markdown, heading) if heading else markdown
    total_chars = len(selected)
    start = min(start_char, total_chars)
    end = total_chars if max_chars is None else min(total_chars, start + max_chars)
    truncated = end < total_chars
    return MarkdownSelection(
        content=selected[start:end],
        heading=heading,
        start_char=start,
        total_chars=total_chars,
        truncated=truncated,
        next_start_char=end if truncated else None,
    )
