import pytest

from app.indexing_pipeline.document_chunker import chunk_text, chunk_text_hybrid

pytestmark = pytest.mark.unit


@pytest.mark.usefixtures("patched_chunker_instance", "patched_code_chunker_instance")
def test_uses_code_chunker_when_flag_is_true():
    """Code chunker is selected when use_code_chunker=True."""
    result = chunk_text("def foo(): pass", use_code_chunker=True)

    assert result == ["code chunk"]


@pytest.mark.usefixtures("patched_chunker_instance", "patched_code_chunker_instance")
def test_uses_default_chunker_when_flag_is_false():
    """Default prose chunker is selected when use_code_chunker=False."""
    result = chunk_text("Some prose text.", use_code_chunker=False)

    assert result == ["prose chunk"]


@pytest.mark.usefixtures("patched_chunker_instance")
def test_hybrid_keeps_last_table_row_when_text_ends_without_newline():
    """A table closing the document keeps its last row in the table chunk."""
    table = "| a | b |\n|---|---|\n| 1 | 2 |"

    result = chunk_text_hybrid(f"Intro.\n\n{table}")

    assert result == ["prose chunk", table]


@pytest.mark.usefixtures("patched_chunker_instance")
def test_hybrid_splits_oversized_table_between_rows_repeating_header(monkeypatch):
    """A spreadsheet-sized table is cut into row groups that each keep the header."""
    monkeypatch.setattr(
        "app.indexing_pipeline.document_chunker.config.chunker_instance.chunk_size",
        10,
    )  # budget = 40 chars
    header = "| a | b |\n|---|---|"
    rows = [f"| {i} | {i} |" for i in range(10)]
    table = "\n".join([header, *rows])

    result = chunk_text_hybrid(table)

    assert len(result) > 1
    assert all(piece.startswith(header + "\n") for piece in result)
    assert all(len(piece) <= 40 for piece in result)
    assert [r for piece in result for r in piece.split("\n")[2:]] == rows


@pytest.mark.usefixtures("patched_chunker_instance")
def test_hybrid_never_cuts_spreadsheet_rows_under_a_wide_header(monkeypatch):
    """A sheet whose header alone is over budget still yields whole table rows.

    Docling pads cells and repeats merged cells across columns; before, every
    row was then cut like prose and citations showed pipe fragments.
    """
    monkeypatch.setattr(
        "app.indexing_pipeline.document_chunker.config.chunker_instance.chunk_size",
        10,
    )  # budget = 40 chars
    title = "ENCUESTA CLIMA SEGURIDAD DEL PACIENTE"
    pad = " " * 30
    table = "\n".join(
        [
            f"| {title}{pad} | {title}{pad} | {pad} |",
            "|" + "-" * 70 + "|" + "-" * 70 + "|" + "-" * 32 + "|",
            f"| Antigüedad{pad} | De 1 a 5 años{pad} | {pad} |",
            f"| {pad} | {pad} | {pad} |",
            f"| Cargo{pad} | Enfermera{pad} | {pad} |",
        ]
    )

    result = chunk_text_hybrid(table)

    # Padding collapsed, empty column and empty row dropped; the over-wide
    # header becomes the first row under an empty repeated header.
    assert all(piece.startswith("|  |  |\n|---|---|\n") for piece in result)
    rows = [line for piece in result for line in piece.split("\n")[2:]]
    assert rows == [
        f"| {title} | {title} |",
        "| Antigüedad | De 1 a 5 años |",
        "| Cargo | Enfermera |",
    ]
