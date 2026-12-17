"""Removing pages from a stored PDF: the file edit and the API endpoint."""

import random
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace

import pymupdf
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import documents
from app.core.auth import require_write_access
from app.core.pdf_pages import PageEditError, delete_pdf_pages, extract_pdf_text
from app.db.deps import get_db


def make_pdf(path, texts):
    """A PDF with one page per entry; an empty string makes a blank page."""
    pdf = pymupdf.open()
    for text in texts:
        page = pdf.new_page()
        if text:
            page.insert_text((72, 72), text)
    pdf.save(path)
    pdf.close()


def page_texts(path):
    with pymupdf.open(path) as pdf:
        return [page.get_text().strip() for page in pdf]


# --- delete_pdf_pages -------------------------------------------------------


def test_removes_selected_pages(tmp_path):
    path = tmp_path / "doc.pdf"
    make_pdf(path, ["one", "", "three", ""])
    assert delete_pdf_pages(path, [2, 4]) == 2
    assert page_texts(path) == ["one", "three"]


def test_duplicates_and_order_do_not_matter(tmp_path):
    path = tmp_path / "doc.pdf"
    make_pdf(path, ["one", "two", "three"])
    assert delete_pdf_pages(path, [3, 1, 3]) == 1
    assert page_texts(path) == ["two"]


def test_removing_scanned_pages_reclaims_their_images(tmp_path):
    """Scans are image pages, so removing half of them should roughly halve the file."""
    path = tmp_path / "scan.pdf"
    pdf = pymupdf.open()
    rng = random.Random(0)
    for _ in range(4):
        page = pdf.new_page()
        # Incompressible pixels stand in for a real scanned page image
        pix = pymupdf.Pixmap(
            pymupdf.csRGB, 200, 200, rng.randbytes(200 * 200 * 3), False
        )
        page.insert_image(page.rect, pixmap=pix)
    pdf.save(path, deflate=True)
    pdf.close()
    before = path.stat().st_size
    delete_pdf_pages(path, [2, 4])
    assert path.stat().st_size < before * 0.6


def test_file_shrinks(tmp_path):
    path = tmp_path / "doc.pdf"
    make_pdf(path, ["keep"] + ["filler " * 400] * 5)
    before = path.stat().st_size
    delete_pdf_pages(path, [2, 3, 4, 5, 6])
    assert path.stat().st_size < before


@pytest.mark.parametrize(
    "pages, message",
    [
        ([], "No pages"),
        ([0], "does not exist"),
        ([4], "does not exist"),
        ([1, 2, 3], "every page"),
    ],
)
def test_rejects_bad_requests_and_leaves_file_alone(tmp_path, pages, message):
    path = tmp_path / "doc.pdf"
    make_pdf(path, ["one", "two", "three"])
    original = path.read_bytes()
    with pytest.raises(PageEditError, match=message):
        delete_pdf_pages(path, pages)
    assert path.read_bytes() == original
    assert list(tmp_path.iterdir()) == [path]  # no temp file left behind


def test_rejects_unreadable_file(tmp_path):
    path = tmp_path / "doc.pdf"
    path.write_bytes(b"not a pdf")
    with pytest.raises(PageEditError):
        delete_pdf_pages(path, [1])


def test_extracted_text_keeps_page_breaks(tmp_path):
    path = tmp_path / "doc.pdf"
    make_pdf(path, ["alpha", "beta"])
    text = extract_pdf_text(path)
    assert "alpha" in text and "beta" in text and "\f" in text


# --- POST /api/documents/{id}/pages/delete ----------------------------------


class FakeQuery:
    def __init__(self, result):
        self.result = result

    def options(self, *a):
        return self

    def filter(self, *a):
        return self

    def first(self):
        return self.result


class FakeSession:
    def __init__(self, env):
        self.env = env

    def query(self, entity):
        # The busy-job check queries ProcessingJob.id; the refetch queries Document
        if entity is documents.Document:
            return FakeQuery(self.env.doc)
        return FakeQuery(self.env.busy)

    def commit(self):
        self.env.commits += 1


@pytest.fixture
def env(tmp_path, monkeypatch):
    now = datetime.now(timezone.utc)
    make_pdf(tmp_path / "a.pdf", ["first page", "", "third page"])
    doc = SimpleNamespace(
        id=uuid.uuid4(),
        filename="a.pdf",
        original_name="scan.pdf",
        content_text="old text",
        ai_generated_name="Water Bill",
        document_type="bill",
        ai_metadata=None,
        notes=None,
        file_path="a.pdf",
        mime_type="application/pdf",
        file_size=0,
        upload_date=now,
        processed_date=now,
        created_at=now,
        updated_at=now,
        tags=[],
    )
    env = SimpleNamespace(doc=doc, busy=None, commits=0, reindexed=[], embedded=[])

    import app.tasks.embeddings as emb_module

    monkeypatch.setattr(documents.settings, "UPLOAD_DIR", str(tmp_path))
    monkeypatch.setattr(documents, "_get_document_or_404", lambda *a: doc)
    monkeypatch.setattr(
        documents, "update_search_vector", lambda db, i: env.reindexed.append(i)
    )
    monkeypatch.setattr(
        emb_module, "dispatch_embeddings_if_configured", env.embedded.append
    )

    app = FastAPI()
    app.include_router(documents.router)
    app.dependency_overrides[get_db] = lambda: FakeSession(env)
    app.dependency_overrides[require_write_access] = lambda: SimpleNamespace()
    client = TestClient(app)
    env.path = tmp_path / "a.pdf"
    env.post = lambda pages: client.post(
        f"/api/documents/{doc.id}/pages/delete", json={"pages": pages}
    )
    return env


def test_endpoint_removes_page_and_refreshes_document(env):
    res = env.post([2])
    assert res.status_code == 200
    assert page_texts(env.path) == ["first page", "third page"]
    assert (
        "first page" in env.doc.content_text and "old text" not in env.doc.content_text
    )
    assert env.doc.file_size == env.path.stat().st_size
    assert env.doc.ai_generated_name == "Water Bill"  # AI is not rerun
    assert env.reindexed == [env.doc.id]
    assert env.embedded == [str(env.doc.id)]


def test_endpoint_refuses_while_processing(env):
    env.busy = (uuid.uuid4(),)
    assert env.post([2]).status_code == 409
    assert len(page_texts(env.path)) == 3


def test_endpoint_refuses_images(env):
    env.doc.mime_type = "image/png"
    assert env.post([1]).status_code == 400


def test_endpoint_reports_bad_pages(env):
    res = env.post([1, 2, 3])
    assert res.status_code == 400
    assert "every page" in res.json()["detail"]
    assert env.commits == 0


def test_endpoint_needs_pages(env):
    assert env.post([]).status_code == 422
