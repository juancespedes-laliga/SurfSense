"""Keep only the parts of an answer that the retrieved excerpts back up.

A local model told to answer "only from the excerpts" still fills gaps from
what it learned in training (e.g. made-up choking steps for children). Each
sentence of the answer is checked against the excerpts it cites, or all of
them when it cites none: if most of its meaningful words are not in them, the
sentence is dropped. Plain word matching, no extra model call.
"""

from __future__ import annotations

import re
import unicodedata

from .figures import passages_by_citation

# Share of a sentence's meaningful words that must appear in the excerpts it
# cites, or in all the excerpts when it cites none (stricter: no anchor).
SUPPORT_CITED = 0.5
SUPPORT_UNCITED = 0.6
# Sentences with fewer meaningful words (connectives, "Sí.", headings) pass.
_MIN_WORDS = 3
# Words compared by their first letters, so "compresiones" ~ "compresión".
_STEM = 5

NOT_IN_DOCUMENTS = (
    "Tus documentos no contienen información suficiente para responder esto. "
    "Prueba a reformular la pregunta o menciona el documento con @."
)

_WORD = re.compile(r"[a-z]{4,}")
_CITATION = re.compile(r"\[([^\[\]\n]{1,80})\]")
_NUMBER = re.compile(r"\d+")
# Sentence ends: . ! ? followed by space and an uppercase/opening char.
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[\"'(¿¡*A-ZÁÉÍÓÚÑ0-9])")
_LIST_PREFIX = re.compile(r"^(\s*(?:[-*+•]|\d+[.)])\s+)")
# Saying what the documents do NOT cover is honest, not invented.
_ABSENCE = re.compile(
    r"\b(no (?:se )?(?:describe|describen|contiene|contienen|menciona|mencionan|"
    r"trata|tratan|define|definen|explica|explican|"
    r"incluye|incluyen|especifica|especifican|detalla|detallan|aparece|aparecen|"
    r"encontr\w*|hay informaci\w*)|sin informaci\w*|reformul\w*|menciona el documento)",
    re.IGNORECASE,
)
_STOPWORDS = frozenset(
    _w
    for _w in (
        "para como esta este estos estas esto eso esos esas cual cuales cuando "
        "donde desde hasta entre sobre segun tambien solo pero porque aunque "
        "mientras luego antes despues durante siempre nunca puede pueden puedes "
        "debe deben debes debera deberan hacer haga hagas realiza realizar "
        "realice tiene tienen tener sera seran estar esten este muy mas menos "
        "todo toda todos todas otro otra otros otras mismo misma cada caso casos "
        "forma manera parte embargo ademas asi aqui alli ello ellos ellas usted "
        "ustedes nuestro nuestra documento documentos informacion indica indican "
        "menciona mencionan establece establecen recomienda recomiendan importante "
        "general siguiente siguientes pasos paso seguir debido dicho dicha "
        "the and that with from this"
    ).split()
)


def _fold(text: str) -> str:
    return unicodedata.normalize("NFKD", text.lower()).encode("ascii", "ignore").decode()


def _stems(text: str) -> set[str]:
    return {w[:_STEM] for w in _WORD.findall(_fold(text)) if w not in _STOPWORDS}


def _cited(text: str) -> list[int]:
    found: list[int] = []
    for inside in _CITATION.findall(text):
        found.extend(int(n) for n in _NUMBER.findall(inside))
    return found


def _support(sentence_stems: set[str], source_stems: set[str]) -> float:
    return len(sentence_stems & source_stems) / len(sentence_stems)


def _supported(
    sentence: str,
    block_citations: list[int],
    passages: dict[int, set[str]],
    all_stems: set[str],
) -> bool:
    words = _stems(_CITATION.sub(" ", sentence))
    if len(words) < _MIN_WORDS or _ABSENCE.search(_fold(sentence)):
        return True
    cited = _cited(sentence) or block_citations
    cited_stems = set().union(*(passages.get(n, set()) for n in cited)) if cited else set()
    if cited_stems and _support(words, cited_stems) >= SUPPORT_CITED:
        return True
    return _support(words, all_stems) >= SUPPORT_UNCITED


def is_substantive(text: str) -> bool:
    """True when ``text`` says something of substance from the documents, not
    only headings or connectives, nor that the documents do not cover it."""
    return len(_stems(_CITATION.sub(" ", text))) >= _MIN_WORDS * 2 and not _ABSENCE.search(
        _fold(text)
    )


def ground_answer(
    answer: str, context: str | None, *, whole_answer: bool = True
) -> tuple[str, int]:
    """Return ``(answer without unsupported sentences, how many were dropped)``.

    Works block by block (paragraphs, list items) so the layout survives; a
    sentence with no citation of its own is checked against the citations of
    its block. With no excerpts at all, nothing can back the answer.

    ``whole_answer=False`` checks one piece of an answer being streamed: what
    is left is returned as is, never replaced by ``NOT_IN_DOCUMENTS``.
    """
    passages = {n: _stems(text) for n, text in passages_by_citation(context or "").items()}
    if not passages:
        return (answer if _ABSENCE.search(_fold(answer)) else NOT_IN_DOCUMENTS), 0
    all_stems = set().union(*passages.values())

    dropped = 0
    kept_lines: list[str] = []
    for block in re.split(r"\n\s*\n", answer):
        block_citations = _cited(block)
        block_start = len(kept_lines)
        for line in block.split("\n"):
            prefix_match = _LIST_PREFIX.match(line)
            prefix = prefix_match.group(1) if prefix_match else ""
            body = line[len(prefix) :]
            sentences = [s for s in _SENTENCE_END.split(body) if s.strip()]
            kept = []
            for sentence in sentences:
                if _supported(sentence, block_citations, passages, all_stems):
                    kept.append(sentence)
                else:
                    dropped += 1
            if kept:
                kept_lines.append(prefix + " ".join(kept))
            elif not sentences:
                kept_lines.append(line)  # blank or decorative line
        # A lead-in ("follow these steps:") whose list was all dropped.
        while len(kept_lines) > block_start and kept_lines[-1].rstrip().endswith(":"):
            kept_lines.pop()
        kept_lines.append("")

    text = re.sub(r"\n{3,}", "\n\n", "\n".join(kept_lines)).strip()
    # Only headings or connectives left: nothing of substance was supported,
    # unless what is left says plainly what the documents do not cover.
    if (
        whole_answer
        and dropped
        and len(_stems(_CITATION.sub(" ", text))) < _MIN_WORDS * 2
        and not _ABSENCE.search(_fold(text))
    ):
        return NOT_IN_DOCUMENTS, dropped
    return text, dropped


__all__ = ["NOT_IN_DOCUMENTS", "ground_answer", "is_substantive"]
