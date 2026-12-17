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
from pydantic import BaseModel, Field
from sqlalchemy import Numeric, and_, case, cast, func, literal_column, not_, or_, text
from sqlalchemy.orm import Session, selectinload

from app.core.ai_search import (
    ask_archive,
    is_ai_chat_configured,
    translate_natural_query,
)
from app.core.auth import get_current_user, require_write_access
from app.core.config import settings
from app.core.embeddings import (
    embed_texts,
    find_related_documents,
    has_embedded_chunks,
    reciprocal_rank_fusion,
    resolve_embedding_config,
    semantic_search_chunks,
)
from app.core.pdf_pages import PageEditError, delete_pdf_pages, extract_pdf_text
from app.core.search import (
    has_pg_extension,
    update_search_vector,
    update_search_vectors,
)
from app.core.search_query import (
    Term,
    normalize_type,
    parse_amount,
    parse_period,
    parse_query,
    parse_relative,
    split_term_values,
)
from app.core.settings_service import get_setting
from app.db.deps import get_db
from app.models.document import Document
from app.models.processing_job import JobStatus, JobType, ProcessingJob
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
    title_headline: str | None = None
    matched_in: list[str] = []
    company: str | None = None
    amount: str | None = None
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
    companies: list[FacetValue] = []


class SearchPaginatedResponse(BaseModel):
    documents: list[SearchResultItem]
    total: int
    offset: int
    limit: int
    terms: list[SearchTerm] = []
    errors: list[str] = []
    facets: SearchFacets | None = None
    fuzzy_fallback: bool = False
    did_you_mean: str | None = None
    search_mode: str = "keyword"
    semantic_available: bool = False
    ai_available: bool = False


class SearchSuggestionsResponse(BaseModel):
    companies: list[str]
    tags: list[str]
    ai_available: bool
    semantic_available: bool


class TranslateQueryRequest(BaseModel):
    text: str


class TranslateQueryResponse(BaseModel):
    query: str
    explanation: str


class AskArchiveRequest(BaseModel):
    question: str
    filter_q: str | None = None


class ArchiveCitation(BaseModel):
    index: int
    document_id: UUID
    title: str
    document_date: str | None = None
    company: str | None = None
    page_number: int | None = None
    excerpt: str


class AskArchiveResponse(BaseModel):
    answer: str
    citations: list[ArchiveCitation]


class RelatedDocumentItem(BaseModel):
    id: UUID
    original_name: str
    ai_generated_name: str | None
    document_type: str | None
    document_date: str | None = None
    company: str | None = None
    score: float
    reason: str
    tags: list[TagResponse] = []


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


class DeletePagesRequest(BaseModel):
    pages: list[int] = Field(min_length=1, max_length=2000)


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
_upload_date_str = func.to_char(Document.upload_date, "YYYY-MM-DD")

# Parsed numeric amount from ai_metadata->>'amount' (e.g. "$1,234.50" -> 1234.50)
_clean_amount = func.regexp_replace(
    func.coalesce(Document.ai_metadata["amount"].astext, ""),
    r"[^0-9.-]",
    "",
    "g",
)
_doc_amount = case(
    (_clean_amount.op("~")(r"^-?\d+(\.\d+)?$"), cast(_clean_amount, Numeric)),
    else_=None,
)


def _utf16_len(value: str) -> int:
    """Length in UTF-16 code units — the offsets JavaScript string slicing uses."""
    return len(value.encode("utf-16-le")) // 2


def _like(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _ilike(column, value: str):
    return func.coalesce(column, "").ilike(_like(value), escape="\\")


def _single_term_condition(key: str, value: str):
    lowered = value.lower()
    if key == "title":
        return or_(
            _ilike(Document.original_name, value),
            _ilike(Document.ai_generated_name, value),
        )
    if key == "filename":
        return _ilike(Document.original_name, value)
    if key == "ocr":
        return _ilike(Document.content_text, value)
    if key == "tag":
        return Document.tags.any(func.lower(Tag.name) == lowered)
    if key == "type":
        return Document.document_type == normalize_type(value)
    if key == "company":
        return _ilike(Document.ai_metadata["company"].astext, value)
    if key == "account":
        return _ilike(Document.ai_metadata["account_number"].astext, value)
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
        if lowered == "amount":
            return (
                func.coalesce(func.trim(Document.ai_metadata["amount"].astext), "")
                != ""
            )
        if lowered == "account":
            return (
                func.coalesce(
                    func.trim(Document.ai_metadata["account_number"].astext), ""
                )
                != ""
            )
        column = Document.notes if lowered == "notes" else Document.content_text
        return func.coalesce(func.trim(column), "") != ""
    if key == "amount":
        bounds = parse_amount(value)
        clauses = [_doc_amount.isnot(None)]
        if bounds.min_val is not None:
            clauses.append(
                _doc_amount >= bounds.min_val
                if bounds.min_inclusive
                else _doc_amount > bounds.min_val
            )
        if bounds.max_val is not None:
            clauses.append(
                _doc_amount <= bounds.max_val
                if bounds.max_inclusive
                else _doc_amount < bounds.max_val
            )
        return and_(*clauses)
    if key in ("after", "before", "date"):
        period = parse_period(value)
        if key == "after":
            return _doc_date >= period.start
        if key == "before":
            return _doc_date < period.start
        return and_(_doc_date >= period.start, _doc_date < period.end)
    if key in ("uploaded", "uploaded_after", "uploaded_before"):
        period = parse_period(value)
        if key == "uploaded_after":
            return _upload_date_str >= period.start
        if key == "uploaded_before":
            return _upload_date_str < period.start
        return and_(_upload_date_str >= period.start, _upload_date_str < period.end)
    if key in ("due", "due_before", "due_after"):
        period = parse_period(value)
        if period:
            if key == "due_after":
                return Document.bill_due_date >= period.start_date
            if key == "due_before":
                return Document.bill_due_date < period.start_date
            return and_(
                Document.bill_due_date >= period.start_date,
                Document.bill_due_date < period.end_date,
            )
        rel_date = parse_relative(value, future=True)
        if key == "due_before":
            return and_(
                Document.bill_due_date.isnot(None),
                Document.bill_due_date <= rel_date,
            )
        if key == "due_after":
            return Document.bill_due_date >= rel_date
        return Document.bill_due_date == rel_date
    cutoff = parse_relative(value).isoformat()  # newer_than / older_than
    return _doc_date >= cutoff if key == "newer_than" else _doc_date < cutoff


def _term_condition(term: Term):
    values = split_term_values(term)
    if len(values) == 1:
        return _single_term_condition(term.key, values[0])
    return or_(*[_single_term_condition(term.key, v) for v in values])


def _build_tsquery(raw_text: str):
    """Build a Postgres tsquery combining websearch syntax with prefix matching."""
    base = func.websearch_to_tsquery("english", raw_text)
    # Only add prefix matching for simple bare-word queries (no quotes, OR, or -exclude)
    if (
        '"' not in raw_text
        and "-" not in raw_text
        and not re.search(r"\bOR\b", raw_text)
    ):
        tokens = re.findall(r"[A-Za-z0-9]+", raw_text)
        if tokens and len(tokens[-1]) >= 2:
            prefix_expr = " & ".join(
                [*tokens[:-1], f"{tokens[-1]}:*"]
                if len(tokens) > 1
                else [f"{tokens[0]}:*"]
            )
            return base.op("||")(func.to_tsquery("english", prefix_expr))
    return base


def _extract_highlight_terms(parsed) -> list[str]:
    """Words to highlight in titles/notes/matched-field badges."""
    words: list[str] = []
    if parsed.text:
        for tok in re.findall(r'-?"[^"]*"|\S+', parsed.text):
            if tok.startswith("-") or tok == "OR":
                continue
            cleaned = tok.strip('"').strip()
            if len(cleaned) >= 2:
                words.append(cleaned)
    for t in parsed.terms:
        if not t.negated and t.key in ("title", "ocr", "notes", "company", "account"):
            for v in split_term_values(t):
                if len(v) >= 2:
                    words.append(v)
    # Deduplicate preserving order
    seen: set[str] = set()
    unique: list[str] = []
    for w in words:
        lw = w.lower()
        if lw not in seen:
            seen.add(lw)
            unique.append(w)
    return unique


def _highlight_plain(value: str | None, words: list[str]) -> tuple[str | None, bool]:
    """Wrap case-insensitive matches in <mark>...</mark>. Returns (highlighted, matched)."""
    if not value or not words:
        return None, False
    pattern = re.compile(
        "|".join(re.escape(w) for w in sorted(words, key=len, reverse=True)),
        re.IGNORECASE,
    )
    if not pattern.search(value):
        return None, False
    return pattern.sub(lambda m: f"<mark>{m.group(0)}</mark>", value), True


def _detect_matched_fields(
    doc: Document,
    words: list[str],
    parsed,
    content_has_mark: bool,
) -> list[str]:
    """Identify which document fields matched the search query."""
    matched: list[str] = []
    meta = doc.ai_metadata or {}
    title = f"{doc.ai_generated_name or ''} {doc.original_name or ''}".lower()
    company = (meta.get("company") or "").lower()
    notes = (doc.notes or "").lower()
    tags_joined = " ".join(t.name.lower() for t in (doc.tags or []))
    account = (meta.get("account_number") or "").lower()

    lower_words = [w.lower() for w in words if len(w) >= 2]
    if any(w in title for w in lower_words) or any(
        t.key in ("title", "filename") and not t.negated for t in parsed.terms
    ):
        matched.append("title")
    if (company and any(w in company for w in lower_words)) or any(
        t.key == "company" and not t.negated for t in parsed.terms
    ):
        matched.append("company")
    if (tags_joined and any(w in tags_joined for w in lower_words)) or any(
        t.key == "tag" and not t.negated for t in parsed.terms
    ):
        matched.append("tags")
    if (notes and any(w in notes for w in lower_words)) or any(
        t.key == "notes" and not t.negated for t in parsed.terms
    ):
        matched.append("notes")
    if account and (
        any(w in account for w in lower_words)
        or any(t.key == "account" and not t.negated for t in parsed.terms)
    ):
        matched.append("account")
    if content_has_mark or any(t.key == "ocr" and not t.negated for t in parsed.terms):
        matched.append("content")
    return matched


def _find_did_you_mean(db: Session, user: User, raw_text: str) -> str | None:
    """Suggest a spelling correction from the user's corpus via pg_trgm similarity."""
    tokens = [t for t in re.findall(r"[A-Za-z0-9]{3,}", raw_text) if t.upper() != "OR"]
    if not tokens:
        return None

    user_filter = "" if user.role == "admin" else "AND d.user_id = :user_id"
    params: dict = {}
    if user.role != "admin":
        params["user_id"] = str(user.id)

    # Pull distinct candidate vocabulary from titles, companies, tags and search lexemes
    changed = False
    corrected: list[str] = []
    for tok in tokens[:5]:
        low = tok.lower()
        # If the token already matches something in FTS, keep it
        exists_q = db.query(Document.id).filter(
            Document.deleted_at.is_(None),
            Document.search_vector.op("@@")(func.plainto_tsquery("english", tok)),
        )
        if user.role != "admin":
            exists_q = exists_q.filter(Document.user_id == user.id)
        if exists_q.first() is not None:
            corrected.append(tok)
            continue

        row = db.execute(
            text(f"""
                WITH vocab AS (
                    SELECT DISTINCT word FROM (
                        SELECT unnest(regexp_split_to_array(
                            coalesce(d.ai_generated_name, '') || ' ' ||
                            coalesce(d.original_name, '') || ' ' ||
                            coalesce(d.ai_metadata->>'company', ''),
                            '[^A-Za-z0-9]+'
                        )) AS word
                        FROM documents d
                        WHERE d.deleted_at IS NULL {user_filter}
                        UNION
                        SELECT t.name AS word
                        FROM tags t
                        JOIN document_tags dt ON dt.tag_id = t.id
                        JOIN documents d ON d.id = dt.document_id
                        WHERE d.deleted_at IS NULL {user_filter}
                    ) s
                    WHERE length(word) >= 3
                )
                SELECT word, similarity(lower(word), :tok) AS sim
                FROM vocab
                WHERE similarity(lower(word), :tok) >= 0.4
                ORDER BY sim DESC, length(word) ASC
                LIMIT 1
                """),
            {**params, "tok": low},
        ).first()
        if row and row[0].lower() != low:
            corrected.append(row[0].lower())
            changed = True
        else:
            corrected.append(tok)

    return " ".join(corrected) if changed else None


def _facets(db: Session, ids) -> SearchFacets:
    """Counts by type, tag, year and company over the full (unpaginated) result set."""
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
    company_col = func.trim(Document.ai_metadata["company"].astext)
    companies = (
        db.query(company_col, func.count())
        .filter(
            Document.id.in_(ids),
            company_col.isnot(None),
            company_col != "",
        )
        .group_by(company_col)
        .order_by(func.count().desc(), company_col.asc())
        .limit(12)
        .all()
    )
    return SearchFacets(
        types=[FacetValue(value=v, count=c) for v, c in types],
        tags=[FacetValue(value=v, count=c) for v, c in tags],
        years=[FacetValue(value=v, count=c) for v, c in years],
        companies=[FacetValue(value=v, count=c) for v, c in companies],
    )


def _apply_operator_filters(
    query,
    parsed,
    document_type: str | None = None,
    tag: str | None = None,
    untagged: bool = False,
    untyped: bool = False,
):
    """Apply parsed operator terms and legacy filter params to a Document query."""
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

    return query


@router.get("/search/suggestions", response_model=SearchSuggestionsResponse)
def get_search_suggestions(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Return distinct companies, tags, and AI/semantic availability for search autocomplete."""
    comp_col = func.trim(Document.ai_metadata["company"].astext)
    comp_q = db.query(comp_col, func.count()).filter(
        Document.deleted_at.is_(None),
        comp_col.isnot(None),
        comp_col != "",
    )
    if user.role != "admin":
        comp_q = comp_q.filter(Document.user_id == user.id)
    companies = [
        row[0]
        for row in comp_q.group_by(comp_col)
        .order_by(func.count().desc(), comp_col.asc())
        .limit(100)
        .all()
    ]

    tag_q = db.query(Tag.name)
    if user.role != "admin":
        tag_q = tag_q.filter(Tag.user_id == user.id)
    tags = sorted({row[0] for row in tag_q.all()}, key=str.lower)

    embed_provider, embed_model, _ = resolve_embedding_config(db=db)
    semantic_available = embed_provider != "none" and has_embedded_chunks(
        db, model=embed_model
    )

    return SearchSuggestionsResponse(
        companies=companies,
        tags=tags,
        ai_available=is_ai_chat_configured(db=db),
        semantic_available=semantic_available,
    )


@router.post("/search/translate", response_model=TranslateQueryResponse)
def translate_search_query(
    req: TranslateQueryRequest,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Translate a natural-language search description into DocManFu query operators."""
    if not req.text.strip():
        raise HTTPException(status_code=400, detail="Text is required")
    if not is_ai_chat_configured(db=db):
        raise HTTPException(
            status_code=400,
            detail="AI provider is not configured. Configure an AI provider in Admin Settings.",
        )
    try:
        result = translate_natural_query(db, user, req.text)
        return TranslateQueryResponse(**result)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        logger.warning("Natural language query translation failed: %s", exc)
        raise HTTPException(
            status_code=502, detail=f"AI query translation failed: {exc}"
        )


@router.post("/search/ask", response_model=AskArchiveResponse)
def ask_archive_endpoint(
    req: AskArchiveRequest,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Answer a question from the user's document archive with cited excerpts."""
    if not req.question.strip():
        raise HTTPException(status_code=400, detail="Question is required")
    if not is_ai_chat_configured(db=db):
        raise HTTPException(
            status_code=400,
            detail="AI provider is not configured. Configure an AI provider in Admin Settings.",
        )

    allowed_ids: list[UUID] | None = None
    if req.filter_q and req.filter_q.strip():
        parsed = parse_query(req.filter_q)
        base_q = db.query(Document.id).filter(Document.deleted_at.is_(None))
        if user.role != "admin":
            base_q = base_q.filter(Document.user_id == user.id)
        base_q = _apply_operator_filters(base_q, parsed)
        allowed_ids = [r[0] for r in base_q.all()]

    try:
        result = ask_archive(db, user, req.question, allowed_doc_ids=allowed_ids)
        return AskArchiveResponse(
            answer=result["answer"],
            citations=[ArchiveCitation(**c) for c in result["citations"]],
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        logger.warning("Archive Q&A failed: %s", exc)
        raise HTTPException(status_code=502, detail=f"AI answer failed: {exc}")


@router.get("/search", response_model=SearchPaginatedResponse)
def search_documents(
    q: str = Query(
        ...,
        min_length=1,
        description=(
            "Search query. Free text plus Gmail-style operators: title:, ocr:, "
            "tag:, type:, company:, notes:, amount:, account:, filename:, is:, "
            "has:, after:, before:, date:, newer_than:, older_than:, due_before:, "
            "due_after:, uploaded_after:, uploaded_before:. Prefix with - to exclude; "
            "quote values with spaces; comma-separate for OR (type:bill,invoice)."
        ),
    ),
    sort: str = Query(
        "relevance", pattern="^(relevance|newest|oldest|name)$", description="Sort"
    ),
    mode: str = Query(
        "hybrid",
        pattern="^(hybrid|keyword|semantic)$",
        description="Search mode: hybrid (FTS + semantic RRF), keyword, or semantic",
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
    """Weighted FTS + pg_trgm fuzzy + optional pgvector hybrid RRF + operator search."""
    parsed = parse_query(q)

    base_query = db.query(Document).filter(Document.deleted_at.is_(None))
    if user.role != "admin":
        base_query = base_query.filter(Document.user_id == user.id)
    base_query = _apply_operator_filters(
        base_query,
        parsed,
        document_type=document_type,
        tag=tag,
        untagged=untagged,
        untyped=untyped,
    )

    embed_provider, embed_model, embed_cfg = resolve_embedding_config(db=db)
    semantic_available = embed_provider != "none" and has_embedded_chunks(
        db, model=embed_model
    )
    ai_available = is_ai_chat_configured(db=db)

    ts_query = _build_tsquery(parsed.text) if parsed.text else None
    highlight_words = _extract_highlight_terms(parsed)

    # Highlight free-text and ocr: matches in the OCR text
    ocr_words = " ".join(
        " ".join(split_term_values(t))
        for t in parsed.terms
        if t.key == "ocr" and not t.negated
    )
    highlight = ts_query
    if ocr_words:
        ocr_query = func.plainto_tsquery("english", ocr_words)
        highlight = ocr_query if highlight is None else highlight.op("||")(ocr_query)

    def _build_headline_expr():
        if highlight is None:
            return Document.ai_metadata["summary"].astext
        return func.ts_headline(
            "english",
            func.coalesce(Document.content_text, ""),
            highlight,
            "MaxFragments=2, FragmentDelimiter= … , MaxWords=25, MinWords=10, StartSel=<mark>, StopSel=</mark>",
        )

    def _format_item(
        doc: Document,
        rank_value: float,
        headline_value: str | None,
        doc_date: str | None,
        semantic_excerpt: str | None = None,
    ) -> SearchResultItem:
        meta = doc.ai_metadata or {}
        display_title = doc.ai_generated_name or doc.original_name
        title_hl, _ = _highlight_plain(display_title, highlight_words)
        content_has_mark = bool(headline_value and "<mark>" in headline_value)

        # Smart multi-field snippet fallback when content_text didn't contain a highlighted match
        final_headline = headline_value
        if highlight is not None and not content_has_mark:
            notes_hl, notes_matched = _highlight_plain(doc.notes, highlight_words)
            summary_hl, summary_matched = _highlight_plain(
                meta.get("summary"), highlight_words
            )
            if notes_matched and notes_hl:
                final_headline = f"Notes: {notes_hl[:260]}"
            elif summary_matched and summary_hl:
                final_headline = summary_hl
            elif semantic_excerpt:
                final_headline = semantic_excerpt[:260]
            elif meta.get("summary"):
                final_headline = meta.get("summary")
        elif highlight is None and not final_headline:
            notes_hl, notes_matched = _highlight_plain(doc.notes, highlight_words)
            if notes_matched and notes_hl:
                final_headline = f"Notes: {notes_hl[:260]}"

        item = SearchResultItem.model_validate(doc)
        item.rank = float(rank_value or 0)
        item.headline = final_headline
        item.title_headline = title_hl
        item.matched_in = _detect_matched_fields(
            doc, highlight_words, parsed, content_has_mark
        )
        item.company = meta.get("company")
        item.amount = meta.get("amount")
        item.document_date = doc_date
        return item

    # --- Semantic / Hybrid RRF path when free text + embeddings are available ---
    search_mode_used = "keyword"
    fuzzy_fallback = False
    did_you_mean: str | None = None

    if parsed.text and semantic_available and mode in ("hybrid", "semantic"):
        try:
            q_vecs, used_model = embed_texts([parsed.text], config=embed_cfg)
            if q_vecs:
                allowed_ids = [
                    r[0] for r in base_query.with_entities(Document.id).all()
                ]
                sem_chunks = semantic_search_chunks(
                    db,
                    query_vector=q_vecs[0],
                    model=used_model,
                    allowed_doc_ids=allowed_ids,
                    user=user,
                    limit=100,
                    min_similarity=0.28,
                )
                sem_best: dict[UUID, dict] = {}
                sem_ids: list[UUID] = []
                for chunk in sem_chunks:
                    cid = chunk["document_id"]
                    if cid not in sem_best:
                        sem_best[cid] = chunk
                        sem_ids.append(cid)

                if mode == "semantic":
                    search_mode_used = "semantic"
                    ordered_pairs = [
                        (cid, sem_best[cid]["similarity"]) for cid in sem_ids
                    ]
                else:
                    # Hybrid RRF combining weighted FTS + vector cosine ranks
                    fts_rows = (
                        base_query.filter(Document.search_vector.op("@@")(ts_query))
                        .with_entities(
                            Document.id,
                            func.ts_rank_cd(Document.search_vector, ts_query, 32).label(
                                "rk"
                            ),
                        )
                        .order_by(text("rk DESC"))
                        .limit(200)
                        .all()
                    )
                    fts_ids = [r[0] for r in fts_rows]
                    if sem_ids or fts_ids:
                        search_mode_used = "hybrid" if sem_ids else "keyword"
                        ordered_pairs = reciprocal_rank_fusion(
                            [(fts_ids, 1.0), (sem_ids, 0.9)], k=60
                        )
                    else:
                        ordered_pairs = []

                if ordered_pairs:
                    all_ids = [uid for uid, _ in ordered_pairs]
                    score_map = dict(ordered_pairs)
                    total = len(all_ids)
                    facets = _facets(db, all_ids)
                    headline_expr = _build_headline_expr()

                    # Fetch matched documents for sorting/pagination
                    matched_q = (
                        db.query(Document)
                        .filter(Document.id.in_(all_ids))
                        .add_columns(
                            headline_expr.label("headline"),
                            _doc_date.label("doc_date"),
                        )
                        .options(selectinload(Document.tags))
                    )
                    if sort == "newest":
                        rows = (
                            matched_q.order_by(_doc_date.desc(), Document.id)
                            .offset(offset)
                            .limit(limit)
                            .all()
                        )
                        results = [
                            _format_item(
                                d,
                                score_map.get(d.id, 0.0),
                                hl,
                                dd,
                                sem_best.get(d.id, {}).get("content"),
                            )
                            for d, hl, dd in rows
                        ]
                    elif sort == "oldest":
                        rows = (
                            matched_q.order_by(_doc_date.asc(), Document.id)
                            .offset(offset)
                            .limit(limit)
                            .all()
                        )
                        results = [
                            _format_item(
                                d,
                                score_map.get(d.id, 0.0),
                                hl,
                                dd,
                                sem_best.get(d.id, {}).get("content"),
                            )
                            for d, hl, dd in rows
                        ]
                    elif sort == "name":
                        rows = (
                            matched_q.order_by(
                                func.lower(
                                    func.coalesce(
                                        Document.ai_generated_name,
                                        Document.original_name,
                                    )
                                ),
                                Document.id,
                            )
                            .offset(offset)
                            .limit(limit)
                            .all()
                        )
                        results = [
                            _format_item(
                                d,
                                score_map.get(d.id, 0.0),
                                hl,
                                dd,
                                sem_best.get(d.id, {}).get("content"),
                            )
                            for d, hl, dd in rows
                        ]
                    else:
                        page_ids = all_ids[offset : offset + limit]
                        rows = (
                            db.query(Document)
                            .filter(Document.id.in_(page_ids))
                            .add_columns(
                                headline_expr.label("headline"),
                                _doc_date.label("doc_date"),
                            )
                            .options(selectinload(Document.tags))
                            .all()
                        )
                        row_map = {d.id: (d, hl, dd) for d, hl, dd in rows}
                        results = [
                            _format_item(
                                row_map[uid][0],
                                score_map.get(uid, 0.0),
                                row_map[uid][1],
                                row_map[uid][2],
                                sem_best.get(uid, {}).get("content"),
                            )
                            for uid in page_ids
                            if uid in row_map
                        ]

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
                        fuzzy_fallback=False,
                        did_you_mean=None,
                        search_mode=search_mode_used,
                        semantic_available=semantic_available,
                        ai_available=ai_available,
                    )
        except Exception as exc:
            logger.warning(
                "Semantic/hybrid search failed, falling back to FTS: %s", exc
            )

    # --- Standard Weighted FTS path ---
    query = base_query
    if ts_query is not None:
        query = query.filter(Document.search_vector.op("@@")(ts_query))

    total = query.count()
    rank = (
        func.ts_rank_cd(Document.search_vector, ts_query, 32)
        if ts_query is not None
        else literal_column("0")
    )

    # --- pg_trgm Fuzzy / Typo / OCR-error fallback when FTS finds 0 hits ---
    if total == 0 and parsed.text and has_pg_extension(db, "pg_trgm"):
        clean_words = [
            w for w in re.findall(r"[A-Za-z0-9]{3,}", parsed.text) if w.upper() != "OR"
        ]
        if clean_words:
            fuzzy_q = " ".join(clean_words)
            meta_haystack = (
                func.coalesce(Document.ai_generated_name, "")
                + " "
                + func.coalesce(Document.original_name, "")
                + " "
                + func.coalesce(Document.ai_metadata["company"].astext, "")
                + " "
                + func.coalesce(Document.notes, "")
            )
            meta_sim = func.word_similarity(fuzzy_q, meta_haystack)
            body_sim = func.word_similarity(
                fuzzy_q, func.left(func.coalesce(Document.content_text, ""), 12000)
            )
            tag_fuzzy = Document.tags.any(
                func.word_similarity(fuzzy_q, Tag.name) >= 0.45
            )

            fuzzy_query = base_query.filter(
                or_(meta_sim >= 0.35, body_sim >= 0.45, tag_fuzzy)
            )
            fuzzy_total = fuzzy_query.count()
            did_you_mean = _find_did_you_mean(db, user, parsed.text)
            if fuzzy_total > 0:
                query = fuzzy_query
                total = fuzzy_total
                rank = func.greatest(meta_sim * 1.5, body_sim)
                fuzzy_fallback = True
                search_mode_used = "fuzzy"

    facets = _facets(db, query.with_entities(Document.id).scalar_subquery())
    headline = _build_headline_expr()

    if sort == "relevance" and (ts_query is not None or fuzzy_fallback):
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

    results = [
        _format_item(doc, float(rank_value or 0), headline_value, doc_date)
        for doc, rank_value, headline_value, doc_date in rows
    ]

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
        fuzzy_fallback=fuzzy_fallback,
        did_you_mean=did_you_mean,
        search_mode=search_mode_used,
        semantic_available=semantic_available,
        ai_available=ai_available,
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

    # Resolve/create tags per document owner so admin edits don't reassign tag ownership
    tag_cache: dict[tuple[UUID | None, str], Tag] = {}
    for doc in docs:
        owner_id = doc.user_id or user.id
        for tag_name in req.add_tags:
            cache_key = (owner_id, tag_name)
            tag = tag_cache.get(cache_key)
            if tag is None:
                tag = (
                    db.query(Tag)
                    .filter(Tag.name == tag_name, Tag.user_id == owner_id)
                    .first()
                )
                if not tag:
                    tag = Tag(name=tag_name, color="#6B7280", user_id=owner_id)
                    db.add(tag)
                    db.flush()
                tag_cache[cache_key] = tag
            if tag not in doc.tags:
                doc.tags.append(tag)
        for tag_name in req.remove_tags:
            doc.tags = [t for t in doc.tags if t.name != tag_name]

    db.commit()
    update_search_vectors(db, [d.id for d in docs])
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
    q: str | None = Query(
        None, description="Optional search query to filter exported documents"
    ),
    document_type: str | None = Query(None),
    tag: str | None = Query(None),
    untagged: bool = Query(False),
    untyped: bool = Query(False),
    date_from: datetime | None = Query(None),
    date_to: datetime | None = Query(None),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Export document metadata as CSV (supports full search query syntax via q)."""
    query = db.query(Document).filter(Document.deleted_at.is_(None))

    if user.role != "admin":
        query = query.filter(Document.user_id == user.id)

    if q and q.strip():
        parsed = parse_query(q)
        if parsed.text:
            ts_query = _build_tsquery(parsed.text)
            query = query.filter(Document.search_vector.op("@@")(ts_query))
        query = _apply_operator_filters(
            query,
            parsed,
            document_type=document_type,
            tag=tag,
            untagged=untagged,
            untyped=untyped,
        )
    else:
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
                "company",
                "document_date",
                "amount",
                "account_number",
                "file_size",
                "upload_date",
                "processed_date",
                "tags",
                "notes",
            ]
        )
        yield output.getvalue()
        output.seek(0)
        output.truncate(0)

        for doc in docs:
            meta = doc.ai_metadata or {}
            writer.writerow(
                [
                    str(doc.id),
                    doc.original_name,
                    doc.ai_generated_name or "",
                    doc.document_type or "",
                    meta.get("company") or "",
                    meta.get("date")
                    or (
                        doc.upload_date.strftime("%Y-%m-%d") if doc.upload_date else ""
                    ),
                    meta.get("amount") or "",
                    meta.get("account_number") or "",
                    doc.file_size,
                    doc.upload_date.isoformat() if doc.upload_date else "",
                    doc.processed_date.isoformat() if doc.processed_date else "",
                    "; ".join(t.name for t in doc.tags),
                    doc.notes or "",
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
        tag_owner_id = doc.user_id or user.id
        new_tags = []
        for tag_name in update.tags:
            tag = (
                db.query(Tag)
                .filter(Tag.name == tag_name, Tag.user_id == tag_owner_id)
                .first()
            )
            if not tag:
                tag = Tag(name=tag_name, color="#6B7280", user_id=tag_owner_id)
                db.add(tag)
                db.flush()
            new_tags.append(tag)
        doc.tags = new_tags
        search_dirty = True

    db.commit()

    if search_dirty:
        update_search_vector(db, document_id)
        from app.tasks.embeddings import dispatch_embeddings_if_configured

        dispatch_embeddings_if_configured(str(document_id))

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


@router.get("/{document_id}/related", response_model=list[RelatedDocumentItem])
def get_related_documents(
    document_id: UUID,
    limit: int = Query(5, ge=1, le=20),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Return documents related to this one (via embeddings or company/tags/FTS)."""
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

    related = find_related_documents(db, doc, user, limit=limit)
    items: list[RelatedDocumentItem] = []
    for entry in related:
        d = entry["document"]
        meta = d.ai_metadata or {}
        doc_date = meta.get("date") or (
            d.upload_date.strftime("%Y-%m-%d") if d.upload_date else None
        )
        items.append(
            RelatedDocumentItem(
                id=d.id,
                original_name=d.original_name,
                ai_generated_name=d.ai_generated_name,
                document_type=d.document_type,
                document_date=doc_date,
                company=meta.get("company"),
                score=entry["score"],
                reason=entry["reason"],
                tags=[TagResponse.model_validate(t) for t in d.tags],
            )
        )
    return items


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


@router.post("/{document_id}/pages/delete", response_model=DocumentDetail)
def delete_document_pages(
    document_id: UUID,
    body: DeletePagesRequest,
    db: Session = Depends(get_db),
    user: User = Depends(require_write_access),
):
    """Permanently remove pages (1-based numbers) from a PDF document.

    The file is rewritten in place and no copy of the removed pages is kept.
    Stored text, file size, the search index and embeddings are refreshed from
    the new file. AI analysis is not rerun, so user-edited names stay as they are.
    """
    doc = _get_document_or_404(db, document_id, user)
    if doc.mime_type != "application/pdf":
        raise HTTPException(status_code=400, detail="Only PDF documents have pages")

    abs_path = Path(settings.UPLOAD_DIR) / doc.file_path
    if not abs_path.exists():
        raise HTTPException(status_code=404, detail="File not found on disk")

    busy = (
        db.query(ProcessingJob.id)
        .filter(
            ProcessingJob.document_id == doc.id,
            ProcessingJob.status.in_([JobStatus.pending, JobStatus.processing]),
        )
        .first()
    )
    if busy:
        raise HTTPException(
            status_code=409,
            detail="This document is still being processed. Try again when it finishes.",
        )

    try:
        delete_pdf_pages(abs_path, body.pages)
    except PageEditError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if doc.content_text is not None:
        doc.content_text = extract_pdf_text(abs_path)
    doc.file_size = abs_path.stat().st_size
    db.commit()

    update_search_vector(db, document_id)
    from app.tasks.embeddings import dispatch_embeddings_if_configured

    dispatch_embeddings_if_configured(str(document_id))

    logger.info(
        "Removed %d page(s) from document %s", len(set(body.pages)), document_id
    )
    return (
        db.query(Document)
        .options(selectinload(Document.tags))
        .filter(Document.id == document_id)
        .first()
    )
