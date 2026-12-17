"""Enhanced search: pg_trgm, optional pgvector, weighted search_vector, saved_searches, document_chunks

Revision ID: c5d6e7f8a9b0
Revises: b4c5d6e7f8a9
Create Date: 2026-12-17 12:30:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import ARRAY, REAL, UUID

revision: str = "c5d6e7f8a9b0"
down_revision: Union[str, None] = "b4c5d6e7f8a9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Enable pg_trgm for fuzzy / OCR-typo tolerant search and fast ILIKE indexes
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")

    # Enable pgvector when available on the PostgreSQL server
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_available_extensions WHERE name = 'vector') THEN
                CREATE EXTENSION IF NOT EXISTS vector;
            END IF;
        END $$;
        """)

    # Trigram GIN indexes for fast ILIKE and fuzzy similarity queries
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_documents_original_name_trgm "
        "ON documents USING gin (original_name gin_trgm_ops)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_documents_ai_name_trgm "
        "ON documents USING gin (ai_generated_name gin_trgm_ops)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_documents_notes_trgm "
        "ON documents USING gin (notes gin_trgm_ops)"
    )

    # Recompute search_vector with field weights (A: title/company, B: tags/notes/summary/account, C: OCR)
    op.execute("""
        UPDATE documents d SET search_vector =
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
        """)

    # Saved searches ("Smart Folders")
    op.create_table(
        "saved_searches",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "user_id",
            UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("query", sa.Text, nullable=False),
        sa.Column("icon", sa.String(50), nullable=True),
        sa.Column("pinned", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index("ix_saved_searches_user_id", "saved_searches", ["user_id"])

    # Document chunks + embeddings for hybrid semantic search & RAG Q&A
    op.create_table(
        "document_chunks",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "document_id",
            UUID(as_uuid=True),
            sa.ForeignKey("documents.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("chunk_index", sa.Integer, nullable=False),
        sa.Column("page_number", sa.Integer, nullable=True),
        sa.Column("content", sa.Text, nullable=False),
        sa.Column("embedding", ARRAY(REAL), nullable=True),
        sa.Column("embedding_model", sa.String(100), nullable=True),
        sa.Column("embedding_dims", sa.Integer, nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index("ix_document_chunks_document_id", "document_chunks", ["document_id"])
    op.create_index(
        "ix_document_chunks_model_dims",
        "document_chunks",
        ["embedding_model", "embedding_dims"],
    )


def downgrade() -> None:
    op.drop_index("ix_document_chunks_model_dims", table_name="document_chunks")
    op.drop_index("ix_document_chunks_document_id", table_name="document_chunks")
    op.drop_table("document_chunks")
    op.drop_index("ix_saved_searches_user_id", table_name="saved_searches")
    op.drop_table("saved_searches")
    op.execute("DROP INDEX IF EXISTS ix_documents_notes_trgm")
    op.execute("DROP INDEX IF EXISTS ix_documents_ai_name_trgm")
    op.execute("DROP INDEX IF EXISTS ix_documents_original_name_trgm")
