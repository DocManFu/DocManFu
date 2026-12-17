import csv
import io
import logging
import re
import uuid
from datetime import date, datetime, timezone
from pathlib import Path
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel
from sqlalchemy import and_, case, func, literal_column, not_, or_, text
from sqlalchemy.orm import Session, selectinload

from app.core.auth import get_current_user, require_write_access
from app.core.config import settings
from app.core.search import update_search_vector
from app.core.search_query import (
    Term,
    normalize_type,
    parse_period,
    parse_query,
    parse_relative,
)
from app.core.settings_service import get_setting
from app.db.deps import get_db
from app.models.document import Document
from app.models.processing_job import JobType, ProcessingJob
from app.models.tag import Tag, document_tags
from app.models.user import User

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/documents", tags=["documents"])

# Allowed upload file types: extension → MIME type
ALLOWED_UPLOAD_TYPES: dict[str, str] = {
    ".pdf": "application/pdf",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".tif": "image/tiff",
    ".tiff": "image/tiff",
    ".webp": "image/webp",
}


# --- Response Models ---


class TagResponse(BaseModel):
    id: UUID
    name: str
    color: str

    model_config = {"from_attributes": True}


class DocumentListItem(BaseModel):
    id: UUID
    filename: str
    original_name: str
    ai_generated_name: str | None
    document_type: str | None
    mime_type: str
    file_size: int
    upload_date: datetime
    processed_date: datetime | None
    tags: list[TagResponse]
    bill_status: str | None = None
    bill_due_date: date | None = None
    bill_paid_at: datetime | None = None

    model_config = {"from_attributes": True}


class DocumentDetail(BaseModel):
    id: UUID
    filename: str
    original_name: str
    content_text: str | None
    ai_generated_name: str | None
    document_type: str | None
    ai_metadata: dict | None
    notes: str | None
    file_path: str
    mime_type: str
    file_size: int
    upload_date: datetime
    processed_date: datetime | None
    created_at: datetime
    updated_at: datetime
    tags: list[TagResponse]
    bill_status: str | None = None
    bill_due_date: date | None = None
    bill_paid_at: datetime | None = None

    model_config = {"from_attributes": True}


class PaginatedResponse(BaseModel):
    documents: list[DocumentListItem]
    total: int
    offset: int
    limit: int


class SearchResultItem(BaseModel):
    id: UUID
    filename: str
    original_name: str
    ai_generated_name: str | None
    document_type: str | None
    mime_type: str
    file_size: int
    upload_date: datetime
    processed_date: datetime | None
    tags: list[TagResponse]
    headline: str | None = None
    rank: float = 0.0
    document_date: str | None = None  # AI-extracted date, else upload date

    model_config = {"from_attributes": True}


class SearchTerm(BaseModel):
    key: str
    value: str
    negated: bool
    start: int
    end: int


class FacetValue(BaseModel):
    value: str
    count: int


class SearchFacets(BaseModel):
    types: list[FacetValue]
    tags: list[FacetValue]
    years: list[FacetValue]


class SearchPaginatedResponse(BaseModel):
    documents: list[SearchResultItem]
    total: int
    offset: int
    limit: int
    terms: list[SearchTerm] = []
    errors: list[str] = []
    facets: SearchFacets | None = None


class UploadResponse(BaseModel):
    id: UUID
    filename: str
    original_name: str
    file_size: int
    upload_date: datetime
    job_id: UUID | None
    message: str


class DocumentUpdateRequest(BaseModel):
    original_name: str | None = None
    tags: list[str] | None = None  # Tag names — found or created
    ai_generated_name: str | None = None
    document_type: str | None = None
    ai_metadata: dict | None = None
    notes: str | None = None


class ReprocessResponse(BaseModel):
    jobs: list[dict]
    message: str


class BulkTagRequest(BaseModel):
    document_ids: list[UUID]
    add_tags: list[str] = []
    remove_tags: list[str] = []


class BulkDeleteRequest(BaseModel):
    document_ids: list[UUID]


class BulkReprocessRequest(BaseModel):
    document_ids: list[UUID]


# --- Helpers ---


def _get_document_or_404(db: Session, document_id: UUID, user: User) -> Document:
    query = db.query(Document).filter(
        Document.id == document_id, Document.deleted_at.is_(None)
    )
    if user.role != "admin":
        query = query.filter(Document.user_id == user.id)
    doc = query.first()
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")
    return doc


# --- Endpoints ---
# NOTE: /search and /upload MUST be defined before /{document_id} routes


# Document date for date filters: the AI-extracted YYYY-MM-DD when well-formed,
# else the upload date. Compared as ISO strings so a malformed value can't
# raise a cast error.
_ISO_DATE = r"^\d{4}-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])$"
_doc_date = case(
    (
        Document.ai_metadata["date"].astext.op("~")(_ISO_DATE),
        Document.ai_metadata["date"].astext,
    ),
    else_=func.to_char(Document.upload_date, "YYYY-MM-DD"),
)


def _utf16_len(value: str) -> int:
    """Length in UTF-16 code units — the offsets JavaScript string slicing uses."""
    return len(value.encode("utf-16-le")) // 2


def _like(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _ilike(column, value: str):
    return func.coalesce(column, "").ilike(_like(value), escape="\\")


def _term_condition(term: Term):
    key, value = term.key, term.value
    lowered = value.lower()
    if key == "title":
        return or_(
            _ilike(Document.original_name, value),
            _ilike(Document.ai_generated_name, value),
        )
    if key == "ocr":
        return _ilike(Document.content_text, value)
    if key == "tag":
        return Document.tags.any(func.lower(Tag.name) == lowered)
    if key == "type":
        return Document.document_type == normalize_type(value)
    if key == "company":
        return _ilike(Document.ai_metadata["company"].astext, value)
    if key == "notes":
        return _ilike(Document.notes, value)
    if key == "is":
        if lowered == "untagged":
            return ~Document.tags.any()
        if lowered == "untyped":
            return Document.document_type.is_(None)
        if lowered == "bill":
            return Document.bill_status.isnot(None)
        if lowered == "overdue":
            return and_(
                Document.bill_status == "unpaid",
                Document.bill_due_date < date.today(),
            )
        return Document.bill_status == lowered  # paid / unpaid / dismissed
    if key == "has":
        if lowered == "tags":
            return Document.tags.any()
        if lowered == "type":
            return Document.document_type.isnot(None)
        if lowered == "due":
            return Document.bill_due_date.isnot(None)
        column = Document.notes if lowered == "notes" else Document.content_text
        return func.coalesce(func.trim(column), "") != ""
    if key in ("after", "before", "date"):
        period = parse_period(value)
        if key == "after":
            return _doc_date >= period.start
        if key == "before":
            return _doc_date < period.start
        return and_(_doc_date >= period.start, _doc_date < period.end)
    cutoff = parse_relative(value).isoformat()  # newer_than / older_than
    return _doc_date >= cutoff if key == "newer_than" else _doc_date < cutoff


def _facets(db: Session, ids) -> SearchFacets:
    """Counts by type, tag and year over the full (unpaginated) result set."""
    types = (
        db.query(Document.document_type, func.count())
        .filter(Document.id.in_(ids), Document.document_type.isnot(None))
        .group_by(Document.document_type)
        .order_by(func.count().desc())
        .all()
    )
    tags = (
        db.query(Tag.name, func.count(func.distinct(document_tags.c.document_id)))
        .join(document_tags, document_tags.c.tag_id == Tag.id)
        .filter(document_tags.c.document_id.in_(ids))
        .group_by(Tag.name)
        .order_by(
            func.count(func.distinct(document_tags.c.document_id)).desc(), Tag.name
        )
        .limit(15)
        .all()
    )
    year = func.substr(_doc_date, 1, 4)
    years = (
        db.query(year, func.count())
        .filter(Document.id.in_(ids))
        .group_by(year)
        .order_by(year.desc())
        .all()
    )
    return SearchFacets(
        types=[FacetValue(value=v, count=c) for v, c in types],
        tags=[FacetValue(value=v, count=c) for v, c in tags],
        years=[FacetValue(value=v, count=c) for v, c in years],
    )


@router.get("/search", response_model=SearchPaginatedResponse)
def search_documents(
    q: str = Query(
        ...,
        min_length=1,
        description=(
            "Search query. Free text plus Gmail-style operators: title:, ocr:, "
            "tag:, type:, company:, notes:, is:, has:, after:, before:, date:, "
            "newer_than:, older_than:. Prefix with - to exclude; quote values "
            'with spaces (title:"city newsletter").'
        ),
    ),
    sort: str = Query(
        "relevance", pattern="^(relevance|newest|oldest|name)$", description="Sort"
    ),
    document_type: str | None = Query(None),
    tag: str | None = Query(
        None, description="Filter by tag name (comma-separated for multiple)"
    ),
    untagged: bool = Query(False, description="Show only documents with no tags"),
    untyped: bool = Query(
        False, description="Show only documents with no document type"
    ),
    offset: int = Query(0, ge=0),
    limit: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Full-text + operator search with ranking, highlights and facet counts."""
    parsed = parse_query(q)

    query = db.query(Document).filter(Document.deleted_at.is_(None))
    if user.role != "admin":
        query = query.filter(Document.user_id == user.id)

    ts_query = None
    if parsed.text:
        ts_query = func.websearch_to_tsquery("english", parsed.text)
        query = query.filter(Document.search_vector.op("@@")(ts_query))

    for term in parsed.terms:
        condition = _term_condition(term)
        if term.negated:
            # NOT on a NULL comparison is NULL, which would drop the row
            condition = not_(func.coalesce(condition, False))
        query = query.filter(condition)

    # Legacy query params (old links); the UI now folds these into q
    if document_type:
        query = query.filter(Document.document_type == document_type)
    if tag:
        for tag_name in [t.strip() for t in tag.split(",") if t.strip()]:
            query = query.filter(Document.tags.any(Tag.name == tag_name))
    if untagged:
        query = query.filter(~Document.tags.any())
    if untyped:
        query = query.filter(Document.document_type.is_(None))

    total = query.count()
    facets = _facets(db, query.with_entities(Document.id).scalar_subquery())

    # Highlight free-text and ocr: matches in the OCR text
    ocr_words = " ".join(
        t.value for t in parsed.terms if t.key == "ocr" and not t.negated
    )
    highlight = ts_query
    if ocr_words:
        ocr_query = func.plainto_tsquery("english", ocr_words)
        highlight = ocr_query if highlight is None else highlight.op("||")(ocr_query)
    headline = (
        func.ts_headline(
            "english",
            func.coalesce(Document.content_text, ""),
            highlight,
            "MaxWords=35, MinWords=15, StartSel=<mark>, StopSel=</mark>",
        )
        if highlight is not None
        else Document.ai_metadata["summary"].astext
    )
    rank = (
        func.ts_rank(Document.search_vector, ts_query)
        if ts_query is not None
        else literal_column("0")
    )

    if sort == "relevance" and ts_query is not None:
        order = [text("rank DESC"), _doc_date.desc()]
    elif sort == "oldest":
        order = [_doc_date.asc()]
    elif sort == "name":
        order = [
            func.lower(
                func.coalesce(Document.ai_generated_name, Document.original_name)
            )
        ]
    else:
        order = [_doc_date.desc()]

    rows = (
        query.add_columns(
            rank.label("rank"), headline.label("headline"), _doc_date.label("doc_date")
        )
        .options(selectinload(Document.tags))
        .order_by(*order, Document.id)
        .offset(offset)
        .limit(limit)
        .all()
    )

    results = []
    for doc, rank_value, headline_value, doc_date in rows:
        item = SearchResultItem.model_validate(doc)
        item.rank = float(rank_value or 0)
        item.headline = headline_value
        item.document_date = doc_date
        results.append(item)

    return SearchPaginatedResponse(
        documents=results,
        total=total,
        offset=offset,
        limit=limit,
        terms=[
            SearchTerm(
                key=t.key,
                value=t.value,
                negated=t.negated,
                start=_utf16_len(q[: t.start]),
                end=_utf16_len(q[: t.end]),
            )
            for t in parsed.terms
        ],
        errors=parsed.errors,
        facets=facets,
    )


@router.post("/upload", response_model=UploadResponse, status_code=200)
async def upload_document(
    file: UploadFile,
    db: Session = Depends(get_db),
    user: User = Depends(require_write_access),
):
    # Validate extension
    original_name = file.filename or "unknown.pdf"
    ext = Path(original_name).suffix.lower()
    if ext not in ALLOWED_UPLOAD_TYPES:
        allowed = ", ".join(sorted(ALLOWED_UPLOAD_TYPES.keys()))
        raise HTTPException(
            status_code=400, detail=f"Unsupported file type. Allowed: {allowed}"
        )

    # Validate MIME type (accept application/octet-stream as fallback for valid extensions)
    expected_mime = ALLOWED_UPLOAD_TYPES[ext]
    if file.content_type not in (expected_mime, "application/octet-stream"):
        raise HTTPException(status_code=400, detail=f"Invalid MIME type for {ext} file")

    # Read file content and check size
    content = await file.read()
    max_bytes = settings.MAX_FILE_SIZE_MB * 1024 * 1024
    if len(content) > max_bytes:
        raise HTTPException(
            status_code=413,
            detail=f"File too large. Maximum size is {settings.MAX_FILE_SIZE_MB} MB",
        )

    # Build storage path: {UPLOAD_DIR}/YYYY/MM/DD/{uuid4}{ext}
    now = datetime.now(timezone.utc)
    file_uuid = uuid.uuid4()
    generated_filename = f"{file_uuid}{ext}"
    relative_dir = Path(now.strftime("%Y/%m/%d"))
    relative_path = relative_dir / generated_filename

    abs_dir = Path(settings.UPLOAD_DIR) / relative_dir
    abs_dir.mkdir(parents=True, exist_ok=True)

    abs_path = Path(settings.UPLOAD_DIR) / relative_path

    # Write file to disk
    abs_path.write_bytes(content)
    logger.info(
        "Stored file %s (%d bytes) at %s", original_name, len(content), abs_path
    )

    # Create Document record
    doc = Document(
        filename=generated_filename,
        original_name=original_name,
        file_path=str(relative_path),
        mime_type=expected_mime,
        file_size=len(content),
        upload_date=now,
        user_id=user.id,
    )
    db.add(doc)
    db.commit()
    db.refresh(doc)

    update_search_vector(db, doc.id)

    # Create OCR processing job and dispatch to Celery
    job = ProcessingJob(document_id=doc.id, job_type=JobType.ocr)
    db.add(job)
    db.commit()
    db.refresh(job)

    from app.tasks.ocr import process_ocr

    task = process_ocr.delay(str(job.id), str(doc.id))
    job.celery_task_id = task.id
    db.commit()

    from app.core.events import publish_event

    publish_event(
        "document.updated",
        {
            "document_id": str(doc.id),
            "user_id": str(user.id),
            "changes": ["created"],
        },
    )

    logger.info(
        "Dispatched OCR job %s (celery task %s) for document %s",
        job.id,
        task.id,
        doc.id,
    )

    return UploadResponse(
        id=doc.id,
        filename=doc.filename,
        original_name=doc.original_name,
        file_size=doc.file_size,
        upload_date=doc.upload_date,
        job_id=job.id,
        message="Document uploaded successfully",
    )


@router.get("", response_model=PaginatedResponse)
def list_documents(
    document_type: str | None = Query(None, description="Filter by document type"),
    tag: str | None = Query(
        None, description="Filter by tag name (comma-separated for multiple)"
    ),
    untagged: bool = Query(False, description="Show only documents with no tags"),
    untyped: bool = Query(
        False, description="Show only documents with no document type"
    ),
    date_from: datetime | None = Query(
        None, description="Filter from date (inclusive)"
    ),
    date_to: datetime | None = Query(None, description="Filter to date (inclusive)"),
    sort_by: str = Query(
        "upload_date", description="Sort field: upload_date, name, size, type"
    ),
    order: str = Query("desc", description="Sort order: asc or desc"),
    offset: int = Query(0, ge=0),
    limit: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """List documents with filtering, sorting, and pagination."""
    query = db.query(Document).filter(Document.deleted_at.is_(None))

    if user.role != "admin":
        query = query.filter(Document.user_id == user.id)

    if document_type:
        query = query.filter(Document.document_type == document_type)
    if tag:
        tag_names = [t.strip() for t in tag.split(",") if t.strip()]
        for tag_name in tag_names:
            query = query.filter(Document.tags.any(Tag.name == tag_name))
    if untagged:
        query = query.filter(~Document.tags.any())
    if untyped:
        query = query.filter(Document.document_type.is_(None))
    if date_from:
        query = query.filter(Document.upload_date >= date_from)
    if date_to:
        query = query.filter(Document.upload_date <= date_to)

    # Sorting
    sort_columns = {
        "upload_date": Document.upload_date,
        "name": Document.original_name,
        "size": Document.file_size,
        "type": Document.document_type,
    }
    sort_col = sort_columns.get(sort_by, Document.upload_date)
    query = query.order_by(sort_col.asc() if order == "asc" else sort_col.desc())

    total = query.count()
    docs = query.options(selectinload(Document.tags)).offset(offset).limit(limit).all()

    return PaginatedResponse(documents=docs, total=total, offset=offset, limit=limit)


# --- Bulk Operations ---
# NOTE: These must be defined BEFORE /{document_id} to avoid path conflicts


@router.post("/bulk/tag", status_code=200)
def bulk_tag_documents(
    req: BulkTagRequest,
    db: Session = Depends(get_db),
    user: User = Depends(require_write_access),
):
    """Add or remove tags on multiple documents."""
    query = (
        db.query(Document)
        .options(selectinload(Document.tags))
        .filter(Document.id.in_(req.document_ids), Document.deleted_at.is_(None))
    )
    if user.role != "admin":
        query = query.filter(Document.user_id == user.id)
    docs = query.all()

    # Resolve/create tags to add
    tags_to_add = []
    for tag_name in req.add_tags:
        tag = db.query(Tag).filter(Tag.name == tag_name, Tag.user_id == user.id).first()
        if not tag:
            tag = Tag(name=tag_name, color="#6B7280", user_id=user.id)
            db.add(tag)
            db.flush()
        tags_to_add.append(tag)

    for doc in docs:
        for tag in tags_to_add:
            if tag not in doc.tags:
                doc.tags.append(tag)
        for tag_name in req.remove_tags:
            doc.tags = [t for t in doc.tags if t.name != tag_name]

    db.commit()
    return {"detail": f"Updated tags on {len(docs)} documents"}


@router.post("/bulk/delete", status_code=200)
def bulk_delete_documents(
    req: BulkDeleteRequest,
    db: Session = Depends(get_db),
    user: User = Depends(require_write_access),
):
    """Soft-delete multiple documents."""
    now = datetime.now(timezone.utc)
    query = db.query(Document).filter(
        Document.id.in_(req.document_ids), Document.deleted_at.is_(None)
    )
    if user.role != "admin":
        query = query.filter(Document.user_id == user.id)
    count = query.update({Document.deleted_at: now}, synchronize_session="fetch")
    db.commit()
    return {"detail": f"Deleted {count} documents"}


@router.post("/bulk/reprocess", status_code=200)
def bulk_reprocess_documents(
    req: BulkReprocessRequest,
    db: Session = Depends(get_db),
    user: User = Depends(require_write_access),
):
    """Create OCR jobs for multiple documents."""
    query = db.query(Document).filter(
        Document.id.in_(req.document_ids), Document.deleted_at.is_(None)
    )
    if user.role != "admin":
        query = query.filter(Document.user_id == user.id)
    docs = query.all()

    jobs = []
    for doc in docs:
        abs_path = Path(settings.UPLOAD_DIR) / doc.file_path
        if not abs_path.exists():
            continue

        ocr_job = ProcessingJob(document_id=doc.id, job_type=JobType.ocr)
        db.add(ocr_job)
        db.flush()

        from app.tasks.ocr import process_ocr

        task = process_ocr.delay(str(ocr_job.id), str(doc.id))
        ocr_job.celery_task_id = task.id
        jobs.append({"job_id": str(ocr_job.id), "document_id": str(doc.id)})

    db.commit()
    return {"detail": f"Started reprocessing {len(jobs)} documents", "jobs": jobs}


@router.get("/export/csv")
def export_documents_csv(
    document_type: str | None = Query(None),
    tag: str | None = Query(None),
    untagged: bool = Query(False),
    untyped: bool = Query(False),
    date_from: datetime | None = Query(None),
    date_to: datetime | None = Query(None),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Export document metadata as CSV."""
    query = db.query(Document).filter(Document.deleted_at.is_(None))

    if user.role != "admin":
        query = query.filter(Document.user_id == user.id)

    if document_type:
        query = query.filter(Document.document_type == document_type)
    if tag:
        tag_names = [t.strip() for t in tag.split(",") if t.strip()]
        for tag_name in tag_names:
            query = query.filter(Document.tags.any(Tag.name == tag_name))
    if untagged:
        query = query.filter(~Document.tags.any())
    if untyped:
        query = query.filter(Document.document_type.is_(None))
    if date_from:
        query = query.filter(Document.upload_date >= date_from)
    if date_to:
        query = query.filter(Document.upload_date <= date_to)

    docs = (
        query.options(selectinload(Document.tags))
        .order_by(Document.upload_date.desc())
        .all()
    )

    def generate():
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(
            [
                "id",
                "original_name",
                "ai_generated_name",
                "document_type",
                "file_size",
                "upload_date",
                "processed_date",
                "tags",
            ]
        )
        yield output.getvalue()
        output.seek(0)
        output.truncate(0)

        for doc in docs:
            writer.writerow(
                [
                    str(doc.id),
                    doc.original_name,
                    doc.ai_generated_name or "",
                    doc.document_type or "",
                    doc.file_size,
                    doc.upload_date.isoformat() if doc.upload_date else "",
                    doc.processed_date.isoformat() if doc.processed_date else "",
                    "; ".join(t.name for t in doc.tags),
                ]
            )
            yield output.getvalue()
            output.seek(0)
            output.truncate(0)

    return StreamingResponse(
        generate(),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=documents.csv"},
    )


@router.get("/{document_id}", response_model=DocumentDetail)
def get_document(
    document_id: UUID,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Get a single document with full metadata and tags."""
    query = (
        db.query(Document)
        .options(selectinload(Document.tags))
        .filter(Document.id == document_id, Document.deleted_at.is_(None))
    )
    if user.role != "admin":
        query = query.filter(Document.user_id == user.id)
    doc = query.first()
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")
    return doc


@router.put("/{document_id}", response_model=DocumentDetail)
def update_document(
    document_id: UUID,
    update: DocumentUpdateRequest,
    db: Session = Depends(get_db),
    user: User = Depends(require_write_access),
):
    """Update document name, tags, and/or AI-generated fields."""
    doc = _get_document_or_404(db, document_id, user)

    search_dirty = False
    if update.original_name is not None:
        doc.original_name = update.original_name
        search_dirty = True

    if update.ai_generated_name is not None:
        doc.ai_generated_name = update.ai_generated_name
        search_dirty = True

    if update.document_type is not None:
        old_type = doc.document_type
        doc.document_type = update.document_type

        # Bill tracking side effects
        if update.document_type in ("bill", "invoice"):
            if doc.bill_status not in ("paid", "dismissed"):
                doc.bill_status = "unpaid"
            # Parse due_date from ai_metadata (use updated or existing)
            meta = (
                update.ai_metadata
                if update.ai_metadata is not None
                else (doc.ai_metadata or {})
            )
            raw_due = meta.get("due_date")
            if raw_due:
                try:
                    doc.bill_due_date = date.fromisoformat(raw_due)
                except (ValueError, TypeError):
                    pass
        elif old_type in ("bill", "invoice") and update.document_type not in (
            "bill",
            "invoice",
        ):
            # Changed away from bill — clear bill fields
            doc.bill_status = None
            doc.bill_due_date = None
            doc.bill_paid_at = None

    if update.ai_metadata is not None:
        doc.ai_metadata = update.ai_metadata
        search_dirty = True

    if update.notes is not None:
        doc.notes = update.notes if update.notes.strip() else None
        search_dirty = True

    if update.tags is not None:
        new_tags = []
        for tag_name in update.tags:
            tag = (
                db.query(Tag)
                .filter(Tag.name == tag_name, Tag.user_id == user.id)
                .first()
            )
            if not tag:
                tag = Tag(name=tag_name, color="#6B7280", user_id=user.id)
                db.add(tag)
                db.flush()
            new_tags.append(tag)
        doc.tags = new_tags

    db.commit()

    if search_dirty:
        update_search_vector(db, document_id)

    # Re-fetch with tags eagerly loaded for response
    doc = (
        db.query(Document)
        .options(selectinload(Document.tags))
        .filter(Document.id == document_id)
        .first()
    )
    return doc


@router.delete("/{document_id}", status_code=200)
def delete_document(
    document_id: UUID,
    db: Session = Depends(get_db),
    user: User = Depends(require_write_access),
):
    """Soft-delete a document."""
    doc = _get_document_or_404(db, document_id, user)
    doc.deleted_at = datetime.now(timezone.utc)
    db.commit()
    return {"detail": "Document deleted"}


@router.get("/{document_id}/download")
def download_document(
    document_id: UUID,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Download the document file."""
    doc = _get_document_or_404(db, document_id, user)
    abs_path = Path(settings.UPLOAD_DIR) / doc.file_path
    if not abs_path.exists():
        raise HTTPException(status_code=404, detail="File not found on disk")

    # Use AI name or user-edited name, slugified, with original extension
    display_name = doc.ai_generated_name or doc.original_name
    ext = Path(doc.original_name).suffix or ".pdf"
    stem = Path(display_name).stem
    slug = re.sub(r"[^\w\s-]", "", stem.lower()).strip()
    slug = re.sub(r"[\s]+", "_", slug)
    download_name = f"{slug}{ext}" if slug else doc.original_name

    return FileResponse(
        path=str(abs_path),
        filename=download_name,
        media_type=doc.mime_type,
    )


@router.post("/{document_id}/reprocess", response_model=ReprocessResponse)
def reprocess_document(
    document_id: UUID,
    ai_only: bool = Query(False),
    db: Session = Depends(get_db),
    user: User = Depends(require_write_access),
):
    """Trigger reprocessing (OCR followed by AI analysis if configured).

    With ``ai_only``, keep the existing OCR text and only rerun AI analysis.
    """
    doc = _get_document_or_404(db, document_id, user)

    abs_path = Path(settings.UPLOAD_DIR) / doc.file_path
    if not abs_path.exists():
        raise HTTPException(status_code=404, detail="File not found on disk")

    if ai_only:
        # Imported documents can have text without a processed_date
        if not doc.processed_date and not doc.content_text:
            raise HTTPException(
                status_code=400, detail="OCR hasn't finished for this document yet"
            )
        if (get_setting(db, "ai_provider") or "none").lower() == "none":
            raise HTTPException(status_code=400, detail="No AI provider is configured")

        ai_job = ProcessingJob(document_id=doc.id, job_type=JobType.ai_analysis)
        db.add(ai_job)
        db.commit()
        db.refresh(ai_job)

        from app.tasks.ai_analysis import process_ai_analysis

        task = process_ai_analysis.delay(str(ai_job.id), str(doc.id))
        ai_job.celery_task_id = task.id
        db.commit()

        logger.info("Dispatched AI-only job %s for document %s", ai_job.id, doc.id)

        return ReprocessResponse(
            jobs=[{"job_id": str(ai_job.id), "job_type": "ai_analysis"}],
            message="AI analysis started.",
        )

    # Create and dispatch OCR job (AI analysis auto-follows when OCR completes)
    ocr_job = ProcessingJob(document_id=doc.id, job_type=JobType.ocr)
    db.add(ocr_job)
    db.commit()
    db.refresh(ocr_job)

    from app.tasks.ocr import process_ocr

    task = process_ocr.delay(str(ocr_job.id), str(doc.id))
    ocr_job.celery_task_id = task.id
    db.commit()

    logger.info("Dispatched reprocess OCR job %s for document %s", ocr_job.id, doc.id)

    return ReprocessResponse(
        jobs=[{"job_id": str(ocr_job.id), "job_type": "ocr"}],
        message="Reprocessing started. OCR will run first, followed by AI analysis if configured.",
    )
