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


def passages_by_citation(context: str) -> dict[int, str]:
    """``[n]`` → text of that excerpt in the retrieved context."""
    starts = list(_PASSAGE_START.finditer(context))
    found: dict[int, str] = {}
    for i, match in enumerate(starts):
        end = starts[i + 1].start() if i + 1 < len(starts) else len(context)
        found[int(match.group(1))] = context[match.end() : end]
    return found


# Words that say nothing about a figure's topic.
_STOPWORDS = frozenset(
    "figura tabla imagen grafico gráfico algoritmo cuadro anexo para con por los las del "
    "una uno unos unas que como cuando donde sobre entre desde hasta este esta estos "
    "estas sus son ser the and for".split()
)
_WORD = re.compile(r"[a-záéíóúüñ]{4,}")
_ALT = re.compile(r"!\[([^\]\n]*)\]")
# Share of the caption's topic words that the cited text must contain.
_CAPTION_MATCH = 0.6
_CAPTION_MIN_WORDS = 3


def _topic_words(text: str) -> set[str]:
    return {w for w in _WORD.findall(text.lower()) if w not in _STOPWORDS}


def caption_matches(figure: str, cited_text: str) -> bool:
    """True when a figure's caption is about what the cited excerpts say.

    A figure often sits in its own chunk (caption + image), apart from the text
    the model cites; e.g. "Figura 6. Algoritmo de obstrucción de la vía aérea
    por cuerpo extraño" next to "...obstrucción de la vía aérea por cuerpo
    extraño, 5 golpes en la espalda...". Generic captions ("Figura") never match.
    """
    alt = _ALT.match(figure)
    words = _topic_words(alt.group(1)) if alt else set()
    if len(words) < _CAPTION_MIN_WORDS:
        return False
    cited = _topic_words(cited_text)
    return len(words & cited) / len(words) >= _CAPTION_MATCH


def figures_for_answer(
    answer: str, context: str, candidates: list[str] | None = None
) -> list[str]:
    """Figures to show with an answer, deduplicated, skipping any already shown.

    First the figures inside the cited excerpts; then ``candidates`` (figures
    found near the question) whose caption matches what the cited excerpts say.
    """
    return [figure for figure, _n in figures_with_citations(answer, context, candidates)]


def figures_with_citations(
    answer: str, context: str, candidates: list[str] | None = None
) -> list[tuple[str, int]]:
    """Like ``figures_for_answer``, paired with the citation each figure belongs to.

    The citation lets the chat place the figure under the paragraph that cites
    it. A candidate figure goes with the cited excerpt its caption matches best.
    """
    by_citation = figures_by_citation(context)
    cited = cited_numbers(answer)
    picked: list[tuple[str, int]] = []

    def taken(figure: str) -> bool:
        return figure in answer or any(figure == f for f, _ in picked)

    for n in cited:
        for figure in by_citation.get(n, []):
            if not taken(figure):
                picked.append((figure, n))
    if candidates and len(picked) < _MAX_FIGURES:
        passages = passages_by_citation(context)
        cited_text = " ".join(passages.get(n, "") for n in cited)
        for figure in candidates:
            if taken(figure) or not caption_matches(figure, cited_text):
                continue
            alt = _ALT.match(figure)
            words = _topic_words(alt.group(1)) if alt else set()
            best = max(
                cited,
                key=lambda n: len(words & _topic_words(passages.get(n, ""))),
            )
            picked.append((figure, best))
    return picked[:_MAX_FIGURES]


def tag_figure(figure: str, payload: str) -> str:
    """Add the citation payload as the image title: ``![a](url "cita:<payload>")``."""
    return figure[:-1] + f' "cita:{payload}")'


__all__ = [
    "caption_matches",
    "cited_numbers",
    "figures_by_citation",
    "figures_for_answer",
    "figures_with_citations",
    "passages_by_citation",
    "tag_figure",
]
