"""Pick the figures to show with an answer: those inside the excerpts it cites."""

from __future__ import annotations

import re
import unicodedata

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


def _fold(text: str) -> str:
    """Lowercase without accents: OCR text is often uppercase without them
    ("EQUIPO CODIGO AZUL" vs "Equipo código azul")."""
    decomposed = unicodedata.normalize("NFKD", text.lower())
    return "".join(c for c in decomposed if not unicodedata.combining(c))


# Words that say nothing about a figure's topic.
_STOPWORDS = frozenset(
    "figura tabla imagen grafico algoritmo cuadro anexo para con por los las del "
    "una uno unos unas que como cuando donde sobre entre desde hasta este esta estos "
    "estas sus son ser the and for".split()
)
_WORD = re.compile(r"[a-z]{4,}")
_ALT = re.compile(r"!\[([^\]\n]*)\]")
# Share of the caption's topic words that the cited text must contain.
_CAPTION_MATCH = 0.6
_CAPTION_MIN_WORDS = 3
# OCR text the parser attaches to a picture (docling_service.add_image_text_captions);
# the Markdown export prints it right before the figure link.
_OCR_FIGURE = re.compile(
    r"Texto en la imagen:\s*((?:(?!Texto en la imagen:|!\[).)*?)\s*("
    + FIGURE_MARKDOWN_RE.pattern
    + ")",
    re.DOTALL,
)


def _topic_words(text: str) -> set[str]:
    return {w for w in _WORD.findall(_fold(text)) if w not in _STOPWORDS}


def ocr_texts(content: str) -> dict[str, str]:
    """Figure link → the OCR text printed right before it in a chunk."""
    return {
        figure: " ".join(text.split())
        for text, figure in _OCR_FIGURE.findall(content)
        if text.strip()
    }


def _figure_words(figure: str, ocr_text: str | None = None) -> set[str]:
    """Topic words of a figure: its caption, or its OCR text when the caption
    is generic ("Figura")."""
    alt = _ALT.match(figure)
    words = _topic_words(alt.group(1)) if alt else set()
    if len(words) < _CAPTION_MIN_WORDS and ocr_text:
        words = _topic_words(ocr_text)
    return words


def caption_matches(figure: str, cited_text: str, ocr_text: str | None = None) -> bool:
    """True when a figure's caption is about what the cited excerpts say.

    A figure often sits in its own chunk (caption + image), apart from the text
    the model cites; e.g. "Figura 6. Algoritmo de obstrucción de la vía aérea
    por cuerpo extraño" next to "...obstrucción de la vía aérea por cuerpo
    extraño, 5 golpes en la espalda...". A generic caption ("Figura") matches
    only through the figure's OCR text, e.g. "EQUIPO CODIGO AZUL".
    """
    words = _figure_words(figure, ocr_text)
    if len(words) < _CAPTION_MIN_WORDS:
        return False
    cited = _topic_words(cited_text)
    return len(words & cited) / len(words) >= _CAPTION_MATCH


def figures_for_answer(
    answer: str,
    context: str,
    candidates: list[str] | None = None,
    ocr: dict[str, str] | None = None,
) -> list[str]:
    """Figures to show with an answer, deduplicated, skipping any already shown.

    First the figures inside the cited excerpts; then ``candidates`` (figures
    found near the question) whose caption, or OCR text in ``ocr``, matches
    what the cited excerpts say.
    """
    return [
        figure
        for figure, _n in figures_with_citations(answer, context, candidates, ocr)
    ]


def figures_with_citations(
    answer: str,
    context: str,
    candidates: list[str] | None = None,
    ocr: dict[str, str] | None = None,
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
        ocr = ocr or {}
        for figure in candidates:
            ocr_text = ocr.get(figure)
            if taken(figure) or not caption_matches(figure, cited_text, ocr_text):
                continue
            words = _figure_words(figure, ocr_text)
            best = max(
                cited,
                key=lambda n: len(words & _topic_words(passages.get(n, ""))),
            )
            picked.append((figure, best))
    return picked[:_MAX_FIGURES]


# Figures near the question, from a cited document, that did not match what
# the answer cites: shown apart and labelled, since they may not fit exactly.
_MAX_RELATED = 3
RELATED_HEADING = "**Imágenes relacionadas**"
RELATED_NOTE = (
    "_Del mismo documento; pueden no corresponder exactamente a la respuesta._"
)


def _document_of(figure: str, figure_docs: dict[str, list[int]]) -> int | None:
    place = figure_docs.get(figure)
    return place[0] if place else None


def related_figures(
    candidates: list[str] | None,
    shown: list[str],
    answer: str,
    figure_docs: dict[str, list[int]] | None,
    cited_documents: set[int],
) -> list[str]:
    """Candidate figures from the cited documents not already shown, closest
    to the question first (candidates arrive in that order).

    ``figure_docs`` maps a figure to ``[document_id, position, index]``.
    """
    if not candidates or not figure_docs or not cited_documents:
        return []
    related: list[str] = []
    for figure in candidates:
        if len(related) >= _MAX_RELATED:
            break
        if figure in shown or figure in related or figure in answer:
            continue
        if _document_of(figure, figure_docs) in cited_documents:
            related.append(figure)
    return related


# "muéstrame la imagen de…", "el diagrama", "la figura"…
_IMAGE_REQUEST = re.compile(
    r"\b(imagen(?:es)?|figuras?|diagramas?|graficos?|ilustracion(?:es)?|fotos?|"
    r"fotografias?|esquemas?|flujogramas?|infografias?|dibujos?|laminas?)\b"
)
# Pictures of one document asked for directly; a step-by-step poster can
# be a dozen small pictures, so more than the related figures of an answer.
_MAX_REQUESTED = 12
REQUESTED_NOTE = (
    "_No hay una imagen que coincida exactamente con el texto citado; estas "
    "imágenes de tus documentos están relacionadas con lo que pides y pueden "
    "no corresponder exactamente._"
)


def is_image_request(question: str) -> bool:
    """True when the user asks to see a picture, diagram, figure…"""
    return bool(_IMAGE_REQUEST.search(_fold(question)))


def requested_figures(
    candidates: list[str] | None,
    figure_docs: dict[str, list[int]] | None,
    shown: list[str],
) -> tuple[list[str], int | None]:
    """``(figures, document_id)`` for a question that asks for an image.

    The document is the one of the candidate figure closest to the question;
    its candidate figures are returned in document order, so a sequence of
    steps reads in order.
    """
    if not candidates or not figure_docs:
        return [], None
    first = next((f for f in candidates if f not in shown and f in figure_docs), None)
    if first is None:
        return [], None
    document_id = _document_of(first, figure_docs)
    same = [
        f
        for f in candidates
        if f not in shown and _document_of(f, figure_docs) == document_id
    ]
    same.sort(key=lambda f: (figure_docs[f][1], figure_docs[f][2]))
    return same[:_MAX_REQUESTED], document_id


def tag_figure(figure: str, payload: str) -> str:
    """Add the citation payload as the image title: ``![a](url "cita:<payload>")``."""
    return figure[:-1] + f' "cita:{payload}")'


__all__ = [
    "caption_matches",
    "cited_numbers",
    "figures_by_citation",
    "figures_for_answer",
    "figures_with_citations",
    "ocr_texts",
    "is_image_request",
    "passages_by_citation",
    "related_figures",
    "requested_figures",
    "tag_figure",
]
