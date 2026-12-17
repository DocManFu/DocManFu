"""Celery task for generating document chunk embeddings."""

import logging

from app.core.celery_app import celery_app
from app.core.embeddings import index_document_chunks, is_embeddings_configured
from app.db.session import SessionLocal

logger = logging.getLogger(__name__)


@celery_app.task(name="tasks.generate_embeddings")
def generate_embeddings(document_id: str) -> dict:
    """Chunk and embed a single document when an embedding provider is configured."""
    if not is_embeddings_configured():
        return {"document_id": document_id, "chunks": 0, "skipped": True}

    db = SessionLocal()
    try:
        count = index_document_chunks(db, document_id)
        logger.info("Indexed %d embedding chunks for document %s", count, document_id)
        return {"document_id": document_id, "chunks": count, "skipped": False}
    except Exception as exc:
        db.rollback()
        logger.warning(
            "Embedding generation failed for document %s: %s", document_id, exc
        )
        raise
    finally:
        db.close()


def dispatch_embeddings_if_configured(document_id: str) -> None:
    """Best-effort async dispatch of embedding generation."""
    try:
        if is_embeddings_configured():
            generate_embeddings.delay(str(document_id))
    except Exception as exc:
        logger.debug("Skipping embedding dispatch for %s: %s", document_id, exc)
