"""When a hit only points at “apartado N”, search that document again for N.

``section_tail`` fills the body under a matched heading. Cross-refs like
“ver apartado 9” live far from the section body, so a second scoped search
is needed once per turn.
"""

from __future__ import annotations

import re
from dataclasses import replace

from app.agents.chat.multi_agent_chat.shared.retrieval.models import (
    ChunkHit,
    DocumentHit,
)

_SECTION_REF = re.compile(
    r"(?:apartado|secci[oó]n|section)\s+(\d+)\b",
    re.IGNORECASE,
)


def section_ref_labels(text: str) -> tuple[str, ...]:
    """Unique ``apartado N`` labels found in *text*, in first-seen order."""
    seen: dict[str, None] = {}
    for match in _SECTION_REF.finditer(text or ""):
        seen.setdefault(f"apartado {match.group(1)}", None)
    return tuple(seen)


def documents_needing_follow_up(hits: list[DocumentHit]) -> tuple[int, ...]:
    """Document ids whose matched chunks mention a numbered section."""
    seen: dict[int, None] = {}
    for hit in hits:
        for chunk in hit.chunks:
            if section_ref_labels(chunk.content):
                seen.setdefault(hit.document_id, None)
                break
    return tuple(seen)


def follow_up_query(question: str, hits: list[DocumentHit]) -> str | None:
    """Enrich *question* with section labels from *hits*, or ``None`` if none."""
    labels: dict[str, None] = {}
    for hit in hits:
        for chunk in hit.chunks:
            for label in section_ref_labels(chunk.content):
                labels.setdefault(label, None)
    if not labels:
        return None
    base = (question or "").strip()
    suffix = " ".join(labels)
    return f"{base} {suffix}".strip() if base else suffix


def merge_document_hits(
    primary: list[DocumentHit], secondary: list[DocumentHit]
) -> list[DocumentHit]:
    """Union hits by document, chunks by ``chunk_id`` (keep the higher score)."""
    by_id: dict[int, DocumentHit] = {hit.document_id: hit for hit in primary}
    for hit in secondary:
        existing = by_id.get(hit.document_id)
        if existing is None:
            by_id[hit.document_id] = hit
            continue
        chunks = _merge_chunks(existing.chunks, hit.chunks)
        by_id[hit.document_id] = replace(
            existing,
            score=max(existing.score, hit.score),
            chunks=chunks,
        )
    order = [hit.document_id for hit in primary]
    for hit in secondary:
        if hit.document_id not in order:
            order.append(hit.document_id)
    return [by_id[document_id] for document_id in order]


def _merge_chunks(
    primary: list[ChunkHit], secondary: list[ChunkHit]
) -> list[ChunkHit]:
    by_id: dict[int, ChunkHit] = {chunk.chunk_id: chunk for chunk in primary}
    for chunk in secondary:
        kept = by_id.get(chunk.chunk_id)
        if kept is None or chunk.score > kept.score:
            by_id[chunk.chunk_id] = chunk
    return sorted(by_id.values(), key=lambda chunk: chunk.position)


__all__ = [
    "documents_needing_follow_up",
    "follow_up_query",
    "merge_document_hits",
    "section_ref_labels",
]
