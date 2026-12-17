"""Document chunking, vector embeddings, hybrid RRF search, and related documents."""

import logging
import math
import re
from uuid import UUID

from sqlalchemy import func, text
from sqlalchemy.orm import Session, selectinload

from app.core.ai_provider import _load_ai_config
from app.core.search import has_pg_extension
from app.models.document import Document
from app.models.document_chunk import DocumentChunk
from app.models.tag import document_tags
from app.models.user import User

logger = logging.getLogger(__name__)

_DEFAULT_EMBEDDING_MODELS = {
    "openai": "text-embedding-3-small",
    "ollama": "nomic-embed-text",
}

MAX_CHUNKS_PER_DOC = 60


def resolve_embedding_config(
    config: dict | None = None, db: Session | None = None
) -> tuple[str, str, dict]:
    """Return (provider, model, config). Provider is 'none' when embeddings are disabled."""
    if config is None:
        if db is not None:
            from app.core.settings_service import get_ai_config

            config = get_ai_config(db)
        else:
            config = _load_ai_config()

    explicit = (config.get("ai_embedding_provider") or "").strip().lower()
    if explicit == "none":
        return "none", "", config

    if explicit in ("openai", "ollama"):
        provider = explicit
    else:
        # Auto-inherit from AI_PROVIDER when it supports embeddings
        chat_provider = (config.get("ai_provider") or "none").strip().lower()
        provider = chat_provider if chat_provider in ("openai", "ollama") else "none"

    if provider == "openai" and not (config.get("ai_api_key") or "").strip():
        return "none", "", config

    if provider == "none":
        return "none", "", config

    model = (
        config.get("ai_embedding_model") or ""
    ).strip() or _DEFAULT_EMBEDDING_MODELS.get(provider, "")
    return provider, model, config


def is_embeddings_configured(
    config: dict | None = None, db: Session | None = None
) -> bool:
    provider, model, _ = resolve_embedding_config(config, db=db)
    return provider != "none" and bool(model)


def _split_page_text(
    page_text: str, chunk_size: int = 1200, overlap: int = 200
) -> list[str]:
    """Split a page of text into overlapping chunks along natural boundaries."""
    cleaned = re.sub(r"\n{3,}", "\n\n", page_text).strip()
    if not cleaned:
        return []
    if len(cleaned) <= chunk_size:
        return [cleaned]

    chunks: list[str] = []
    start = 0
    n = len(cleaned)
    while start < n:
        end = min(start + chunk_size, n)
        if end < n:
            # Prefer splitting on paragraph, newline, or sentence boundary
            split_at = cleaned.rfind("\n\n", start + chunk_size // 2, end)
            if split_at == -1:
                split_at = cleaned.rfind(". ", start + chunk_size // 2, end)
                if split_at != -1:
                    split_at += 1
            if split_at == -1:
                split_at = cleaned.rfind(" ", start + chunk_size // 2, end)
            if split_at > start:
                end = split_at
        piece = cleaned[start:end].strip()
        if piece:
            chunks.append(piece)
        if end >= n:
            break
        start = max(end - overlap, start + 1)
    return chunks


def build_document_chunks(
    doc: Document, chunk_size: int = 1200, overlap: int = 200
) -> list[tuple[int | None, str]]:
    """Build (page_number, content) tuples for a document."""
    meta = doc.ai_metadata or {}
    header_parts = [f"Title: {doc.ai_generated_name or doc.original_name}"]
    if doc.document_type:
        header_parts.append(f"Type: {doc.document_type}")
    if meta.get("company"):
        header_parts.append(f"Company: {meta['company']}")
    if meta.get("date"):
        header_parts.append(f"Date: {meta['date']}")
    if meta.get("amount"):
        header_parts.append(f"Amount: {meta['amount']}")
    if meta.get("account_number"):
        header_parts.append(f"Account: {meta['account_number']}")
    tag_names = [t.name for t in (doc.tags or [])]
    if tag_names:
        header_parts.append(f"Tags: {', '.join(tag_names)}")
    if meta.get("summary"):
        header_parts.append(f"Summary: {meta['summary']}")
    if doc.notes:
        header_parts.append(f"Notes: {doc.notes}")
    header = "\n".join(header_parts)

    result: list[tuple[int | None, str]] = []
    body = (doc.content_text or "").strip()
    if body:
        pages = body.split("\f")
        for page_idx, page_text in enumerate(pages, start=1):
            for piece in _split_page_text(page_text, chunk_size, overlap):
                result.append((page_idx, piece))
                if len(result) >= MAX_CHUNKS_PER_DOC:
                    break
            if len(result) >= MAX_CHUNKS_PER_DOC:
                break

    if result:
        first_page, first_text = result[0]
        result[0] = (first_page, f"{header}\n\n{first_text}")
    elif len(header_parts) > 1 or doc.ai_generated_name or doc.notes:
        result.append((1, header))

    return result


def embed_texts(
    texts: list[str], config: dict | None = None
) -> tuple[list[list[float]], str]:
    """Generate embeddings for a list of strings via OpenAI or Ollama."""
    provider, model, cfg = resolve_embedding_config(config)
    if provider == "none" or not model:
        raise ValueError("Embeddings are not configured")

    from openai import OpenAI

    timeout = int(cfg.get("ai_timeout") or 60)
    if provider == "openai":
        client = OpenAI(api_key=cfg["ai_api_key"], timeout=timeout)
    else:
        raw_base = cfg.get("ai_base_url") or ""
        base_url = (
            raw_base.rstrip("/") + "/v1" if raw_base else "http://localhost:11434/v1"
        )
        client = OpenAI(api_key="ollama", base_url=base_url, timeout=timeout)

    vectors: list[list[float]] = []
    batch_size = 32
    for i in range(0, len(texts), batch_size):
        batch = [t[:8000] for t in texts[i : i + batch_size]]
        response = client.embeddings.create(model=model, input=batch)
        # Ensure ordering matches input indices
        ordered = sorted(response.data, key=lambda item: item.index)
        vectors.extend(item.embedding for item in ordered)

    return vectors, model


def index_document_chunks(db: Session, document_id, config: dict | None = None) -> int:
    """Chunk and embed a single document, replacing any previous chunks."""
    provider, model, cfg = resolve_embedding_config(config)
    if provider == "none" or not model:
        return 0

    doc = (
        db.query(Document)
        .options(selectinload(Document.tags))
        .filter(Document.id == document_id, Document.deleted_at.is_(None))
        .first()
    )
    if not doc:
        return 0

    chunks = build_document_chunks(doc)
    if not chunks:
        return 0

    vectors, used_model = embed_texts([c[1] for c in chunks], config=cfg)
    dims = len(vectors[0]) if vectors else 0

    db.query(DocumentChunk).filter(DocumentChunk.document_id == doc.id).delete(
        synchronize_session=False
    )
    for idx, ((page_num, content), vec) in enumerate(zip(chunks, vectors)):
        db.add(
            DocumentChunk(
                document_id=doc.id,
                chunk_index=idx,
                page_number=page_num,
                content=content,
                embedding=vec,
                embedding_model=used_model,
                embedding_dims=dims,
            )
        )
    db.commit()
    return len(chunks)


def _cosine_similarity(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)


def _vector_literal(vec: list[float]) -> str:
    return "[" + ",".join(f"{x:.6f}" for x in vec) + "]"


def has_embedded_chunks(db: Session, model: str | None = None) -> bool:
    """Return True if at least one embedded chunk exists (optionally for a model)."""
    q = db.query(DocumentChunk.id).filter(DocumentChunk.embedding.isnot(None))
    if model:
        q = q.filter(DocumentChunk.embedding_model == model)
    return q.first() is not None


def semantic_search_chunks(
    db: Session,
    query_vector: list[float],
    model: str,
    allowed_doc_ids: list[UUID] | None = None,
    user: User | None = None,
    limit: int = 40,
    min_similarity: float = 0.25,
) -> list[dict]:
    """Return top matching chunks sorted by cosine similarity descending."""
    dims = len(query_vector)
    if dims == 0:
        return []

    use_pgvector = has_pg_extension(db, "vector")
    if use_pgvector:
        params: dict = {
            "qvec": _vector_literal(query_vector),
            "model": model,
            "dims": dims,
            "limit": limit,
            "min_sim": min_similarity,
        }
        where_clauses = [
            "d.deleted_at IS NULL",
            "dc.embedding IS NOT NULL",
            "dc.embedding_model = :model",
            "dc.embedding_dims = :dims",
        ]
        if user is not None and user.role != "admin":
            where_clauses.append("d.user_id = :user_id")
            params["user_id"] = str(user.id)
        if allowed_doc_ids is not None:
            if not allowed_doc_ids:
                return []
            where_clauses.append("dc.document_id = ANY(CAST(:doc_ids AS uuid[]))")
            params["doc_ids"] = [str(uid) for uid in allowed_doc_ids]

        where_sql = " AND ".join(where_clauses)
        rows = db.execute(
            text(
                f"""
                SELECT
                    dc.document_id,
                    dc.chunk_index,
                    dc.page_number,
                    dc.content,
                    1 - ((dc.embedding::vector) <=> CAST(:qvec AS vector)) AS similarity
                FROM document_chunks dc
                JOIN documents d ON d.id = dc.document_id
                WHERE {where_sql}
                  AND (1 - ((dc.embedding::vector) <=> CAST(:qvec AS vector))) >= :min_sim
                ORDER BY (dc.embedding::vector) <=> CAST(:qvec AS vector) ASC
                LIMIT :limit
                """
            ),
            params,
        ).fetchall()
        return [
            {
                "document_id": row[0],
                "chunk_index": row[1],
                "page_number": row[2],
                "content": row[3],
                "similarity": float(row[4] or 0.0),
            }
            for row in rows
        ]

    # Pure-Python fallback when pgvector extension isn't installed
    q = (
        db.query(DocumentChunk)
        .join(Document, Document.id == DocumentChunk.document_id)
        .filter(
            Document.deleted_at.is_(None),
            DocumentChunk.embedding.isnot(None),
            DocumentChunk.embedding_model == model,
            DocumentChunk.embedding_dims == dims,
        )
    )
    if user is not None and user.role != "admin":
        q = q.filter(Document.user_id == user.id)
    if allowed_doc_ids is not None:
        if not allowed_doc_ids:
            return []
        q = q.filter(DocumentChunk.document_id.in_(allowed_doc_ids))

    scored: list[dict] = []
    for chunk in q.all():
        sim = _cosine_similarity(query_vector, chunk.embedding or [])
        if sim >= min_similarity:
            scored.append(
                {
                    "document_id": chunk.document_id,
                    "chunk_index": chunk.chunk_index,
                    "page_number": chunk.page_number,
                    "content": chunk.content,
                    "similarity": sim,
                }
            )
    scored.sort(key=lambda item: item["similarity"], reverse=True)
    return scored[:limit]


def reciprocal_rank_fusion(
    ranked_lists: list[tuple[list[UUID], float]], k: int = 60
) -> list[tuple[UUID, float]]:
    """Combine multiple ranked UUID lists via Reciprocal Rank Fusion (RRF)."""
    scores: dict[UUID, float] = {}
    for ids, weight in ranked_lists:
        for rank_idx, doc_id in enumerate(ids, start=1):
            scores[doc_id] = scores.get(doc_id, 0.0) + weight / (k + rank_idx)
    return sorted(scores.items(), key=lambda pair: pair[1], reverse=True)


def find_related_documents(
    db: Session, doc: Document, user: User, limit: int = 5
) -> list[dict]:
    """Find similar/related documents via embeddings, falling back to metadata + FTS."""
    # 1. Try vector similarity from this document's first chunk (which includes metadata header)
    first_chunk = (
        db.query(DocumentChunk)
        .filter(
            DocumentChunk.document_id == doc.id,
            DocumentChunk.embedding.isnot(None),
        )
        .order_by(DocumentChunk.chunk_index.asc())
        .first()
    )
    if first_chunk and first_chunk.embedding and first_chunk.embedding_model:
        chunks = semantic_search_chunks(
            db,
            query_vector=first_chunk.embedding,
            model=first_chunk.embedding_model,
            user=user,
            limit=limit * 4,
            min_similarity=0.35,
        )
        best_by_doc: dict[UUID, float] = {}
        for c in chunks:
            cid = c["document_id"]
            if cid == doc.id:
                continue
            if cid not in best_by_doc or c["similarity"] > best_by_doc[cid]:
                best_by_doc[cid] = c["similarity"]

        if best_by_doc:
            top_ids = [
                uid
                for uid, _ in sorted(
                    best_by_doc.items(), key=lambda p: p[1], reverse=True
                )[:limit]
            ]
            docs = (
                db.query(Document)
                .options(selectinload(Document.tags))
                .filter(Document.id.in_(top_ids), Document.deleted_at.is_(None))
                .all()
            )
            doc_map = {d.id: d for d in docs}
            return [
                {
                    "document": doc_map[uid],
                    "score": round(best_by_doc[uid], 3),
                    "reason": "Similar content",
                }
                for uid in top_ids
                if uid in doc_map
            ]

    # 2. Fallback: company + shared tags + FTS similarity (works without embeddings!)
    meta = doc.ai_metadata or {}
    company = (meta.get("company") or "").strip()
    tag_ids = [t.id for t in (doc.tags or [])]
    title_words = [
        w
        for w in re.findall(r"[A-Za-z]{3,}", f"{doc.ai_generated_name or ''} {company}")
        if w.lower() not in {"the", "and", "for", "pdf", "scan", "doc", "file"}
    ][:6]

    candidates: dict[UUID, tuple[float, list[str]]] = {}

    base_q = db.query(Document).filter(
        Document.id != doc.id,
        Document.deleted_at.is_(None),
    )
    if user.role != "admin":
        base_q = base_q.filter(Document.user_id == user.id)

    if company:
        same_company = (
            base_q.filter(
                func.lower(func.coalesce(Document.ai_metadata["company"].astext, ""))
                == company.lower()
            )
            .order_by(Document.upload_date.desc())
            .limit(limit * 2)
            .all()
        )
        for d in same_company:
            score, reasons = candidates.get(d.id, (0.0, []))
            candidates[d.id] = (score + 3.0, reasons + [f"Same company ({company})"])

    if tag_ids:
        shared_tag_rows = (
            db.query(
                document_tags.c.document_id,
                func.count(document_tags.c.tag_id).label("cnt"),
            )
            .join(Document, Document.id == document_tags.c.document_id)
            .filter(
                document_tags.c.tag_id.in_(tag_ids),
                Document.id != doc.id,
                Document.deleted_at.is_(None),
                *([Document.user_id == user.id] if user.role != "admin" else []),
            )
            .group_by(document_tags.c.document_id)
            .order_by(func.count(document_tags.c.tag_id).desc())
            .limit(limit * 3)
            .all()
        )
        for uid, cnt in shared_tag_rows:
            score, reasons = candidates.get(uid, (0.0, []))
            label = f"{cnt} shared tag{'s' if cnt != 1 else ''}"
            candidates[uid] = (score + float(cnt), reasons + [label])

    if title_words:
        or_query = " OR ".join(title_words)
        tsq = func.websearch_to_tsquery("english", or_query)
        fts_rows = (
            base_q.filter(Document.search_vector.op("@@")(tsq))
            .add_columns(func.ts_rank_cd(Document.search_vector, tsq, 32).label("rk"))
            .order_by(text("rk DESC"))
            .limit(limit * 2)
            .all()
        )
        for d, rk in fts_rows:
            score, reasons = candidates.get(d.id, (0.0, []))
            if not any("Similar" in r for r in reasons):
                reasons = reasons + ["Similar topic"]
            candidates[d.id] = (score + float(rk or 0) * 2.0, reasons)

    if not candidates:
        return []

    top_ids = [
        uid
        for uid, _ in sorted(
            candidates.items(), key=lambda pair: pair[1][0], reverse=True
        )[:limit]
    ]
    docs = (
        db.query(Document)
        .options(selectinload(Document.tags))
        .filter(Document.id.in_(top_ids))
        .all()
    )
    doc_map = {d.id: d for d in docs}
    return [
        {
            "document": doc_map[uid],
            "score": round(candidates[uid][0], 3),
            "reason": " · ".join(candidates[uid][1][:2]),
        }
        for uid in top_ids
        if uid in doc_map
    ]
