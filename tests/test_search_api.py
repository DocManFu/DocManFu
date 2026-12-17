"""Search endpoint against a real PostgreSQL database.

Needs full-text search and JSON operators, so it only runs when
TEST_DATABASE_URL points at a disposable Postgres database (its tables are
dropped and recreated).
"""

import os
import uuid
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from app.api import documents, saved_searches
from app.core.auth import get_current_user, require_write_access
from app.core.embeddings import semantic_search_chunks
from app.core.search import update_search_vector
from app.db.base import Base
from app.db.deps import get_db
from app.models import Document, DocumentChunk, Tag, User

DATABASE_URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    not DATABASE_URL, reason="TEST_DATABASE_URL not set (needs PostgreSQL)"
)

TODAY = date.today()


@pytest.fixture(scope="module")
def client():
    engine = create_engine(DATABASE_URL)
    with engine.begin() as conn:
        conn.execute(text("CREATE EXTENSION IF NOT EXISTS pg_trgm"))
        conn.execute(
            text(
                """
                DO $$
                BEGIN
                    IF EXISTS (SELECT 1 FROM pg_available_extensions WHERE name = 'vector') THEN
                        CREATE EXTENSION IF NOT EXISTS vector;
                    END IF;
                END $$;
                """
            )
        )
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)

    with Session() as db:
        owner = User(
            username="dustin",
            email="d@example.com",
            hashed_password="x",
            role="admin",
            token_version=0,
        )
        other = User(
            username="other",
            email="o@example.com",
            hashed_password="x",
            role="user",
            token_version=0,
        )
        db.add_all([owner, other])
        db.flush()
        bill = Tag(name="bill", color="#000000", user_id=owner.id)
        utility = Tag(name="Utility", color="#000000", user_id=owner.id)
        db.add_all([bill, utility])

        def doc(name, ai_name=None, **kw):
            d = Document(
                filename=f"{uuid.uuid4()}.pdf",
                original_name=name,
                ai_generated_name=ai_name,
                file_path="x",
                mime_type="application/pdf",
                file_size=1,
                user_id=kw.pop("user_id", owner.id),
                **kw,
            )
            db.add(d)
            return d

        doc(
            "scan1.pdf",
            "Utah Power Bill",
            content_text="Rocky Mountain Power electricity usage for Fountain Green",
            document_type="bill",
            ai_metadata={
                "company": "Rocky Mountain Power",
                "date": "2024-03-15",
                "amount": "$142.50",
                "account_number": "RMP-4821",
            },
            bill_status="unpaid",
            bill_due_date=TODAY - timedelta(days=3),
            tags=[bill, utility],
        )
        doc(
            "scan2.pdf",
            "Ford Service Invoice",
            content_text="Ford dealership oil change and tire rotation 100% done",
            document_type="invoice",
            ai_metadata={
                "company": "Ford Motor",
                "date": "2023-07-01",
                "amount": "$89.99",
                "account_number": "FORD-9900",
            },
            notes="warranty claim",
            tags=[bill],
        )
        doc(
            "city-newsletter.pdf",
            "Fountain Green City Newsletter",
            content_text="Utah county events and water restrictions",
            document_type="correspondence",
            ai_metadata={"date": "not-a-date", "summary": "Monthly city news"},
            upload_date=datetime(2022, 5, 1, tzinfo=timezone.utc),
        )
        doc("untitled.pdf", content_text=None)
        doc("scan4.pdf", ai_metadata={"date": "2024-99-99"})
        doc("private.pdf", "Utah Secret", user_id=other.id)
        doc("deleted.pdf", "Utah Deleted", deleted_at=datetime.now(timezone.utc))
        db.commit()
        for d in db.query(Document).all():
            update_search_vector(db, d.id)
        owner_id, other_id = owner.id, other.id

    app = FastAPI()
    app.include_router(documents.router)
    app.include_router(saved_searches.router)
    current = {"user": SimpleNamespace(id=owner_id, role="admin")}

    def override_db():
        with Session() as db:
            yield db

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_current_user] = lambda: current["user"]
    app.dependency_overrides[require_write_access] = lambda: current["user"]
    test_client = TestClient(app)
    test_client.current = current
    test_client.other = SimpleNamespace(id=other_id, role="user")
    test_client.owner = current["user"]
    test_client.session_factory = Session
    yield test_client
    Base.metadata.drop_all(engine)


def names(client, q, **params):
    res = client.get("/api/documents/search", params={"q": q, **params})
    assert res.status_code == 200, res.text
    return sorted(d["original_name"] for d in res.json()["documents"])


@pytest.mark.parametrize(
    "q, expected",
    [
        ("title:utah", ["private.pdf", "scan1.pdf"]),  # admin sees all users
        ("ocr:ford", ["scan2.pdf"]),
        ("ocr:100%", ["scan2.pdf"]),  # LIKE wildcards are literal
        ("tag:bill", ["scan1.pdf", "scan2.pdf"]),
        ("tag:utility", ["scan1.pdf"]),  # case-insensitive
        ("tag:bill -tag:utility", ["scan2.pdf"]),
        ("type:bill", ["scan1.pdf"]),
        ('type:"bank statement"', []),
        ("company:ford", ["scan2.pdf"]),
        ("from:rocky", ["scan1.pdf"]),
        ("notes:warranty", ["scan2.pdf"]),
        ("is:unpaid", ["scan1.pdf"]),
        ("is:overdue", ["scan1.pdf"]),
        ("is:bill", ["scan1.pdf"]),
        ("has:notes", ["scan2.pdf"]),
        ("-has:text title:untitled", ["untitled.pdf"]),
        ("is:untyped -title:utah", ["scan4.pdf", "untitled.pdf"]),
        ("date:2024", ["scan1.pdf"]),
        ("date:2024-03", ["scan1.pdf"]),
        ("after:2023 before:2024", ["scan2.pdf"]),
        ("date:2022-05", ["city-newsletter.pdf"]),  # bad AI date -> upload date
        ("utah", ["city-newsletter.pdf", "private.pdf", "scan1.pdf"]),
        ("utah -tag:bill", ["city-newsletter.pdf", "private.pdf"]),
        ('"fountain green" type:correspondence', ["city-newsletter.pdf"]),
        ("-title:utah title:ford", ["scan2.pdf"]),
    ],
)
def test_operators(client, q, expected):
    assert names(client, q) == expected


def test_negation_keeps_rows_with_null_fields(client):
    # untitled.pdf has no ai_generated_name / content / company
    assert "untitled.pdf" in names(client, "-title:utah -ocr:ford -company:ford")


def test_newer_and_older_than(client):
    recent = names(client, "newer_than:30d")
    assert "untitled.pdf" in recent and "scan2.pdf" not in recent
    assert "scan2.pdf" in names(client, "older_than:1y")


def test_non_admin_sees_only_own_documents(client):
    client.current["user"] = client.other
    try:
        assert names(client, "title:utah") == ["private.pdf"]
    finally:
        client.current["user"] = client.owner


def test_soft_deleted_excluded(client):
    assert "deleted.pdf" not in names(client, "title:deleted")


def test_response_terms_errors_and_facets(client):
    body = client.get(
        "/api/documents/search", params={"q": "tag:bill is:shiny", "limit": 1}
    ).json()
    assert body["total"] == 2
    assert len(body["documents"]) == 1
    assert body["terms"] == [
        {"key": "tag", "value": "bill", "negated": False, "start": 0, "end": 8}
    ]
    assert body["errors"] and "is:shiny" in body["errors"][0]
    facets = body["facets"]
    # facets cover the whole result set, not just the page
    assert {f["value"]: f["count"] for f in facets["tags"]} == {"bill": 2, "Utility": 1}
    assert {f["value"] for f in facets["types"]} == {"bill", "invoice"}
    assert [f["value"] for f in facets["years"]] == ["2024", "2023"]


def test_term_spans_are_utf16_offsets(client):
    q = "\U0001f600 tag:bill"  # emoji is 2 UTF-16 code units
    term = client.get("/api/documents/search", params={"q": q}).json()["terms"][0]
    assert (term["start"], term["end"]) == (3, 11)


def test_impossible_ai_date_falls_back_to_upload_date(client):
    assert "scan4.pdf" in names(client, f"date:{TODAY.year}")
    assert names(client, "date:2024-12") == []


def test_highlights_and_document_date(client):
    body = client.get("/api/documents/search", params={"q": "ocr:oil"}).json()
    doc = body["documents"][0]
    assert "<mark>" in doc["headline"]
    assert doc["document_date"] == "2023-07-01"

    # No text query: fall back to the AI summary
    body = client.get("/api/documents/search", params={"q": "type:correspondence"})
    assert body.json()["documents"][0]["headline"] == "Monthly city news"


def test_sorting(client):
    def order(sort):
        res = client.get(
            "/api/documents/search", params={"q": "tag:bill", "sort": sort}
        )
        return [d["original_name"] for d in res.json()["documents"]]

    assert order("newest") == ["scan1.pdf", "scan2.pdf"]
    assert order("oldest") == ["scan2.pdf", "scan1.pdf"]
    assert order("name") == ["scan2.pdf", "scan1.pdf"]  # Ford < Utah


def test_legacy_params_still_work(client):
    assert names(client, "utah", tag="bill") == ["scan1.pdf"]


def test_new_operators_amount_account_filename_multi_or(client):
    assert names(client, "amount:>100") == ["scan1.pdf"]
    assert names(client, "amount:<100") == ["scan2.pdf"]
    assert names(client, "amount:80..150") == ["scan1.pdf", "scan2.pdf"]
    assert names(client, "amount:$142.50") == ["scan1.pdf"]
    assert names(client, "account:4821") == ["scan1.pdf"]
    assert names(client, "filename:newsletter") == ["city-newsletter.pdf"]
    assert names(client, "type:bill,invoice") == ["scan1.pdf", "scan2.pdf"]
    assert names(client, "has:amount") == ["scan1.pdf", "scan2.pdf"]
    assert names(client, "has:account") == ["scan1.pdf", "scan2.pdf"]
    assert names(client, "due_before:7d") == ["scan1.pdf"]


def test_weighted_ranking_tags_and_prefix(client):
    # Tag name "utility" is now indexed in weighted search_vector
    assert "scan1.pdf" in names(client, "utility")
    # Account number is indexed in search_vector
    assert "scan1.pdf" in names(client, "4821")
    # Prefix matching on last token: "mount" -> "Mountain"
    assert "scan1.pdf" in names(client, "rocky mount")
    # Title match (weight A) outranks body-only match (weight C) for "utah"
    res = client.get("/api/documents/search", params={"q": "utah", "sort": "relevance"})
    docs = res.json()["documents"]
    assert docs[0]["original_name"] in ("scan1.pdf", "private.pdf")
    assert docs[-1]["original_name"] == "city-newsletter.pdf"


def test_fuzzy_fallback_and_did_you_mean(client):
    # Typo "dealrship" misses exact FTS, triggers pg_trgm fuzzy fallback
    res = client.get("/api/documents/search", params={"q": "dealrship"})
    assert res.status_code == 200
    body = res.json()
    assert body["fuzzy_fallback"] is True
    assert any(d["original_name"] == "scan2.pdf" for d in body["documents"])

    # Typo on title word "newsltter" misses FTS and suggests "newsletter"
    res2 = client.get("/api/documents/search", params={"q": "newsltter"})
    assert res2.status_code == 200
    body2 = res2.json()
    assert body2["did_you_mean"] == "newsletter"


def test_company_facet_suggestions_and_title_highlights(client):
    body = client.get("/api/documents/search", params={"q": "tag:bill"}).json()
    companies = {c["value"]: c["count"] for c in body["facets"]["companies"]}
    assert companies == {"Ford Motor": 1, "Rocky Mountain Power": 1}

    sug = client.get("/api/documents/search/suggestions").json()
    assert "Rocky Mountain Power" in sug["companies"]
    assert "bill" in sug["tags"]

    hl_body = client.get("/api/documents/search", params={"q": "warranty"}).json()
    doc = hl_body["documents"][0]
    assert "notes" in doc["matched_in"]
    assert "<mark>warranty</mark>" in doc["headline"].lower()


def test_export_csv_with_search_query(client):
    res = client.get("/api/documents/export/csv", params={"q": "amount:>100"})
    assert res.status_code == 200
    lines = res.text.strip().splitlines()
    assert len(lines) == 2
    assert "Rocky Mountain Power" in lines[1]
    assert "$142.50" in lines[1]


def test_saved_searches_crud(client):
    created = client.post(
        "/api/saved-searches",
        json={"name": "Unpaid Bills", "query": "is:unpaid", "pinned": True},
    )
    assert created.status_code == 201, created.text
    sid = created.json()["id"]

    listed = client.get("/api/saved-searches").json()
    assert len(listed) == 1 and listed[0]["name"] == "Unpaid Bills"

    updated = client.put(
        f"/api/saved-searches/{sid}", json={"name": "Overdue", "pinned": False}
    )
    assert updated.status_code == 200
    assert updated.json()["name"] == "Overdue" and updated.json()["pinned"] is False

    deleted = client.delete(f"/api/saved-searches/{sid}")
    assert deleted.status_code == 200
    assert client.get("/api/saved-searches").json() == []


def test_related_documents_and_pgvector_chunks(client):
    with client.session_factory() as db:
        scan1 = db.query(Document).filter(Document.original_name == "scan1.pdf").one()
        scan2 = db.query(Document).filter(Document.original_name == "scan2.pdf").one()

        # Fallback related docs (shared "bill" tag)
        res = client.get(f"/api/documents/{scan1.id}/related")
        assert res.status_code == 200
        rel_names = [d["original_name"] for d in res.json()]
        assert "scan2.pdf" in rel_names

        # Seed small 3-dim embeddings and verify pgvector cosine search works natively
        db.add_all(
            [
                DocumentChunk(
                    document_id=scan1.id,
                    chunk_index=0,
                    page_number=1,
                    content="Electricity utility bill",
                    embedding=[1.0, 0.0, 0.0],
                    embedding_model="test-embed",
                    embedding_dims=3,
                ),
                DocumentChunk(
                    document_id=scan2.id,
                    chunk_index=0,
                    page_number=1,
                    content="Auto maintenance service",
                    embedding=[0.0, 1.0, 0.0],
                    embedding_model="test-embed",
                    embedding_dims=3,
                ),
            ]
        )
        db.commit()

        hits = semantic_search_chunks(
            db,
            query_vector=[0.95, 0.05, 0.0],
            model="test-embed",
            limit=5,
            min_similarity=0.5,
        )
        assert len(hits) == 1
        assert hits[0]["document_id"] == scan1.id
