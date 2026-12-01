"""
Local folder indexer.

Indexes files from a local folder on disk. Supports:
- Full-scan mode (startup reconciliation / manual trigger)
- Batch mode (chokidar real-time trigger, 1..N files)
- Filesystem folder structure mirroring into DB Folder rows
- Document versioning via create_version_snapshot
- ETL-based file parsing for binary formats (PDF, DOCX, images, audio, etc.)

Desktop-only: all change detection is driven by chokidar in the desktop app.
Config (folder_path, exclude_patterns, etc.) is passed in from the caller —
no connector row is read.
"""

import asyncio
import contextlib
import os
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import (
    Document,
    DocumentStatus,
    DocumentType,
    Folder,
)
from app.indexing_pipeline.connector_document import ConnectorDocument
from app.indexing_pipeline.document_hashing import compute_identifier_hash
from app.indexing_pipeline.indexing_pipeline_service import IndexingPipelineService
from app.services.etl_credit_service import EtlCreditService, InsufficientCreditsError
from app.services.task_logging_service import TaskLoggingService
from app.tasks.celery_tasks import get_celery_session_maker
from app.utils.document_versioning import create_version_snapshot

from .base import (
    check_document_by_unique_identifier,
    logger,
)

HeartbeatCallbackType = Callable[[int], Awaitable[None]]


def _estimate_pages_safe(etl_credit_service: EtlCreditService, file_path: str) -> int:
    """Estimate page count with a file-size fallback."""
    try:
        return etl_credit_service.estimate_pages_before_processing(file_path)
    except Exception:
        file_size = os.path.getsize(file_path)
        return max(1, file_size // (80 * 1024))


async def _check_credits_or_skip(
    etl_credit_service: EtlCreditService,
    user_id: str,
    file_path: str,
    page_multiplier: int = 1,
) -> tuple[int, int]:
    """Estimate pages and check credit; raises InsufficientCreditsError if unaffordable.

    Returns (estimated_pages, billable_pages).
    """
    estimated = _estimate_pages_safe(etl_credit_service, file_path)
    billable = estimated * page_multiplier
    await etl_credit_service.check_credits(user_id, billable)
    return estimated, billable


def _compute_final_pages(
    etl_credit_service: EtlCreditService,
    estimated_pages: int,
    content_length: int,
) -> int:
    """Return the final page count as max(estimated, actual)."""
    actual = etl_credit_service.estimate_pages_from_content_length(content_length)
    return max(estimated_pages, actual)


DEFAULT_EXCLUDE_PATTERNS = [
    ".git",
    "node_modules",
    "__pycache__",
    ".DS_Store",
    ".obsidian",
    ".trash",
]


def scan_folder(
    folder_path: str,
    file_extensions: list[str] | None = None,
    exclude_patterns: list[str] | None = None,
) -> list[dict]:
    """Walk a directory and return a list of file entries.

    Args:
        folder_path: Absolute path to the folder to scan.
        file_extensions: If provided, only include files with these extensions
            (e.g. [".md", ".txt"]). ``None`` means include all files.
        exclude_patterns: Directory/file names to exclude.  Any path component
            matching one of these strings is skipped.

    Returns:
        List of dicts with keys: path, relative_path, name, modified_at, size.
    """
    root = Path(folder_path)
    if not root.exists():
        raise ValueError(f"Folder path does not exist: {folder_path}")

    if exclude_patterns is None:
        exclude_patterns = []

    files: list[dict] = []
    for dirpath, dirnames, filenames in os.walk(root):
        rel_dir = Path(dirpath).relative_to(root)

        dirnames[:] = [d for d in dirnames if d not in exclude_patterns]

        if any(part in exclude_patterns for part in rel_dir.parts):
            continue

        for fname in filenames:
            if fname in exclude_patterns:
                continue

            # Office/LibreOffice lock files ("~$doc.docx", ".~lock.doc#") exist
            # only while a document is open; indexing them would fail or add junk.
            if fname.startswith(("~$", ".~lock")):
                continue

            full = Path(dirpath) / fname

            if (
                file_extensions is not None
                and full.suffix.lower() not in file_extensions
            ):
                continue

            try:
                stat = full.stat()
                rel_path = full.relative_to(root)
                files.append(
                    {
                        "path": str(full),
                        "relative_path": str(rel_path),
                        "name": full.name,
                        "modified_at": datetime.fromtimestamp(stat.st_mtime, tz=UTC),
                        "size": stat.st_size,
                    }
                )
            except OSError as e:
                logger.warning(f"Could not stat file {full}: {e}")

    return files


async def _read_file_content(
    file_path: str, filename: str, *, vision_llm=None, processing_mode: str = "basic"
) -> str:
    """Read file content via the unified ETL pipeline.

    All file types (plaintext, audio, direct-convert, document, image) are
    handled by ``EtlPipelineService``.
    """
    from app.etl_pipeline.cache import extract_with_cache
    from app.etl_pipeline.etl_document import EtlRequest, ProcessingMode

    mode = ProcessingMode.coerce(processing_mode)
    result = await extract_with_cache(
        EtlRequest(file_path=file_path, filename=filename, processing_mode=mode),
        vision_llm=vision_llm,
    )
    return result.markdown_content


def _content_hash(content: str, workspace_id: int) -> str:
    """SHA-256 hash of content scoped to a workspace.

    Matches the format used by ``compute_content_hash`` in the unified
    pipeline so that dedup checks are consistent.
    """
    import hashlib

    return hashlib.sha256(f"{workspace_id}:{content}".encode()).hexdigest()


def _compute_raw_file_hash(file_path: str) -> str:
    """SHA-256 hash of the raw file bytes.

    Much cheaper than ETL/OCR extraction -- only performs sequential I/O.
    Used as a pre-filter to skip expensive content extraction when the
    underlying file hasn't changed at all.
    """
    import hashlib

    h = hashlib.sha256()
    with open(file_path, "rb") as f:
        for chunk in iter(lambda: f.read(8192), b""):
            h.update(chunk)
    return h.hexdigest()


async def _compute_file_content_hash(
    file_path: str,
    filename: str,
    workspace_id: int,
    *,
    vision_llm=None,
    processing_mode: str = "basic",
) -> tuple[str, str]:
    """Read a file (via ETL if needed) and compute its content hash.

    Returns (content_text, content_hash).
    """
    content = await _read_file_content(
        file_path, filename, vision_llm=vision_llm, processing_mode=processing_mode
    )
    return content, _content_hash(content, workspace_id)


async def _store_original_file(
    session: AsyncSession,
    *,
    document_id: int,
    workspace_id: int,
    user_id: str,
    file_path: str,
    replace: bool,
) -> None:
    """Keep a copy of the source file so the document viewer can show it.

    Uploads store their original; folder-synced files only kept extracted text,
    so PDFs opened as "missing original". ``replace=False`` only backfills a
    document that has no stored original yet; ``replace=True`` swaps it for the
    current bytes (new or modified file). Best-effort: failures are logged and
    never break indexing.
    """
    import mimetypes

    from sqlalchemy import delete as sa_delete

    from app.file_storage.persistence.models import DocumentFile
    from app.file_storage.service import (
        get_document_file,
        purge_document_blobs,
        store_document_file,
    )

    try:
        async with session.begin_nested():
            if not replace:
                if await get_document_file(session, document_id=document_id):
                    return
            else:
                await purge_document_blobs(session, document_ids=[document_id])
                await session.execute(
                    sa_delete(DocumentFile).where(
                        DocumentFile.document_id == document_id
                    )
                )
            data = await asyncio.to_thread(Path(file_path).read_bytes)
            await store_document_file(
                session,
                document_id=document_id,
                workspace_id=workspace_id,
                data=data,
                filename=Path(file_path).name,
                mime_type=mimetypes.guess_type(file_path)[0],
                created_by_id=user_id,
            )
    except Exception as e:
        logger.warning(f"Could not store original for {file_path}: {e}")


async def _mirror_folder_structure(
    session: AsyncSession,
    folder_path: str,
    folder_name: str,
    workspace_id: int,
    user_id: str,
    root_folder_id: int | None = None,
    exclude_patterns: list[str] | None = None,
) -> tuple[dict[str, int], int]:
    """Mirror the local filesystem directory structure into DB Folder rows.

    Returns (mapping, root_folder_id) where mapping is
    relative_dir_path -> folder_id. The empty string key maps to the root folder.
    """
    root = Path(folder_path)
    if exclude_patterns is None:
        exclude_patterns = []

    subdirs: list[str] = []
    for dirpath, dirnames, _ in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in exclude_patterns]
        rel = Path(dirpath).relative_to(root)
        if any(part in exclude_patterns for part in rel.parts):
            continue
        rel_str = str(rel) if str(rel) != "." else ""
        if rel_str:
            subdirs.append(rel_str)

    subdirs.sort(key=lambda p: p.count(os.sep))

    mapping: dict[str, int] = {}

    if root_folder_id:
        existing = (
            await session.execute(select(Folder).where(Folder.id == root_folder_id))
        ).scalar_one_or_none()
        if existing:
            mapping[""] = existing.id
        else:
            root_folder_id = None

    if not root_folder_id:
        root_folder = Folder(
            name=folder_name,
            workspace_id=workspace_id,
            created_by_id=user_id,
            position="a0",
        )
        session.add(root_folder)
        await session.flush()
        mapping[""] = root_folder.id
        root_folder_id = root_folder.id

    for rel_dir in subdirs:
        dir_parts = Path(rel_dir).parts
        dir_name = dir_parts[-1]
        parent_rel = str(Path(*dir_parts[:-1])) if len(dir_parts) > 1 else ""

        parent_id = mapping.get(parent_rel, mapping[""])

        existing_folder = (
            await session.execute(
                select(Folder).where(
                    Folder.name == dir_name,
                    Folder.parent_id == parent_id,
                    Folder.workspace_id == workspace_id,
                )
            )
        ).scalar_one_or_none()

        if existing_folder:
            mapping[rel_dir] = existing_folder.id
        else:
            new_folder = Folder(
                name=dir_name,
                parent_id=parent_id,
                workspace_id=workspace_id,
                created_by_id=user_id,
                position="a0",
            )
            session.add(new_folder)
            await session.flush()
            mapping[rel_dir] = new_folder.id

    await session.flush()
    return mapping, root_folder_id


async def _resolve_folder_for_file(
    session: AsyncSession,
    rel_path: str,
    root_folder_id: int,
    workspace_id: int,
    user_id: str,
) -> int:
    """Given a file's relative path, ensure all parent Folder rows exist and
    return the folder_id for the file's immediate parent directory.

    For a file at "notes/daily/today.md", this ensures Folder rows exist for
    "notes" and "notes/daily", and returns the id of "notes/daily".
    For a file at "readme.md" (root level), returns root_folder_id.
    """
    parent_dir = str(Path(rel_path).parent)
    if parent_dir == ".":
        return root_folder_id

    parts = Path(parent_dir).parts
    current_parent_id = root_folder_id

    for part in parts:
        existing = (
            await session.execute(
                select(Folder).where(
                    Folder.name == part,
                    Folder.parent_id == current_parent_id,
                    Folder.workspace_id == workspace_id,
                )
            )
        ).scalar_one_or_none()

        if existing:
            current_parent_id = existing.id
        else:
            new_folder = Folder(
                name=part,
                parent_id=current_parent_id,
                workspace_id=workspace_id,
                created_by_id=user_id,
                position="a0",
            )
            session.add(new_folder)
            await session.flush()
            current_parent_id = new_folder.id

    return current_parent_id


async def _set_indexing_flag(session: AsyncSession, folder_id: int) -> None:
    folder = await session.get(Folder, folder_id)
    if folder:
        meta = dict(folder.folder_metadata or {})
        meta["indexing_in_progress"] = True
        folder.folder_metadata = meta
        await session.commit()


async def _clear_indexing_flag(session: AsyncSession, folder_id: int) -> None:
    try:
        folder = await session.get(Folder, folder_id)
        if folder:
            meta = dict(folder.folder_metadata or {})
            meta.pop("indexing_in_progress", None)
            folder.folder_metadata = meta
            await session.commit()
    except Exception:
        pass


async def _cleanup_empty_folder_chain(
    session: AsyncSession,
    folder_id: int,
    root_folder_id: int,
) -> None:
    """Walk up from folder_id toward root, deleting empty folders (no docs, no
    children). Stops at root_folder_id which is never deleted."""
    current_id = folder_id
    while current_id and current_id != root_folder_id:
        has_doc = (
            await session.execute(
                select(Document.id).where(Document.folder_id == current_id).limit(1)
            )
        ).scalar_one_or_none()
        if has_doc is not None:
            break

        has_child = (
            await session.execute(
                select(Folder.id).where(Folder.parent_id == current_id).limit(1)
            )
        ).scalar_one_or_none()
        if has_child is not None:
            break

        folder = (
            await session.execute(select(Folder).where(Folder.id == current_id))
        ).scalar_one_or_none()
        if not folder:
            break

        parent_id = folder.parent_id
        await session.delete(folder)
        await session.flush()
        current_id = parent_id


async def _cleanup_empty_folders(
    session: AsyncSession,
    root_folder_id: int,
    workspace_id: int,
    existing_dirs_on_disk: set[str],
    folder_mapping: dict[str, int],
    subtree_ids: list[int] | None = None,
) -> None:
    """Delete Folder rows that are empty (no docs, no children) and no longer on disk."""
    from sqlalchemy import delete as sa_delete

    id_to_rel: dict[int, str] = {fid: rel for rel, fid in folder_mapping.items() if rel}

    query = select(Folder).where(
        Folder.workspace_id == workspace_id,
        Folder.id != root_folder_id,
    )
    if subtree_ids is not None:
        query = query.where(Folder.id.in_(subtree_ids))

    all_folders = (await session.execute(query)).scalars().all()

    candidates: list[Folder] = []
    for folder in all_folders:
        rel = id_to_rel.get(folder.id)
        if rel and rel in existing_dirs_on_disk:
            continue
        candidates.append(folder)

    changed = True
    while changed:
        changed = False
        remaining: list[Folder] = []
        for folder in candidates:
            doc_exists = (
                await session.execute(
                    select(Document.id).where(Document.folder_id == folder.id).limit(1)
                )
            ).scalar_one_or_none()
            if doc_exists is not None:
                remaining.append(folder)
                continue

            child_exists = (
                await session.execute(
                    select(Folder.id).where(Folder.parent_id == folder.id).limit(1)
                )
            ).scalar_one_or_none()
            if child_exists is not None:
                remaining.append(folder)
                continue

            await session.execute(sa_delete(Folder).where(Folder.id == folder.id))
            changed = True
        candidates = remaining


def _build_connector_doc(
    title: str,
    content: str,
    relative_path: str,
    folder_name: str,
    *,
    workspace_id: int,
    user_id: str,
) -> ConnectorDocument:
    """Build a ConnectorDocument from a local file's extracted content."""
    unique_id = f"{folder_name}:{relative_path}"
    metadata = {
        "folder_name": folder_name,
        "file_path": relative_path,
        "document_type": "Local Folder File",
        "connector_type": "Local Folder",
    }

    return ConnectorDocument(
        title=title,
        source_markdown=content,
        unique_id=unique_id,
        document_type=DocumentType.LOCAL_FOLDER_FILE,
        workspace_id=workspace_id,
        connector_id=None,
        created_by_id=user_id,
        metadata=metadata,
    )


StatusReporter = Callable[[str], Awaitable[None]]

# Queue served by the dedicated file-indexing worker (one task per file).
LOCAL_FOLDER_FILES_QUEUE = (
    f"{os.getenv('CELERY_TASK_DEFAULT_QUEUE', 'surfsense')}.archivos"
)
# Seconds between progress checks while the per-file tasks run.
_PARALLEL_POLL_SECONDS = 3


def _parallel_indexing_enabled() -> bool:
    """Full scans fan files out to the file worker only when switched on."""
    return (
        os.getenv("LOCAL_FOLDER_PARALLEL_INDEXING", "false").strip().lower() == "true"
    )


async def _files_queue_has_consumer() -> bool:
    """True when some running worker listens on the per-file queue.

    Without one, dispatched tasks would wait forever, so the scan falls back
    to indexing the files itself.
    """
    from app.celery_app import celery_app

    def _check() -> bool:
        try:
            replies = celery_app.control.inspect(timeout=3).active_queues() or {}
        except Exception:
            return False
        return any(
            queue.get("name") == LOCAL_FOLDER_FILES_QUEUE
            for queues in replies.values()
            for queue in (queues or [])
        )

    return await asyncio.to_thread(_check)


async def _quick_skip_existing(
    session: AsyncSession,
    existing_document: Document,
    *,
    workspace_id: int,
    user_id: str,
    file_path: str,
    current_mtime: float,
) -> tuple[bool, str | None]:
    """Cheap unchanged-file checks (mtime, then raw bytes hash).

    Returns ``(skipped, raw_hash)``; ``raw_hash`` is ``None`` when the mtime
    check alone decided it.
    """
    stored_mtime = (existing_document.document_metadata or {}).get("mtime")
    if stored_mtime and abs(current_mtime - stored_mtime) < 1.0:
        if not DocumentStatus.is_state(existing_document.status, DocumentStatus.READY):
            existing_document.status = DocumentStatus.ready()
        # Backfill the viewable original for files synced before originals
        # were stored.
        await _store_original_file(
            session,
            document_id=existing_document.id,
            workspace_id=workspace_id,
            user_id=user_id,
            file_path=file_path,
            replace=False,
        )
        await session.commit()
        return True, None

    raw_hash = await asyncio.to_thread(_compute_raw_file_hash, file_path)
    stored_raw_hash = (existing_document.document_metadata or {}).get("raw_file_hash")
    if stored_raw_hash and stored_raw_hash == raw_hash:
        meta = dict(existing_document.document_metadata or {})
        meta["mtime"] = current_mtime
        existing_document.document_metadata = meta
        if not DocumentStatus.is_state(existing_document.status, DocumentStatus.READY):
            existing_document.status = DocumentStatus.ready()
        await session.commit()
        return True, raw_hash

    return False, raw_hash


async def _try_quick_skip(
    session: AsyncSession,
    *,
    workspace_id: int,
    user_id: str,
    folder_name: str,
    file_path: str,
    relative_path: str,
) -> bool:
    """True when the file is already indexed and unchanged (nothing to do)."""
    uid_hash = compute_identifier_hash(
        DocumentType.LOCAL_FOLDER_FILE.value,
        f"{folder_name}:{relative_path}",
        workspace_id,
    )
    existing = await check_document_by_unique_identifier(session, uid_hash)
    if not existing:
        return False
    skipped, _raw_hash = await _quick_skip_existing(
        session,
        existing,
        workspace_id=workspace_id,
        user_id=user_id,
        file_path=file_path,
        current_mtime=os.stat(file_path).st_mtime,
    )
    return skipped


async def index_scanned_file(
    session: AsyncSession,
    *,
    workspace_id: int,
    user_id: str,
    folder_name: str,
    folder_mapping: dict[str, int],
    file_path: str,
    relative_path: str,
    report: StatusReporter | None = None,
    progress_label: str = "",
    quick_checks: bool = True,
) -> str:
    """Index one file of a scanned folder end to end and commit it.

    Read -> chunk/embed -> commit, so the document is searchable as soon as
    this returns. Used both inline by a full scan and by the per-file Celery
    task (``quick_checks=False`` there: the scan already ran them).

    Returns ``"indexed"``, ``"skipped"`` or ``"failed"``.
    """

    async def _say(msg: str) -> None:
        if report:
            with contextlib.suppress(Exception):
                await report(msg)

    name = Path(file_path).name
    current_mtime = os.stat(file_path).st_mtime

    unique_identifier = f"{folder_name}:{relative_path}"
    unique_identifier_hash = compute_identifier_hash(
        DocumentType.LOCAL_FOLDER_FILE.value,
        unique_identifier,
        workspace_id,
    )
    existing_document = await check_document_by_unique_identifier(
        session, unique_identifier_hash
    )

    raw_hash: str | None = None
    if existing_document and quick_checks:
        skipped, raw_hash = await _quick_skip_existing(
            session,
            existing_document,
            workspace_id=workspace_id,
            user_id=user_id,
            file_path=file_path,
            current_mtime=current_mtime,
        )
        if skipped:
            return "skipped"

    label = "modificado" if existing_document else "nuevo"
    await _say(f"Leyendo archivo {progress_label}({label}): {name}")

    etl_credit_service = EtlCreditService(session)
    try:
        estimated_pages, _billable = await _check_credits_or_skip(
            etl_credit_service, user_id, file_path
        )
    except InsufficientCreditsError:
        logger.warning(f"Insufficient credits, skipping: {file_path}")
        return "failed"

    try:
        content, content_hash = await _compute_file_content_hash(
            file_path, relative_path, workspace_id
        )
    except Exception as read_err:
        logger.warning(f"Could not read {file_path}: {read_err}")
        return "skipped"

    if raw_hash is None:
        raw_hash = await asyncio.to_thread(_compute_raw_file_hash, file_path)

    if existing_document:
        # Same content and already chunked: just remember the file so the
        # next sweep skips it. A row left pending/processing by an
        # interrupted run falls through and gets indexed now.
        if existing_document.content_hash == content_hash and (
            DocumentStatus.is_state(existing_document.status, DocumentStatus.READY)
        ):
            meta = dict(existing_document.document_metadata or {})
            meta["mtime"] = current_mtime
            meta["raw_file_hash"] = raw_hash
            existing_document.document_metadata = meta
            await session.commit()
            return "skipped"

        if existing_document.content_hash != content_hash:
            await create_version_snapshot(session, existing_document)
    elif not content.strip():
        return "skipped"

    connector_doc = _build_connector_doc(
        title=name,
        content=content,
        relative_path=relative_path,
        folder_name=folder_name,
        workspace_id=workspace_id,
        user_id=user_id,
    )
    parent_dir = str(Path(relative_path).parent)
    if parent_dir == ".":
        parent_dir = ""
    connector_doc.folder_id = folder_mapping.get(parent_dir, folder_mapping.get(""))

    await _say(f"Indexando archivo {progress_label}: {name}")
    pipeline = IndexingPipelineService(session)
    documents = await pipeline.prepare_for_indexing([connector_doc])
    if not documents:
        # Unchanged or duplicate content: nothing to chunk.
        return "skipped"

    document = documents[0]
    result = await pipeline.index_unless_store_owns(document, connector_doc)

    # A deferral (``None``) recorded the row for the store's indexer to chunk;
    # still stamp mtime so the next sweep skips an unchanged file.
    if result is None or DocumentStatus.is_state(result.status, DocumentStatus.READY):
        doc_meta = dict(document.document_metadata or {})
        doc_meta["mtime"] = current_mtime
        doc_meta["raw_file_hash"] = raw_hash
        document.document_metadata = doc_meta

        await _store_original_file(
            session,
            document_id=document.id,
            workspace_id=workspace_id,
            user_id=user_id,
            file_path=file_path,
            replace=True,
        )

        final_pages = _compute_final_pages(
            etl_credit_service, estimated_pages, len(content)
        )
        await etl_credit_service.charge_credits(user_id, final_pages)
        await session.commit()
        return "indexed"

    return "failed"


async def _index_files_in_parallel(
    *,
    workspace_id: int,
    user_id: str,
    folder_name: str,
    folder_mapping: dict[str, int],
    files: list[dict],
    report: StatusReporter,
) -> tuple[int, int, int]:
    """Send one Celery task per file to the file worker and wait for them.

    Each task commits its own document, so files become searchable as they
    finish and an interrupted scan keeps everything already done.
    Returns ``(indexed, skipped, failed)``.
    """
    from celery import group

    from app.tasks.celery_tasks.document_tasks import index_local_folder_file_task

    signatures = [
        index_local_folder_file_task.s(
            workspace_id=workspace_id,
            user_id=user_id,
            folder_name=folder_name,
            folder_mapping=folder_mapping,
            file_path=f["path"],
            relative_path=f["relative_path"],
        ).set(queue=LOCAL_FOLDER_FILES_QUEUE)
        for f in files
    ]
    group_result = await asyncio.to_thread(group(signatures).apply_async)

    total = len(files)
    last_done = -1
    while not await asyncio.to_thread(group_result.ready):
        done = await asyncio.to_thread(group_result.completed_count)
        if done != last_done:
            await report(f"Indexando en paralelo: {done} de {total} archivos listos")
            last_done = done
        await asyncio.sleep(_PARALLEL_POLL_SECONDS)

    indexed = skipped = failed = 0
    for task_result in group_result.results:
        outcome = task_result.result if task_result.successful() else "failed"
        if outcome == "indexed":
            indexed += 1
        elif outcome == "skipped":
            skipped += 1
        else:
            failed += 1
    return indexed, skipped, failed


async def index_local_folder(
    session: AsyncSession,
    workspace_id: int,
    user_id: str,
    folder_path: str,
    folder_name: str,
    exclude_patterns: list[str] | None = None,
    file_extensions: list[str] | None = None,
    root_folder_id: int | None = None,
    target_file_paths: list[str] | None = None,
    on_heartbeat_callback: HeartbeatCallbackType | None = None,
    on_status_callback: Callable[[str], Awaitable[None]] | None = None,
) -> tuple[int, int, int | None, str | None]:
    """Index files from a local folder.

    ``on_status_callback`` (full-scan only) receives a human-readable line such
    as "Leyendo archivo 3 de 10: informe.pdf" each time a file starts being
    read or indexed, so the caller can surface it in the UI.

    Supports two modes:
    - Batch (target_file_paths set): processes 1..N files.
      Single-file uses the caller's session; multi-file fans out with per-file sessions.
    - Full scan (no target paths): walks entire folder, handles new/changed/deleted files.

    Returns (indexed_count, skipped_count, root_folder_id, error_or_warning_message).
    """
    task_logger = TaskLoggingService(session, workspace_id)

    log_entry = await task_logger.log_task_start(
        task_name="local_folder_indexing",
        source="local_folder_indexing_task",
        message=f"Starting local folder indexing for {folder_name}",
        metadata={
            "folder_path": folder_path,
            "user_id": str(user_id),
            "target_file_paths_count": len(target_file_paths)
            if target_file_paths
            else None,
        },
    )

    try:
        if not folder_path or not os.path.exists(folder_path):
            await task_logger.log_task_failure(
                log_entry,
                f"Folder path missing or does not exist: {folder_path}",
                "Folder not found",
                {},
            )
            return (
                0,
                0,
                root_folder_id,
                f"Folder path missing or does not exist: {folder_path}",
            )

        if exclude_patterns is None:
            exclude_patterns = DEFAULT_EXCLUDE_PATTERNS

        # ====================================================================
        # BATCH MODE (1..N files)
        # ====================================================================
        if target_file_paths:
            if root_folder_id:
                await _set_indexing_flag(session, root_folder_id)
            try:
                if len(target_file_paths) == 1:
                    indexed, skipped, err = await _index_single_file(
                        session=session,
                        workspace_id=workspace_id,
                        user_id=user_id,
                        folder_path=folder_path,
                        folder_name=folder_name,
                        target_file_path=target_file_paths[0],
                        root_folder_id=root_folder_id,
                        task_logger=task_logger,
                        log_entry=log_entry,
                    )
                    return indexed, skipped, root_folder_id, err

                indexed, failed, err = await _index_batch_files(
                    workspace_id=workspace_id,
                    user_id=user_id,
                    folder_path=folder_path,
                    folder_name=folder_name,
                    target_file_paths=target_file_paths,
                    root_folder_id=root_folder_id,
                    on_progress_callback=on_heartbeat_callback,
                )
                if err:
                    await task_logger.log_task_success(
                        log_entry,
                        f"Batch indexing: {indexed} indexed, {failed} failed",
                        {"indexed": indexed, "failed": failed},
                    )
                else:
                    await task_logger.log_task_success(
                        log_entry,
                        f"Batch indexing complete: {indexed} indexed",
                        {"indexed": indexed, "failed": failed},
                    )
                return indexed, failed, root_folder_id, err
            finally:
                if root_folder_id:
                    await _clear_indexing_flag(session, root_folder_id)

        # ====================================================================
        # FULL-SCAN MODE
        # ====================================================================

        await task_logger.log_task_progress(
            log_entry, "Mirroring folder structure", {"stage": "folder_mirror"}
        )

        folder_mapping, root_folder_id = await _mirror_folder_structure(
            session=session,
            folder_path=folder_path,
            folder_name=folder_name,
            workspace_id=workspace_id,
            user_id=user_id,
            root_folder_id=root_folder_id,
            exclude_patterns=exclude_patterns,
        )
        await session.flush()
        await _set_indexing_flag(session, root_folder_id)

        try:
            files = scan_folder(folder_path, file_extensions, exclude_patterns)
        except Exception as e:
            await task_logger.log_task_failure(
                log_entry, f"Failed to scan folder: {e}", "Scan error", {}
            )
            await _clear_indexing_flag(session, root_folder_id)
            return 0, 0, root_folder_id, f"Failed to scan folder: {e}"

        logger.info(f"Found {len(files)} files in folder")

        indexed_count = 0
        skipped_count = 0
        failed_count = 0

        total_files = len(files)

        async def _report(status_msg: str) -> None:
            if on_status_callback:
                with contextlib.suppress(Exception):
                    await on_status_callback(status_msg)

        # ================================================================
        # PHASE 1: Delete documents no longer on disk
        # ================================================================
        # Cheap (only paths are compared), so it runs first: removed files
        # disappear right away instead of after every file has been parsed.
        seen_unique_hashes: set[str] = {
            compute_identifier_hash(
                DocumentType.LOCAL_FOLDER_FILE.value,
                f"{folder_name}:{f['relative_path']}",
                workspace_id,
            )
            for f in files
        }

        all_root_folder_ids = set(folder_mapping.values())
        all_db_folders = (
            (
                await session.execute(
                    select(Folder.id).where(
                        Folder.workspace_id == workspace_id,
                    )
                )
            )
            .scalars()
            .all()
        )
        all_root_folder_ids.update(all_db_folders)

        all_folder_docs = (
            (
                await session.execute(
                    select(Document).where(
                        Document.document_type == DocumentType.LOCAL_FOLDER_FILE,
                        Document.workspace_id == workspace_id,
                        Document.folder_id.in_(list(all_root_folder_ids)),
                    )
                )
            )
            .scalars()
            .all()
        )

        for doc in all_folder_docs:
            if doc.unique_identifier_hash not in seen_unique_hashes:
                from app.file_storage.service import purge_document_blobs

                # Stored originals live outside the DB; drop them with the row.
                await purge_document_blobs(session, document_ids=[doc.id])
                await session.delete(doc)

        await session.commit()

        # ================================================================
        # PHASE 2: Index each file end to end
        # ================================================================
        # Every file is read -> chunked/embedded -> committed on its own, so
        # it is searchable as soon as it is done, only one file's text is held
        # in memory per process, and an interrupted run resumes where it
        # stopped (finished files carry their mtime/raw hash and are skipped).
        #
        # With parallel indexing on and a file worker running, unchanged files
        # are skipped here (cheap) and the rest go out as one Celery task per
        # file, which the file worker runs several at a time.
        use_parallel = (
            _parallel_indexing_enabled() and await _files_queue_has_consumer()
        )
        if _parallel_indexing_enabled() and not use_parallel:
            logger.warning(
                "Parallel folder indexing is on but no worker serves %s; "
                "indexing files one at a time instead.",
                LOCAL_FOLDER_FILES_QUEUE,
            )

        def _tally(outcome: str) -> None:
            nonlocal indexed_count, skipped_count, failed_count
            if outcome == "indexed":
                indexed_count += 1
            elif outcome == "skipped":
                skipped_count += 1
            else:
                failed_count += 1

        if use_parallel:
            pending_files: list[dict] = []
            for file_pos, file_info in enumerate(files, start=1):
                try:
                    if await _try_quick_skip(
                        session,
                        workspace_id=workspace_id,
                        user_id=user_id,
                        folder_name=folder_name,
                        file_path=file_info["path"],
                        relative_path=file_info["relative_path"],
                    ):
                        _tally("skipped")
                        continue
                except Exception as e:
                    logger.exception(f"Error checking {file_info.get('path')}: {e}")
                    with contextlib.suppress(Exception):
                        await session.rollback()
                    _tally("failed")
                    continue
                pending_files.append(file_info)
                if file_pos % 50 == 0:
                    await _report(f"Revisando archivos: {file_pos} de {total_files}")

            if pending_files:
                await _report(
                    f"Enviando {len(pending_files)} archivos a indexar en paralelo"
                )
                p_indexed, p_skipped, p_failed = await _index_files_in_parallel(
                    workspace_id=workspace_id,
                    user_id=user_id,
                    folder_name=folder_name,
                    folder_mapping=folder_mapping,
                    files=pending_files,
                    report=_report,
                )
                indexed_count += p_indexed
                skipped_count += p_skipped
                failed_count += p_failed
        else:
            for file_pos, file_info in enumerate(files, start=1):
                try:
                    outcome = await index_scanned_file(
                        session,
                        workspace_id=workspace_id,
                        user_id=user_id,
                        folder_name=folder_name,
                        folder_mapping=folder_mapping,
                        file_path=file_info["path"],
                        relative_path=file_info["relative_path"],
                        report=_report,
                        progress_label=f"{file_pos} de {total_files} ",
                    )
                except Exception as e:
                    logger.exception(f"Error indexing {file_info.get('path')}: {e}")
                    with contextlib.suppress(Exception):
                        await session.rollback()
                    outcome = "failed"

                _tally(outcome)
                if (
                    outcome == "indexed"
                    and on_heartbeat_callback
                    and indexed_count % 5 == 0
                ):
                    await on_heartbeat_callback(indexed_count)

        # Cleanup empty folders
        existing_dirs = set()
        for dirpath, dirnames, _ in os.walk(folder_path):
            dirnames[:] = [d for d in dirnames if d not in exclude_patterns]
            rel = str(Path(dirpath).relative_to(folder_path))
            if rel == ".":
                rel = ""
            if rel and not any(part in exclude_patterns for part in Path(rel).parts):
                existing_dirs.add(rel)

        root_fid = folder_mapping.get("")
        if root_fid:
            from app.services.folder_service import get_folder_subtree_ids

            subtree_ids = await get_folder_subtree_ids(session, root_fid)
            await _cleanup_empty_folders(
                session,
                root_fid,
                workspace_id,
                existing_dirs,
                folder_mapping,
                subtree_ids=subtree_ids,
            )

        try:
            await session.commit()
        except Exception as e:
            if "duplicate key value violates unique constraint" in str(e).lower():
                logger.warning(f"Duplicate key during commit: {e}")
                await session.rollback()
            else:
                raise

        warning_parts = []
        if failed_count > 0:
            warning_parts.append(f"{failed_count} failed")
        warning_message = ", ".join(warning_parts) if warning_parts else None

        await task_logger.log_task_success(
            log_entry,
            f"Completed local folder indexing for {folder_name}",
            {
                "indexed": indexed_count,
                "skipped": skipped_count,
                "failed": failed_count,
            },
        )

        await _clear_indexing_flag(session, root_folder_id)
        return indexed_count, skipped_count, root_folder_id, warning_message

    except SQLAlchemyError as e:
        logger.exception(f"Database error during local folder indexing: {e}")
        await session.rollback()
        await task_logger.log_task_failure(
            log_entry, f"DB error: {e}", "Database error", {}
        )
        if root_folder_id:
            await _clear_indexing_flag(session, root_folder_id)
        return 0, 0, root_folder_id, f"Database error: {e}"

    except Exception as e:
        logger.exception(f"Error during local folder indexing: {e}")
        await task_logger.log_task_failure(
            log_entry, f"Error: {e}", "Unexpected error", {}
        )
        if root_folder_id:
            await _clear_indexing_flag(session, root_folder_id)
        return 0, 0, root_folder_id, str(e)


BATCH_CONCURRENCY = 5


async def _index_batch_files(
    workspace_id: int,
    user_id: str,
    folder_path: str,
    folder_name: str,
    target_file_paths: list[str],
    root_folder_id: int | None,
    on_progress_callback: HeartbeatCallbackType | None = None,
) -> tuple[int, int, str | None]:
    """Process multiple files in parallel with bounded concurrency.

    Each file gets its own DB session so they can run concurrently.
    Returns (indexed_count, failed_count, error_summary_or_none).
    """
    semaphore = asyncio.Semaphore(BATCH_CONCURRENCY)
    indexed = 0
    failed = 0
    errors: list[str] = []
    lock = asyncio.Lock()
    completed = 0

    async def process_one(file_path: str) -> None:
        nonlocal indexed, failed, completed
        async with semaphore:
            try:
                async with get_celery_session_maker()() as file_session:
                    task_logger = TaskLoggingService(file_session, workspace_id)
                    log_entry = await task_logger.log_task_start(
                        task_name="local_folder_indexing",
                        source="local_folder_batch_indexing",
                        message=f"Batch: indexing {Path(file_path).name}",
                        metadata={"file_path": file_path},
                    )
                    ix, _sk, err = await _index_single_file(
                        session=file_session,
                        workspace_id=workspace_id,
                        user_id=user_id,
                        folder_path=folder_path,
                        folder_name=folder_name,
                        target_file_path=file_path,
                        root_folder_id=root_folder_id,
                        task_logger=task_logger,
                        log_entry=log_entry,
                    )
                    async with lock:
                        indexed += ix
                        if err:
                            failed += 1
                            errors.append(f"{Path(file_path).name}: {err}")
                        completed += 1
                        if on_progress_callback and completed % BATCH_CONCURRENCY == 0:
                            await on_progress_callback(completed)
            except Exception as exc:
                logger.exception(f"Batch: error processing {file_path}: {exc}")
                async with lock:
                    failed += 1
                    completed += 1
                    errors.append(f"{Path(file_path).name}: {exc}")

    await asyncio.gather(*[process_one(fp) for fp in target_file_paths])

    if on_progress_callback:
        await on_progress_callback(completed)

    error_summary = None
    if errors:
        error_summary = f"{failed} file(s) failed: " + "; ".join(errors[:5])
        if len(errors) > 5:
            error_summary += f" ... and {len(errors) - 5} more"

    return indexed, failed, error_summary


async def _index_single_file(
    session: AsyncSession,
    workspace_id: int,
    user_id: str,
    folder_path: str,
    folder_name: str,
    target_file_path: str,
    root_folder_id: int | None,
    task_logger,
    log_entry,
) -> tuple[int, int, str | None]:
    """Process a single file (chokidar real-time trigger)."""
    try:
        full_path = Path(target_file_path)
        if not full_path.exists():
            rel = str(full_path.relative_to(folder_path))
            unique_id = f"{folder_name}:{rel}"
            uid_hash = compute_identifier_hash(
                DocumentType.LOCAL_FOLDER_FILE.value, unique_id, workspace_id
            )
            existing = await check_document_by_unique_identifier(session, uid_hash)
            if existing:
                deleted_folder_id = existing.folder_id
                await session.delete(existing)
                await session.flush()
                if deleted_folder_id and root_folder_id:
                    await _cleanup_empty_folder_chain(
                        session, deleted_folder_id, root_folder_id
                    )
                await session.commit()
                return 0, 0, None
            return 0, 0, None

        rel_path = str(full_path.relative_to(folder_path))

        unique_id = f"{folder_name}:{rel_path}"
        uid_hash = compute_identifier_hash(
            DocumentType.LOCAL_FOLDER_FILE.value, unique_id, workspace_id
        )

        raw_hash = await asyncio.to_thread(_compute_raw_file_hash, str(full_path))

        existing = await check_document_by_unique_identifier(session, uid_hash)

        if existing:
            stored_raw_hash = (existing.document_metadata or {}).get("raw_file_hash")
            if stored_raw_hash and stored_raw_hash == raw_hash:
                mtime = full_path.stat().st_mtime
                meta = dict(existing.document_metadata or {})
                meta["mtime"] = mtime
                existing.document_metadata = meta
                if not DocumentStatus.is_state(existing.status, DocumentStatus.READY):
                    existing.status = DocumentStatus.ready()
                await session.commit()
                return 0, 0, None

        etl_credit_service = EtlCreditService(session)
        try:
            estimated_pages, _billable = await _check_credits_or_skip(
                etl_credit_service, user_id, str(full_path)
            )
        except InsufficientCreditsError as e:
            return 0, 1, f"Insufficient credits: {e}"

        try:
            content, content_hash = await _compute_file_content_hash(
                str(full_path), full_path.name, workspace_id
            )
        except Exception as e:
            return 0, 1, f"Could not read file: {e}"

        if not content.strip():
            return 0, 1, None

        if existing:
            if existing.content_hash == content_hash:
                mtime = full_path.stat().st_mtime
                meta = dict(existing.document_metadata or {})
                meta["mtime"] = mtime
                meta["raw_file_hash"] = raw_hash
                existing.document_metadata = meta
                await session.commit()
                return 0, 1, None

            await create_version_snapshot(session, existing)

        mtime = full_path.stat().st_mtime

        connector_doc = _build_connector_doc(
            title=full_path.name,
            content=content,
            relative_path=rel_path,
            folder_name=folder_name,
            workspace_id=workspace_id,
            user_id=user_id,
        )

        if root_folder_id:
            connector_doc.folder_id = await _resolve_folder_for_file(
                session, rel_path, root_folder_id, workspace_id, user_id
            )

        pipeline = IndexingPipelineService(session)
        documents = await pipeline.prepare_for_indexing([connector_doc])

        if not documents:
            return 0, 1, None

        db_doc = documents[0]

        result = await pipeline.index_unless_store_owns(db_doc, connector_doc)

        await session.refresh(db_doc)
        doc_meta = dict(db_doc.document_metadata or {})
        doc_meta["mtime"] = mtime
        doc_meta["raw_file_hash"] = raw_hash
        db_doc.document_metadata = doc_meta
        await session.commit()

        # A deferral (``None``) is a success: the store's indexer owns its chunks.
        indexed = (
            1
            if result is None
            or DocumentStatus.is_state(db_doc.status, DocumentStatus.READY)
            else 0
        )
        failed_msg = None if indexed else "Indexing failed"

        if indexed:
            final_pages = _compute_final_pages(
                etl_credit_service, estimated_pages, len(content)
            )
            await etl_credit_service.charge_credits(user_id, final_pages)
            await task_logger.log_task_success(
                log_entry,
                f"Single file indexed: {rel_path}",
                {"file": rel_path, "pages_processed": final_pages},
            )
        return indexed, 0 if indexed else 1, failed_msg

    except Exception as e:
        logger.exception(f"Error indexing single file {target_file_path}: {e}")
        await session.rollback()
        return 0, 0, str(e)


# ========================================================================
# Upload-based folder indexing (works for all deployment modes)
# ========================================================================


async def _mirror_folder_structure_from_paths(
    session: AsyncSession,
    relative_paths: list[str],
    folder_name: str,
    workspace_id: int,
    user_id: str,
    root_folder_id: int | None = None,
) -> tuple[dict[str, int], int]:
    """Create DB Folder rows from a list of relative file paths.

    Unlike ``_mirror_folder_structure`` this does not walk the filesystem;
    it derives the directory tree from the paths provided by the client.

    Returns (mapping, root_folder_id) where mapping is
    relative_dir_path -> folder_id.  The empty-string key maps to root.
    """
    dir_set: set[str] = set()
    for rp in relative_paths:
        parent = str(Path(rp).parent)
        if parent == ".":
            continue
        parts = Path(parent).parts
        for i in range(len(parts)):
            dir_set.add(str(Path(*parts[: i + 1])))

    subdirs = sorted(dir_set, key=lambda p: p.count(os.sep))

    mapping: dict[str, int] = {}

    if root_folder_id:
        existing = (
            await session.execute(select(Folder).where(Folder.id == root_folder_id))
        ).scalar_one_or_none()
        if existing:
            mapping[""] = existing.id
        else:
            root_folder_id = None

    if not root_folder_id:
        root_folder = Folder(
            name=folder_name,
            workspace_id=workspace_id,
            created_by_id=user_id,
            position="a0",
        )
        session.add(root_folder)
        await session.flush()
        mapping[""] = root_folder.id
        root_folder_id = root_folder.id

    for rel_dir in subdirs:
        dir_parts = Path(rel_dir).parts
        dir_name = dir_parts[-1]
        parent_rel = str(Path(*dir_parts[:-1])) if len(dir_parts) > 1 else ""

        parent_id = mapping.get(parent_rel, mapping[""])

        existing_folder = (
            await session.execute(
                select(Folder).where(
                    Folder.name == dir_name,
                    Folder.parent_id == parent_id,
                    Folder.workspace_id == workspace_id,
                )
            )
        ).scalar_one_or_none()

        if existing_folder:
            mapping[rel_dir] = existing_folder.id
        else:
            new_folder = Folder(
                name=dir_name,
                parent_id=parent_id,
                workspace_id=workspace_id,
                created_by_id=user_id,
                position="a0",
            )
            session.add(new_folder)
            await session.flush()
            mapping[rel_dir] = new_folder.id

    await session.flush()
    return mapping, root_folder_id


UPLOAD_BATCH_CONCURRENCY = 5


async def index_uploaded_files(
    session: AsyncSession,
    workspace_id: int,
    user_id: str,
    folder_name: str,
    root_folder_id: int,
    file_mappings: list[dict],
    on_heartbeat_callback: HeartbeatCallbackType | None = None,
    use_vision_llm: bool = False,
    processing_mode: str = "basic",
) -> tuple[int, int, str | None]:
    """Index files uploaded from the desktop app via temp paths.

    Each entry in *file_mappings* is ``{temp_path, relative_path, filename}``.
    This function mirrors the folder structure from the provided relative
    paths, then indexes each file exactly like ``_index_single_file`` but
    reads from the temp path.  Temp files are cleaned up after processing.

    Returns ``(indexed_count, failed_count, error_summary_or_none)``.
    """
    from app.etl_pipeline.etl_document import ProcessingMode

    mode = ProcessingMode.coerce(processing_mode)

    task_logger = TaskLoggingService(session, workspace_id)
    log_entry = await task_logger.log_task_start(
        task_name="local_folder_indexing",
        source="uploaded_folder_indexing",
        message=f"Indexing {len(file_mappings)} uploaded file(s) for {folder_name}",
        metadata={"file_count": len(file_mappings), "processing_mode": mode.value},
    )

    try:
        all_relative_paths = [m["relative_path"] for m in file_mappings]
        _folder_mapping, root_folder_id = await _mirror_folder_structure_from_paths(
            session=session,
            relative_paths=all_relative_paths,
            folder_name=folder_name,
            workspace_id=workspace_id,
            user_id=user_id,
            root_folder_id=root_folder_id,
        )
        await session.flush()

        await _set_indexing_flag(session, root_folder_id)

        etl_credit_service = EtlCreditService(session)
        pipeline = IndexingPipelineService(session)

        vision_llm_instance = None
        if use_vision_llm:
            from app.services.llm_service import get_vision_llm

            vision_llm_instance = await get_vision_llm(session, workspace_id)

        indexed_count = 0
        failed_count = 0
        errors: list[str] = []

        for i, mapping in enumerate(file_mappings):
            temp_path = mapping["temp_path"]
            relative_path = mapping["relative_path"]
            filename = mapping["filename"]

            try:
                unique_id = f"{folder_name}:{relative_path}"
                uid_hash = compute_identifier_hash(
                    DocumentType.LOCAL_FOLDER_FILE.value,
                    unique_id,
                    workspace_id,
                )

                raw_hash = await asyncio.to_thread(_compute_raw_file_hash, temp_path)

                existing = await check_document_by_unique_identifier(session, uid_hash)

                if existing:
                    stored_raw_hash = (existing.document_metadata or {}).get(
                        "raw_file_hash"
                    )
                    if stored_raw_hash and stored_raw_hash == raw_hash:
                        meta = dict(existing.document_metadata or {})
                        meta["mtime"] = datetime.now(UTC).timestamp()
                        existing.document_metadata = meta
                        if not DocumentStatus.is_state(
                            existing.status, DocumentStatus.READY
                        ):
                            existing.status = DocumentStatus.ready()
                        await session.commit()
                        continue

                try:
                    estimated_pages, _billable_pages = await _check_credits_or_skip(
                        etl_credit_service,
                        user_id,
                        temp_path,
                        page_multiplier=mode.page_multiplier,
                    )
                except InsufficientCreditsError:
                    logger.warning(f"Insufficient credits, skipping: {relative_path}")
                    failed_count += 1
                    continue

                try:
                    content, content_hash = await _compute_file_content_hash(
                        temp_path,
                        filename,
                        workspace_id,
                        vision_llm=vision_llm_instance,
                        processing_mode=mode.value,
                    )
                except Exception as e:
                    logger.warning(f"Could not read {relative_path}: {e}")
                    failed_count += 1
                    errors.append(f"{filename}: {e}")
                    continue

                if not content.strip():
                    failed_count += 1
                    continue

                if existing:
                    if existing.content_hash == content_hash:
                        meta = dict(existing.document_metadata or {})
                        meta["mtime"] = datetime.now(UTC).timestamp()
                        meta["raw_file_hash"] = raw_hash
                        existing.document_metadata = meta
                        if not DocumentStatus.is_state(
                            existing.status, DocumentStatus.READY
                        ):
                            existing.status = DocumentStatus.ready()
                        await session.commit()
                        continue

                    await create_version_snapshot(session, existing)

                connector_doc = _build_connector_doc(
                    title=filename,
                    content=content,
                    relative_path=relative_path,
                    folder_name=folder_name,
                    workspace_id=workspace_id,
                    user_id=user_id,
                )

                connector_doc.folder_id = await _resolve_folder_for_file(
                    session,
                    relative_path,
                    root_folder_id,
                    workspace_id,
                    user_id,
                )

                documents = await pipeline.prepare_for_indexing([connector_doc])
                if not documents:
                    failed_count += 1
                    continue

                db_doc = documents[0]

                result = await pipeline.index_unless_store_owns(db_doc, connector_doc)

                await session.refresh(db_doc)
                doc_meta = dict(db_doc.document_metadata or {})
                doc_meta["mtime"] = datetime.now(UTC).timestamp()
                doc_meta["raw_file_hash"] = raw_hash
                db_doc.document_metadata = doc_meta
                await session.commit()

                # A deferral (``None``) is a success: the store's indexer owns its
                # chunks, and the file is still billed for the pages it processed.
                if result is None or DocumentStatus.is_state(
                    db_doc.status, DocumentStatus.READY
                ):
                    indexed_count += 1
                    final_pages = _compute_final_pages(
                        etl_credit_service, estimated_pages, len(content)
                    )
                    final_billable = final_pages * mode.page_multiplier
                    await etl_credit_service.charge_credits(user_id, final_billable)
                else:
                    failed_count += 1

                if on_heartbeat_callback and (i + 1) % 5 == 0:
                    await on_heartbeat_callback(i + 1)

            except Exception as e:
                logger.exception(f"Error indexing uploaded file {relative_path}: {e}")
                await session.rollback()
                failed_count += 1
                errors.append(f"{filename}: {e}")
            finally:
                with contextlib.suppress(OSError):
                    os.unlink(temp_path)

        error_summary = None
        if errors:
            error_summary = f"{failed_count} file(s) failed: " + "; ".join(errors[:5])
            if len(errors) > 5:
                error_summary += f" ... and {len(errors) - 5} more"

        await task_logger.log_task_success(
            log_entry,
            f"Upload indexing complete: {indexed_count} indexed, {failed_count} failed",
            {"indexed": indexed_count, "failed": failed_count},
        )

        return indexed_count, failed_count, error_summary

    except SQLAlchemyError as e:
        logger.exception(f"Database error during uploaded file indexing: {e}")
        await session.rollback()
        await task_logger.log_task_failure(
            log_entry, f"DB error: {e}", "Database error", {}
        )
        return 0, 0, f"Database error: {e}"

    except Exception as e:
        logger.exception(f"Error during uploaded file indexing: {e}")
        await task_logger.log_task_failure(
            log_entry, f"Error: {e}", "Unexpected error", {}
        )
        return 0, 0, str(e)

    finally:
        await _clear_indexing_flag(session, root_folder_id)
