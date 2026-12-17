"""Full-text search utilities for weighted search_vector maintenance and extension checks."""

import logging

from sqlalchemy import text
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

# Weighted tsvector expression:
#   A — Title (ai_generated_name, original_name) and company
#   B — Tags, notes, AI summary, and account number
#   C — OCR body text
_WEIGHTED_TSVECTOR_SQL = """
    setweight(to_tsvector('english',
        coalesce(d.ai_generated_name, '') || ' ' ||
        coalesce(d.original_name, '') || ' ' ||
        coalesce(d.ai_metadata->>'company', '')
    ), 'A') ||
    setweight(to_tsvector('english',
        coalesce((
            SELECT string_agg(t.name, ' ')
            FROM document_tags dt
            JOIN tags t ON t.id = dt.tag_id
            WHERE dt.document_id = d.id
        ), '') || ' ' ||
        coalesce(d.notes, '') || ' ' ||
        coalesce(d.ai_metadata->>'summary', '') || ' ' ||
        regexp_replace(coalesce(d.ai_metadata->>'account_number', ''), '[^A-Za-z0-9]+', ' ', 'g')
    ), 'B') ||
    setweight(to_tsvector('english',
        coalesce(d.content_text, '')
    ), 'C')
"""


def update_search_vector(db: Session, document_id) -> None:
    """Recompute the weighted tsvector for a single document."""
    db.execute(
        text(
            f"""
            UPDATE documents d SET search_vector = {_WEIGHTED_TSVECTOR_SQL}
            WHERE d.id = :doc_id
            """
        ),
        {"doc_id": str(document_id)},
    )
    db.commit()


def update_search_vectors(db: Session, document_ids: list) -> None:
    """Recompute weighted tsvectors for a batch of documents."""
    if not document_ids:
        return
    ids = [str(doc_id) for doc_id in document_ids]
    db.execute(
        text(
            f"""
            UPDATE documents d SET search_vector = {_WEIGHTED_TSVECTOR_SQL}
            WHERE d.id = ANY(CAST(:doc_ids AS uuid[]))
            """
        ),
        {"doc_ids": ids},
    )
    db.commit()


def update_all_search_vectors(db: Session) -> int:
    """Recompute weighted tsvectors for all non-deleted documents."""
    result = db.execute(
        text(
            f"""
            UPDATE documents d SET search_vector = {_WEIGHTED_TSVECTOR_SQL}
            WHERE d.deleted_at IS NULL
            """
        )
    )
    db.commit()
    return result.rowcount or 0


def has_pg_extension(db: Session, ext_name: str) -> bool:
    """Return True if a PostgreSQL extension is installed in the current database."""
    try:
        row = db.execute(
            text("SELECT 1 FROM pg_extension WHERE extname = :name"),
            {"name": ext_name},
        ).first()
        return row is not None
    except Exception:
        return False
