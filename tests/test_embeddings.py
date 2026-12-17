"""Unit tests for document chunking and Reciprocal Rank Fusion."""

from types import SimpleNamespace
import uuid

from app.core.embeddings import build_document_chunks, reciprocal_rank_fusion


def test_build_document_chunks_tracks_pages_and_metadata():
    doc = SimpleNamespace(
        original_name="policy.pdf",
        ai_generated_name="Home Insurance Policy",
        document_type="insurance",
        ai_metadata={
            "company": "Acme Mutual",
            "date": "2025-01-15",
            "amount": "$1,200.00",
            "account_number": "POL-9988",
            "summary": "Annual homeowners coverage.",
        },
        tags=[SimpleNamespace(name="home"), SimpleNamespace(name="insurance")],
        notes="Deductible is $1000",
        content_text="Page one text about dwelling coverage.\fPage two text about roof deductible.",
    )
    chunks = build_document_chunks(doc, chunk_size=500, overlap=50)
    assert len(chunks) == 2
    assert chunks[0][0] == 1
    assert "Home Insurance Policy" in chunks[0][1]
    assert "Acme Mutual" in chunks[0][1]
    assert "Deductible is $1000" in chunks[0][1]
    assert chunks[1][0] == 2
    assert "roof deductible" in chunks[1][1]


def test_reciprocal_rank_fusion_combines_and_boosts_overlap():
    a, b, c = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    fused = reciprocal_rank_fusion([([a, b], 1.0), ([b, c], 1.0)], k=60)
    ids = [uid for uid, _ in fused]
    # b appears in both lists, so it should rank first
    assert ids[0] == b
    assert set(ids) == {a, b, c}
