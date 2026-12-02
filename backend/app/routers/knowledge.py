"""Knowledge base ingestion — the write side of care retrieval.

Retrieval has always existed; nothing ever wrote to the table it reads. `KnowledgeChunk` had
a model, a migration and a query, and no endpoint, so every tenant had zero chunks and the
care engine's `append_kb` appended nothing to anything.

These endpoints close that: a document is chunked, each chunk is embedded with the same
encoder retrieval uses, and the rows are stored against the tenant. Console-only — they are
not in main.PUBLISHED_ROUTES, so they stay out of the customer-facing OpenAPI document.
"""
from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.permissions import KNOWLEDGE_MANAGE, KNOWLEDGE_VIEW
from app.auth.platform_deps import (
    AdminContext,
    ensure_tenant_access,
    require_capability,
)
from app.database import get_db
from app.models import KnowledgeChunk
from app.observability import get_logger
from app.services.knowledge_search import chunk_text, embed_texts

router = APIRouter()
_logger = get_logger(__name__)

# Both bounds are time budgets rather than round numbers.
#
# Embedding is batched, and measured on this machine a passage costs about 6ms in a batch
# (against 14ms one at a time). Three thousand passages is therefore roughly 18 seconds —
# long for a web request, but a document this size is a rare one-off and a bank would rather
# wait than split its policy manual by hand. A real bank handbook runs a few hundred
# passages; the first limit here was 400, which rejected a 673-passage document for no
# better reason than that 400 sounded careful.
#
# Past this, ingestion genuinely does belong in a background job with a progress indicator,
# because the wait stops being a pause and starts being a timeout.
MAX_DOCUMENT_BYTES = 10 * 1024 * 1024
MAX_CHUNKS_PER_DOCUMENT = 3000

_TEXT_SUFFIXES = (".txt", ".md", ".markdown", ".csv")


class IngestOut(BaseModel):
    document_name: str
    chunks_created: int
    chunks_replaced: int
    characters: int
    embedded: bool = Field(
        description="False when the encoder was unavailable; chunks are stored but "
                    "unsearchable until re-ingested."
    )


class DocumentSummary(BaseModel):
    document_name: str
    chunks: int
    category: str | None = None


def _extract_text(filename: str, raw: bytes) -> str:
    """Plain text from an uploaded document, or a 400 explaining why not."""
    lower = (filename or "").lower()
    if lower.endswith(_TEXT_SUFFIXES):
        for encoding in ("utf-8", "utf-8-sig", "latin-1"):
            try:
                return raw.decode(encoding)
            except UnicodeDecodeError:
                continue
        raise HTTPException(status_code=400, detail="Could not decode file as text.")
    if lower.endswith(".docx"):
        try:
            import io

            from docx import Document
        except ImportError:
            raise HTTPException(
                status_code=400,
                detail="DOCX support requires python-docx. Upload .txt or .md instead.",
            )
        doc = Document(io.BytesIO(raw))
        return "\n\n".join(p.text for p in doc.paragraphs if p.text.strip())
    if lower.endswith(".pdf"):
        return _extract_pdf_text(raw)
    raise HTTPException(
        status_code=400,
        detail=f"Unsupported file type. Supported: {', '.join(_TEXT_SUFFIXES)}, .docx, .pdf",
    )


def _extract_pdf_text(raw: bytes) -> str:
    """Text from a PDF, with paragraph structure preserved where the file allows it.

    PDFs carry no paragraph markup — a page is positioned glyphs — so pypdf returns text with
    a line break at the end of every visual line. Feeding that straight to the chunker would
    make each line its own paragraph and destroy the topical grouping chunking depends on.
    The joining below reconstructs paragraphs: a blank line ends one, and a line that simply
    ran out of width is rejoined to the next.
    """
    try:
        import io

        from pypdf import PdfReader
    except ImportError:
        raise HTTPException(
            status_code=400,
            detail="PDF support requires pypdf (pip install pypdf). "
                   "Upload .txt, .md or .docx in the meantime.",
        )

    try:
        reader = PdfReader(io.BytesIO(raw))
    except Exception as exc:  # noqa: BLE001 - malformed upload, not a server fault
        raise HTTPException(status_code=400, detail=f"Could not read PDF: {exc}") from exc

    if getattr(reader, "is_encrypted", False):
        # pypdf can sometimes open these with an empty password; if not, say so plainly
        # rather than returning a document that silently extracted to nothing.
        try:
            reader.decrypt("")
        except Exception:  # noqa: BLE001
            raise HTTPException(
                status_code=400,
                detail="PDF is password-protected. Remove the password and upload again.",
            )

    pages: list[str] = []
    for page in reader.pages:
        try:
            pages.append(page.extract_text() or "")
        except Exception:  # noqa: BLE001 - one bad page must not lose the whole document
            _logger.warning("knowledge_pdf_page_unreadable")
            pages.append("")

    body = _reflow_pdf_lines("\n".join(pages))
    if not body.strip():
        # Overwhelmingly means a scanned document: images of text, with no text layer. That
        # needs OCR, which this does not do, and an empty knowledge base is a worse outcome
        # than a clear refusal.
        raise HTTPException(
            status_code=400,
            detail="No text found in this PDF. If it is a scan, it needs OCR first — "
                   "the file contains images rather than selectable text.",
        )
    return body


def _reflow_pdf_lines(text: str) -> str:
    """Turn per-visual-line breaks back into paragraphs.

    The signal is line *width*, not length alone. A line that runs the full width of the
    column was broken by the margin and continues; a line that stops short ended because the
    text did. So a paragraph break is a line that both ends in sentence punctuation and falls
    short of the column width.

    An earlier version required the line to be over 40 characters, on the theory that short
    lines were noise. That is exactly backwards — the *last* line of a wrapped paragraph is
    usually short, so a 12-character "no flat fee." failed the test and the next topic was
    glued onto it. Two subjects then shared one chunk and one embedding.
    """
    lines = [ln.strip() for ln in (text or "").replace("\r\n", "\n").split("\n")]
    non_empty = [ln for ln in lines if ln]
    if not non_empty:
        return ""
    # The column width, taken from the document itself so it holds for any page size or font.
    # 0.9 leaves room for a line that happens to end a word or two shy of the margin.
    width_threshold = max(len(ln) for ln in non_empty) * 0.9

    paragraphs: list[str] = []
    current: list[str] = []
    for stripped in lines:
        if not stripped:
            if current:
                paragraphs.append(" ".join(current))
                current = []
            continue
        current.append(stripped)
        if stripped.endswith((".", "!", "?", ":")) and len(stripped) < width_threshold:
            paragraphs.append(" ".join(current))
            current = []
    if current:
        paragraphs.append(" ".join(current))
    return "\n\n".join(p for p in paragraphs if p.strip())


async def _store_document(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    document_name: str,
    body: str,
    category: str | None,
) -> IngestOut:
    chunks = chunk_text(body)
    if not chunks:
        raise HTTPException(status_code=400, detail="Document contained no readable text.")
    if len(chunks) > MAX_CHUNKS_PER_DOCUMENT:
        raise HTTPException(
            status_code=413,
            detail=f"Document produced {len(chunks)} chunks; the limit is "
                   f"{MAX_CHUNKS_PER_DOCUMENT}. Split it and upload the parts separately.",
        )

    # Re-uploading a document replaces it rather than duplicating it. Without this, a
    # corrected policy would sit alongside the version it corrects and retrieval would
    # sometimes return the stale one, with nothing to indicate which was current.
    existing = (await db.execute(
        select(func.count()).select_from(KnowledgeChunk).where(
            KnowledgeChunk.tenant_id == tenant_id,
            KnowledgeChunk.document_name == document_name,
        )
    )).scalar() or 0
    if existing:
        await db.execute(
            delete(KnowledgeChunk).where(
                KnowledgeChunk.tenant_id == tenant_id,
                KnowledgeChunk.document_name == document_name,
            )
        )

    # One batched pass rather than a call per chunk — see embed_texts.
    vectors = embed_texts(chunks)
    embedded_any = any(v for v in vectors)
    for index, (content, vector) in enumerate(zip(chunks, vectors)):
        db.add(KnowledgeChunk(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            document_name=document_name,
            chunk_index=index,
            content=content,
            # Stored as [] when the encoder is unavailable. Retrieval skips those rather than
            # scoring them, so the document is inert until re-ingested — visible in the
            # `embedded` flag below rather than failing silently at question time.
            embedding=vector or [],
            category=category,
        ))
    await db.commit()

    _logger.info(
        "knowledge_document_ingested",
        tenant_id=str(tenant_id), document=document_name,
        chunks=len(chunks), replaced=int(existing), embedded=embedded_any,
    )
    return IngestOut(
        document_name=document_name,
        chunks_created=len(chunks),
        chunks_replaced=int(existing),
        characters=len(body),
        embedded=embedded_any,
    )


@router.post("/knowledge/upload", response_model=IngestOut)
async def upload_knowledge_document(
    tenant_id: uuid.UUID = Query(..., description="Tenant this document belongs to"),
    category: str | None = Query(None, description="Optional label, e.g. 'fees' or 'cards'"),
    file: UploadFile = File(...),
    admin: AdminContext = Depends(require_capability(KNOWLEDGE_MANAGE)),
    db: AsyncSession = Depends(get_db),
):
    """Ingest a document into a tenant's care knowledge base.

    The file is split into chunks, each chunk is embedded, and the results are stored against
    the tenant. From then on a customer question that is genuinely similar to a chunk will
    retrieve it; questions that are not similar retrieve nothing.

    Uploading the same filename again replaces that document rather than adding a second
    copy. Accepts .txt, .md, .csv and .docx.
    """
    await ensure_tenant_access(db, admin, tenant_id)
    if not file.filename:
        raise HTTPException(status_code=400, detail="Missing filename")
    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=400, detail="Empty file")
    if len(raw) > MAX_DOCUMENT_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"File exceeds {MAX_DOCUMENT_BYTES // (1024 * 1024)}MB.",
        )
    body = _extract_text(str(file.filename), raw)
    return await _store_document(db, tenant_id, str(file.filename), body, category)


class TextIngestIn(BaseModel):
    document_name: str = Field(..., min_length=1, max_length=255)
    content: str = Field(..., min_length=1)
    category: str | None = None


@router.post("/knowledge/text", response_model=IngestOut)
async def ingest_knowledge_text(
    payload: TextIngestIn,
    tenant_id: uuid.UUID = Query(..., description="Tenant this document belongs to"),
    admin: AdminContext = Depends(require_capability(KNOWLEDGE_MANAGE)),
    db: AsyncSession = Depends(get_db),
):
    """Same as the upload endpoint, for text pasted into the console rather than a file."""
    await ensure_tenant_access(db, admin, tenant_id)
    if len(payload.content.encode("utf-8")) > MAX_DOCUMENT_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"Content exceeds {MAX_DOCUMENT_BYTES // (1024 * 1024)}MB.",
        )
    return await _store_document(
        db, tenant_id, payload.document_name, payload.content, payload.category
    )


@router.get("/knowledge", response_model=list[DocumentSummary])
async def list_knowledge_documents(
    tenant_id: uuid.UUID = Query(...),
    admin: AdminContext = Depends(require_capability(KNOWLEDGE_VIEW)),
    db: AsyncSession = Depends(get_db),
):
    """What this tenant's care assistant can currently draw on."""
    await ensure_tenant_access(db, admin, tenant_id)
    rows = (await db.execute(
        select(
            KnowledgeChunk.document_name,
            func.count().label("chunks"),
            func.min(KnowledgeChunk.category).label("category"),
        )
        .where(KnowledgeChunk.tenant_id == tenant_id)
        .group_by(KnowledgeChunk.document_name)
        .order_by(KnowledgeChunk.document_name)
    )).all()
    return [
        DocumentSummary(document_name=r.document_name, chunks=r.chunks, category=r.category)
        for r in rows
    ]


@router.delete("/knowledge")
async def delete_knowledge_document(
    tenant_id: uuid.UUID = Query(...),
    document_name: str = Query(..., description="Exactly as returned by GET /knowledge"),
    admin: AdminContext = Depends(require_capability(KNOWLEDGE_MANAGE)),
    db: AsyncSession = Depends(get_db),
):
    """Withdraw a document. Needed as much as ingestion: a superseded policy that stays
    searchable will keep being quoted to customers as though it were current."""
    await ensure_tenant_access(db, admin, tenant_id)
    result = await db.execute(
        delete(KnowledgeChunk).where(
            KnowledgeChunk.tenant_id == tenant_id,
            KnowledgeChunk.document_name == document_name,
        )
    )
    await db.commit()
    removed = int(result.rowcount or 0)
    if not removed:
        raise HTTPException(status_code=404, detail="No such document for this tenant.")
    _logger.info(
        "knowledge_document_deleted",
        tenant_id=str(tenant_id), document=document_name, chunks=removed,
    )
    return {"document_name": document_name, "chunks_removed": removed}
