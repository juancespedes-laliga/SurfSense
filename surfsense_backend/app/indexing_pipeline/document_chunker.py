import re
from collections.abc import Sequence
from dataclasses import dataclass

from app.config import config

# Regex that matches a Markdown table block (header + separator + one or more rows)
# A table block starts with a | at the beginning of a line and ends when a
# non-table line (or end of string) is encountered.
_TABLE_BLOCK_RE = re.compile(
    r"(?:(?:^|\n)(?=[ \t]*\|)(?:[ \t]*\|[^\n]*(?:\n|\Z))+)",
    re.MULTILINE,
)


def chunk_text(text: str, use_code_chunker: bool = False) -> list[str]:
    """Chunk a text string using the configured chunker and return the chunk texts."""
    chunker = (
        config.code_chunker_instance if use_code_chunker else config.chunker_instance
    )
    return [c.text for c in chunker.chunk(text)]


# Rough characters-per-token used to turn the chunker's token budget into a
# character budget for table pieces.
_CHARS_PER_TOKEN = 4
_DEFAULT_CHUNK_TOKENS = 512
_TABLE_SEPARATOR_RE = re.compile(r"^[ \t]*\|?[ \t:|-]*-[ \t:|-]*$")


def _table_char_budget() -> int:
    size = getattr(config.chunker_instance, "chunk_size", None)
    if not isinstance(size, int) or isinstance(size, bool) or size <= 0:
        size = _DEFAULT_CHUNK_TOKENS
    return size * _CHARS_PER_TOKEN


def _split_table(table: str, budget: int) -> list[str]:
    """Split an oversized Markdown table into row groups that repeat its header.

    Spreadsheets convert to one table per sheet, so keeping every table whole
    produced chunks of millions of characters: the embedding only saw the first
    few rows, and each search hit dragged the whole sheet into the chat prompt.
    Each piece keeps the header (and separator) so its rows stay readable.
    """
    if len(table) <= budget:
        return [table]
    lines = table.split("\n")
    header_len = 2 if len(lines) > 1 and _TABLE_SEPARATOR_RE.match(lines[1]) else 1
    header = "\n".join(lines[:header_len])
    pieces: list[str] = []
    rows: list[str] = []
    size = len(header)

    def flush() -> None:
        if rows:
            pieces.append("\n".join([header, *rows]))
            rows.clear()

    for row in lines[header_len:]:
        if len(header) + len(row) + 1 > budget:
            # A single row too big for any piece: cut it like prose.
            flush()
            size = len(header)
            pieces.extend(chunk_text(row))
            continue
        if size + len(row) + 1 > budget:
            flush()
            size = len(header)
        rows.append(row)
        size += len(row) + 1
    flush()
    return pieces or [table]


def chunk_text_hybrid(text: str) -> list[str]:
    """Table-aware chunker that prevents Markdown tables from being split mid-row.

    Algorithm:
    1. Scan the document for Markdown table blocks.
    2. Each table block is emitted as a single, unmodified chunk so that its
       header, separator row, and data rows always stay together -- unless it
       exceeds the chunk budget, in which case it is split between rows and
       every piece repeats the header (see ``_split_table``).
    3. The non-table prose segments between (and around) tables are passed through
       the normal ``chunk_text`` chunker and their sub-chunks are interleaved in
       document order.

    This ensures that table data is never sliced in the middle by the token-based
    chunker, which would otherwise produce garbled rows that are useless for RAG.

    Fixes #1334.
    """
    chunks: list[str] = []
    cursor = 0
    budget = _table_char_budget()

    for match in _TABLE_BLOCK_RE.finditer(text):
        # Prose before this table
        prose = text[cursor : match.start()].strip()
        if prose:
            chunks.extend(chunk_text(prose))

        # A table that fits the budget stays one chunk; a bigger one is split
        # between rows, each piece repeating the header.
        table_block = match.group(0).strip()
        if table_block:
            chunks.extend(_split_table(table_block, budget))

        cursor = match.end()

    # Remaining prose after the last table (or entire text if no tables)
    trailing = text[cursor:].strip()
    if trailing:
        chunks.extend(chunk_text(trailing))

    return chunks


@dataclass(frozen=True, slots=True)
class LineChunk:
    """A chunk text plus the 1-based inclusive line range it was cut from."""

    text: str
    start_line: int
    end_line: int


def attach_line_spans(text: str, chunks: Sequence[str]) -> list[LineChunk]:
    """Locate ordered, non-overlapping ``chunks`` in ``text`` as line ranges.

    Chunks arrive in document order, so a left-to-right cursor finds each one
    unambiguously even in a document that repeats a line — the ambiguity only
    exists for a whole-document search.

    ``ponytail:`` located by ordered search rather than by chunker-reported
    offsets, which leaves ``chunk_text``/``chunk_text_hybrid`` (and every test
    seam that patches them) alone, and keeps the hybrid chunker's ``.strip()``
    from needing offset bookkeeping. Ceiling: a chunker that emits overlapping
    windows or rewrites chunk text falls back to the cursor line; upgrade path
    is to thread the chunker's own ``start_index`` through instead.
    """
    spans: list[LineChunk] = []
    cursor = 0
    cursor_line = 1
    for chunk in chunks:
        found = text.find(chunk, cursor)
        start = found if found >= 0 else cursor
        start_line = cursor_line + text.count("\n", cursor, start)
        end = start + len(chunk)
        # ``end - 1`` so a chunk ending on a newline does not claim the next line.
        end_line = start_line + text.count("\n", start, max(end - 1, start))
        spans.append(LineChunk(text=chunk, start_line=start_line, end_line=end_line))
        cursor = end
        cursor_line = start_line + text.count("\n", start, end)
    return spans
