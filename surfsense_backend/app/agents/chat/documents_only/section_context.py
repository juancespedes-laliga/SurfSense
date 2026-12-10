"""Tell the model which section each excerpt belongs to, and bring sibling sections.

Chunking often leaves a section heading at the end of the previous chunk, so
the chunk with the body ("- Líder del equipo: Médico ...") does not say which
section it is in. When a document repeats the same list once per service
(SIGPT39: one code blue team per service), the model then receives several
look-alike lists and merges them into one.

Two fixes, applied once per turn after all chunks are gathered:

* Each chunk that does not start with its own heading gets a label line with
  the headings it sits under: ``(Sección: 4.3. Conformación … › 4.3.2. …
  Resonancia)``.
* When the matches of one document fall under two or more numbered
  subsections of the same parent (4.3.2 and 4.3.3), the whole parent span of
  subsections is added (4.3.1 … 4.3.4), so no service is left out. It is
  skipped when the span is too large for the prompt.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.chat.multi_agent_chat.shared.retrieval.models import (
    ChunkHit,
    DocumentHit,
)
from app.db import Chunk

_MARKDOWN_HEADING = re.compile(r"^\s*#{1,6}\s+(.+?)\s*$")
# "- 4.3.1. Sede ambulatoria ..." is a heading written as a list item. At
# least two number parts, so ordinary numbered steps ("1. Lavarse") are not.
_NUMBERED_LINE = re.compile(r"^\s*(?:[-*]\s+)?(\d+(?:\.\d+)+)\.?\s+(\S.*?)\s*$")
_LEADING_NUMBER = re.compile(r"^(\d+(?:\.\d+)*)\.?\s")
# Chunks that can hold a heading; filters the outline query in the database.
_HEADING_SQL = r"(^|\n)\s*(#|([-*]\s+)?[0-9]+\.[0-9]+)"

_LABEL_MAX_CHARS = 160
_SHORT_HEADING_CHARS = 60
# The added sibling span must fit next to the other excerpts in the prompt
# (see DOCUMENTS_ONLY_MAX_CONTEXT_CHARS in retrieve.py).
_SIBLING_CHARS = 7_000
_SIBLING_MAX_CHUNKS = 25


@dataclass(frozen=True)
class Heading:
    position: int
    line: int
    text: str
    number: str | None
    at_start: bool


def outline(rows: list[tuple[int, str]]) -> list[Heading]:
    """Headings of a document in order, from ``(position, content)`` rows.

    A heading found in two or more chunks is a repeated page header (document
    title, "SISTEMAS INTEGRADOS DE GESTIÓN") and is left out.
    """
    found: list[Heading] = []
    for position, content in rows:
        first_text_line = True
        for line_no, line in enumerate((content or "").splitlines()):
            if not line.strip():
                continue
            heading = _heading(position, line_no, line, at_start=first_text_line)
            first_text_line = False
            if heading:
                found.append(heading)
    seen_in: dict[str, set[int]] = {}
    for heading in found:
        seen_in.setdefault(_key(heading.text), set()).add(heading.position)
    return sorted(
        (h for h in found if len(seen_in[_key(h.text)]) < 2),
        key=lambda h: (h.position, h.line),
    )


def _heading(position: int, line_no: int, line: str, *, at_start: bool) -> Heading | None:
    if match := _MARKDOWN_HEADING.match(line):
        text = match.group(1).strip()
        number = _LEADING_NUMBER.match(text)
        return Heading(position, line_no, text, number.group(1) if number else None, at_start)
    if match := _NUMBERED_LINE.match(line):
        text = f"{match.group(1)}. {match.group(2)}"
        return Heading(position, line_no, text, match.group(1), at_start)
    return None


def _key(text: str) -> str:
    return " ".join(text.lower().split())


def section_of(headings: list[Heading], position: int) -> list[Heading]:
    """Headings a chunk sits under, outermost first.

    The innermost one is the chunk's own leading heading, or else the last
    heading before it. Numbered parents (4.3 for 4.3.2) are added in front.
    """
    inner = None
    for heading in headings:
        if heading.position < position or (heading.position == position and heading.at_start):
            inner = heading
        else:
            break
    if inner is None:
        return []
    path = [inner]
    if inner.number:
        parts = inner.number.split(".")
        for size in range(len(parts) - 1, 0, -1):
            parent = ".".join(parts[:size])
            for heading in reversed(headings):
                if (heading.position, heading.line) < (inner.position, inner.line) and heading.number == parent:
                    path.insert(0, heading)
                    break
    return path


def label_for(headings: list[Heading], chunk: ChunkHit) -> str | None:
    path = section_of(headings, chunk.position)
    if not path:
        return None
    if path[-1].position == chunk.position and len(path) == 1:
        # The chunk opens with its own heading and has no parent to add.
        return None
    # The innermost heading usually names the case on its own ("… Servicio
    # de Resonancia"); a short one ("4.3.2. Adultos") needs its parent.
    inner = path[-1].text
    shown = path[-2:] if len(inner) < _SHORT_HEADING_CHARS else path[-1:]
    label = " › ".join(h.text for h in shown)
    if len(label) > _LABEL_MAX_CHARS:
        label = label[: _LABEL_MAX_CHARS - 1] + "…"
    return f"(Sección: {label})"


def sibling_span(headings: list[Heading], positions: list[int]) -> tuple[int, int] | None:
    """Chunk range covering all subsections of a parent the matches share.

    Returns ``(first, last)`` positions, or ``None`` when the matches do not
    fall under two or more numbered subsections of the same parent.
    """
    children: dict[str, set[str]] = {}
    for position in positions:
        path = section_of(headings, position)
        if path and path[-1].number and "." in path[-1].number:
            number = path[-1].number
            children.setdefault(number.rsplit(".", 1)[0], set()).add(number)
    parents = [parent for parent, numbers in children.items() if len(numbers) >= 2]
    if not parents:
        return None
    # The deepest shared parent is the most specific span.
    parent = max(parents, key=lambda p: p.count("."))
    prefix = parent + "."
    first = last = None
    for index, heading in enumerate(headings):
        if heading.number and heading.number.startswith(prefix):
            if first is None:
                first = heading.position
            end = None
            for later in headings[index + 1 :]:
                if later.number and not later.number.startswith(prefix):
                    end = later
                    break
            if end is None:
                last = None
            else:
                last = end.position - 1 if end.at_start else end.position
    if first is None or last is None or last < first:
        return None
    return first, last


async def with_section_context(
    session: AsyncSession, hits: list[DocumentHit]
) -> list[DocumentHit]:
    """Add sibling subsections and a section label to every chunk."""
    document_ids = [hit.document_id for hit in hits if hit.chunks]
    if not document_ids:
        return hits
    rows = await session.execute(
        select(Chunk.document_id, Chunk.position, Chunk.content).where(
            Chunk.document_id.in_(document_ids),
            Chunk.content.op("~")(_HEADING_SQL),
        )
    )
    by_document: dict[int, list[tuple[int, str]]] = {}
    for document_id, position, content in rows:
        by_document.setdefault(document_id, []).append((position, content))
    outlines = {doc: outline(doc_rows) for doc, doc_rows in by_document.items()}

    result: list[DocumentHit] = []
    for hit in hits:
        headings = outlines.get(hit.document_id, [])
        chunks = list(hit.chunks)
        if headings and chunks:
            chunks = await _add_siblings(session, hit.document_id, headings, chunks)
            chunks = [_labelled(headings, chunk) for chunk in chunks]
        result.append(replace(hit, chunks=chunks))
    return result


async def _add_siblings(
    session: AsyncSession,
    document_id: int,
    headings: list[Heading],
    chunks: list[ChunkHit],
) -> list[ChunkHit]:
    span = sibling_span(headings, [chunk.position for chunk in chunks])
    if span is None:
        return chunks
    first, last = span
    if last - first + 1 > _SIBLING_MAX_CHUNKS:
        return chunks
    have = {chunk.position for chunk in chunks}
    rows = await session.execute(
        select(Chunk.id, Chunk.content, Chunk.position).where(
            Chunk.document_id == document_id,
            Chunk.position.between(first, last),
        )
    )
    missing = [
        ChunkHit(chunk_id=chunk_id, content=content, position=position, score=0.0)
        for chunk_id, content, position in rows
        if position not in have
    ]
    if sum(len(chunk.content) for chunk in missing) > _SIBLING_CHARS:
        return chunks
    return sorted([*chunks, *missing], key=lambda chunk: chunk.position)


def _labelled(headings: list[Heading], chunk: ChunkHit) -> ChunkHit:
    label = label_for(headings, chunk)
    if not label:
        return chunk
    return replace(chunk, content=f"{label}\n{chunk.content}")


__all__ = ["label_for", "outline", "section_of", "sibling_span", "with_section_context"]
