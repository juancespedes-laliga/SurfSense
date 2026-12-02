"""Pick the figures to show with an answer: those inside the excerpts it cites."""

from __future__ import annotations

import re

from app.services.figures import FIGURE_MARKDOWN_RE

# Excerpts render as "  [n] text", continuation lines indented under the text
# (see document_render.document._render_passage).
_PASSAGE_START = re.compile(r"^  \[(\d+)\] ", re.MULTILINE)
_CITATION = re.compile(r"\[([^\[\]\n]{1,80})\]")
_NUMBER = re.compile(r"\d+")
# A few figures help; a wall of them buries the answer.
_MAX_FIGURES = 3


def figures_by_citation(context: str) -> dict[int, list[str]]:
    """``[n]`` → figure links found in that excerpt of the retrieved context."""
    starts = list(_PASSAGE_START.finditer(context))
    found: dict[int, list[str]] = {}
    for i, match in enumerate(starts):
        end = starts[i + 1].start() if i + 1 < len(starts) else len(context)
        figures = FIGURE_MARKDOWN_RE.findall(context[match.end() : end])
        if figures:
            found.setdefault(int(match.group(1)), []).extend(figures)
    return found


def cited_numbers(answer: str) -> list[int]:
    """Citation numbers in the order the answer first uses them."""
    seen: list[int] = []
    for inside in _CITATION.findall(answer):
        for number in _NUMBER.findall(inside):
            n = int(number)
            if n not in seen:
                seen.append(n)
    return seen


def figures_for_answer(answer: str, context: str) -> list[str]:
    """Figures of the cited excerpts, deduplicated, skipping any already shown."""
    by_citation = figures_by_citation(context)
    if not by_citation:
        return []
    picked: list[str] = []
    for n in cited_numbers(answer):
        for figure in by_citation.get(n, []):
            if figure not in picked and figure not in answer:
                picked.append(figure)
    return picked[:_MAX_FIGURES]


__all__ = ["cited_numbers", "figures_by_citation", "figures_for_answer"]
