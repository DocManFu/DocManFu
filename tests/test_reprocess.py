"""Reprocessing one document: the full pipeline, or AI analysis only."""

import uuid
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import documents
from app.core.auth import require_write_access
from app.db.deps import get_db


class FakeSession:
    def add(self, obj):
        obj.id = uuid.uuid4()

    def commit(self):
        pass

    def refresh(self, obj):
        pass


@pytest.fixture
def env(tmp_path, monkeypatch):
    """A processed document, a configured provider, and recorded task dispatches."""
    import app.tasks.ai_analysis as ai_module
    import app.tasks.ocr as ocr_module

    (tmp_path / "a.pdf").write_bytes(b"%PDF-1.4")
    doc = SimpleNamespace(
        id=uuid.uuid4(), file_path="a.pdf", processed_date=None, content_text="text"
    )
    env = SimpleNamespace(doc=doc, provider="nous", dispatched=[])

    def recorder(name):
        def delay(job_id, document_id):
            env.dispatched.append(name)
            return SimpleNamespace(id="celery-1")

        return delay

    monkeypatch.setattr(ocr_module.process_ocr, "delay", recorder("ocr"))
    monkeypatch.setattr(ai_module.process_ai_analysis, "delay", recorder("ai"))
    monkeypatch.setattr(documents.settings, "UPLOAD_DIR", str(tmp_path))
    monkeypatch.setattr(documents, "_get_document_or_404", lambda *a: doc)
    monkeypatch.setattr(documents, "get_setting", lambda db, key: env.provider)

    app = FastAPI()
    app.include_router(documents.router)
    app.dependency_overrides[get_db] = lambda: FakeSession()
    app.dependency_overrides[require_write_access] = lambda: SimpleNamespace()
    client = TestClient(app)
    env.post = lambda query="": client.post(f"/api/documents/{doc.id}/reprocess{query}")
    return env


def test_default_runs_ocr(env):
    assert env.post().json()["jobs"][0]["job_type"] == "ocr"
    assert env.dispatched == ["ocr"]


def test_ai_only_skips_ocr(env):
    assert env.post("?ai_only=true").json()["jobs"][0]["job_type"] == "ai_analysis"
    assert env.dispatched == ["ai"]


def test_ai_only_needs_finished_ocr(env):
    env.doc.content_text = None
    assert env.post("?ai_only=true").status_code == 400
    assert env.dispatched == []


def test_ai_only_needs_a_provider(env):
    env.provider = "none"
    assert env.post("?ai_only=true").status_code == 400
    assert env.dispatched == []
