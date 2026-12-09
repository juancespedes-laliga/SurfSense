"""Explanation answers: what the documents say, then a marked general explanation.

For "explícame…", "¿qué significa…?", "¿por qué…?" the user wants more than
the documents' wording. The answer gets two parts: the documents' content,
checked sentence by sentence like any other answer, and a short general
explanation set apart under its own heading and clearly marked as not coming
from the documents. The general part may explain concepts but never give
procedure steps, doses or treatments.
"""

from __future__ import annotations

import re
import unicodedata

_EXPLAIN_REQUEST = re.compile(
    r"\b(explica\w*|explicacion\w*|que significa\w*|significado|que quiere decir|"
    r"a que se refiere\w*|por que|porque se|para que sirve\w*|no entiendo|"
    r"no comprendo|en palabras (sencillas|simples|faciles)|mas (sencillo|simple|claro)|"
    r"aclara\w*|detalla\w*|ayudame a entender)\b"
)

# A stray marker the model may still write; anything before it is dropped.
SECTION_MARKER = "### EXPLICACION GENERAL"
_MARKER_LINE = re.compile(
    r"^\s*#{0,6}\s*\**\s*EXPLICACI[OÓ]N\s+GENERAL\s*\**\s*:?\s*$",
    re.IGNORECASE | re.MULTILINE,
)

NOT_COVERED = "Tus documentos no tratan este tema."
DOCS_HEADING = "**Según tus documentos**"
EXTRA_HEADING = "**Explicación adicional**"
GENERAL_HEADING = "**Explicación general**"
GENERAL_NOTE = "_Esta parte no proviene de tus documentos; es una explicación general._"

# The general explanation is a separate call that never sees the excerpts:
# given them, a small local model explains whatever they happen to be about
# (e.g. the London Protocol for "explain the steps of the flow"), and mixes
# the documents' steps into a part that must not carry steps.
GENERAL_PROMPT = """You add a short general explanation to an answer that \
was already given from the user's institutional documents. Write it in plain \
words, in the language of the user's message: what it is, what it is for, why \
it is done, or a simple example.

- Explain what the user asks in their latest message. Use the earlier \
conversation to know what "eso", "esto", "el flujo", "la imagen" or "los \
pasos" refer to.
- If the user asks how two things are related and they are not, say so plainly.
- Do not give steps of a procedure, doses, medicines, treatments or clinical \
instructions. If the user asks for steps, explain why they matter and what \
they aim for, and say the steps are the ones in their institutional protocol.
- No numbered lists, no citations, no headings, no titles.
- One or two short paragraphs."""

# Clinical instructions the general part must not carry.
_DOSE = re.compile(
    r"\b\d+([.,]\d+)?\s*(mg|mcg|µg|g|ml|cc|ui|unidades|gotas|tabletas?|"
    r"capsulas?|comprimidos?)\b|\bcada\s+\d+\s*(horas?|h)\b|\bdosis\b",
    re.IGNORECASE,
)
_NUMBERED_STEP = re.compile(r"^\s*(paso\s+)?\d+\s*[.)-]\s+", re.IGNORECASE)
_CITATION = re.compile(r"\s?\[(?:citation:[^\]\n]+|\d+(?:\s*[,;-]\s*\d+)*)\]")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")


def _fold(text: str) -> str:
    return unicodedata.normalize("NFKD", text.lower()).encode("ascii", "ignore").decode()


def is_explanation_request(question: str) -> bool:
    return bool(_EXPLAIN_REQUEST.search(_fold(question)))


def split_sections(text: str) -> tuple[str, str]:
    """``(documents part, general part)``; no marker means no general part."""
    match = _MARKER_LINE.search(text)
    if not match:
        return text.strip(), ""
    return text[: match.start()].strip(), text[match.end() :].strip()


def safe_general_text(text: str) -> str:
    """Drop numbered steps, doses, citations, stray section markers and
    dangling lead-ins ("…implican varios elementos clave:") from the general
    explanation."""
    lines: list[str] = []
    for line in text.split("\n"):
        if _NUMBERED_STEP.match(line) or _MARKER_LINE.match(line):
            continue
        if line.rstrip().endswith(":"):
            continue
        sentences = [
            s for s in _SENTENCE_END.split(line) if s.strip() and not _DOSE.search(s)
        ]
        if sentences or not line.strip():
            lines.append(" ".join(sentences))
    cleaned = _CITATION.sub("", "\n".join(lines))
    return re.sub(r"\n{3,}", "\n\n", cleaned).strip()


def compose(documents_part: str, general_part: str, covered: bool) -> str:
    """Final answer: documents part (or "not covered"), then the marked general part.

    ``documents_part`` already carries its figures and sources line.
    """
    out = f"{DOCS_HEADING}\n\n{documents_part}" if covered else NOT_COVERED
    return out + general_section(general_part, covered)


def general_section(general_part: str, covered: bool) -> str:
    """The marked general part that follows the documents part ("" if none)."""
    if not general_part:
        return ""
    heading = EXTRA_HEADING if covered else GENERAL_HEADING
    return f"\n\n{heading}\n\n{GENERAL_NOTE}\n\n{general_part}"


__all__ = [
    "DOCS_HEADING",
    "GENERAL_NOTE",
    "GENERAL_PROMPT",
    "NOT_COVERED",
    "compose",
    "general_section",
    "is_explanation_request",
    "safe_general_text",
    "split_sections",
]
