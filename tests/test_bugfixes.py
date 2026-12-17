"""Regression tests for #1 bug fixes: OCR→AI settings, Redis settings cache,
tag counts & ownership, and job cancel permissions."""

import uuid
from datetime import datetime, timezone
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import documents, jobs, tags
from app.core import settings_service
from app.core.auth import get_current_user
from app.db.deps import get_db


def test_settings_cache_invalidates_when_remote_version_changes(monkeypatch):
    """Updating settings on another worker bumps the Redis version and clears local cache."""
    settings_service.clear_cache()

    fake_redis_state = {"version": 1}

    class FakeRedis:
        def get(self, key):
            return str(fake_redis_state["version"])

        def incr(self, key):
            fake_redis_state["version"] += 1
            return fake_redis_state["version"]

    monkeypatch.setattr(settings_service, "_get_redis", lambda: FakeRedis())

    db_values = {"ai_provider": "openai"}

    class FakeQuery:
        def filter(self, *args, **kwargs):
            return self

        def first(self):
            val = db_values.get("ai_provider")
            if val is None:
                return None
            return SimpleNamespace(key="ai_provider", value=val, is_secret=False)

    class FakeDB:
        def __init__(self):
            self.queries = 0

        def query(self, model):
            self.queries += 1
            return FakeQuery()

    db = FakeDB()

    # First read populates cache
    assert settings_service.get_setting(db, "ai_provider") == "openai"
    assert db.queries == 1

    # Second read hits local cache
    assert settings_service.get_setting(db, "ai_provider") == "openai"
    assert db.queries == 1

    # Another worker updates DB and bumps remote version
    db_values["ai_provider"] = "anthropic"
    fake_redis_state["version"] += 1

    # Next read sees new remote version and reloads from DB immediately
    assert settings_service.get_setting(db, "ai_provider") == "anthropic"
    assert db.queries == 2

    settings_service.clear_cache()


def test_settings_cache_works_when_redis_unavailable(monkeypatch):
    """Redis failures fall back gracefully to local cache."""
    settings_service.clear_cache()

    def broken_redis():
        raise ConnectionError("redis down")

    monkeypatch.setattr(settings_service, "_get_redis", broken_redis)

    class FakeQuery:
        def filter(self, *args, **kwargs):
            return self

        def first(self):
            return SimpleNamespace(key="ai_provider", value="ollama", is_secret=False)

    class FakeDB:
        def __init__(self):
            self.queries = 0

        def query(self, model):
            self.queries += 1
            return FakeQuery()

    db = FakeDB()
    assert settings_service.get_setting(db, "ai_provider") == "ollama"
    assert settings_service.get_setting(db, "ai_provider") == "ollama"
    assert db.queries == 1

    settings_service.clear_cache()


def test_ocr_chains_ai_using_db_setting(tmp_path, monkeypatch):
    """OCR dispatches AI analysis when ai_provider is configured in DB even if env is 'none'."""
    from app.tasks import ocr as ocr_module

    pdf_file = tmp_path / "doc.pdf"
    pdf_file.write_bytes(b"%PDF-1.4")

    doc_id = uuid.uuid4()
    job_id = uuid.uuid4()
    doc = SimpleNamespace(
        id=doc_id,
        file_path="doc.pdf",
        file_size=8,
        mime_type="application/pdf",
        original_name="doc.pdf",
        content_text=None,
        processed_date=None,
        user_id=uuid.uuid4(),
    )

    class FakeDB:
        def get(self, model, pk):
            return doc

        def commit(self):
            pass

        def rollback(self):
            pass

        def close(self):
            pass

    dispatched_ai = []
    dispatched_embed = []

    monkeypatch.setattr(ocr_module.settings, "UPLOAD_DIR", str(tmp_path))
    monkeypatch.setattr(ocr_module.settings, "AI_PROVIDER", "none")
    monkeypatch.setattr(ocr_module.process_ocr, "_get_db", lambda: FakeDB())
    monkeypatch.setattr(ocr_module.process_ocr, "mark_job_started", lambda jid: None)
    monkeypatch.setattr(
        ocr_module.process_ocr, "update_job_progress", lambda jid, p, s=None: None
    )
    monkeypatch.setattr(
        ocr_module.process_ocr, "mark_job_completed", lambda jid, result_data=None: None
    )
    monkeypatch.setattr(
        ocr_module, "_ocr_pdf", lambda task, jid, path, d: ("hello world", 1)
    )
    monkeypatch.setattr("app.core.search.update_search_vector", lambda db, did: None)
    monkeypatch.setattr("app.core.events.publish_event", lambda evt, data: None)
    monkeypatch.setattr(
        settings_service,
        "get_setting",
        lambda db, key: "openai" if key == "ai_provider" else "",
    )
    monkeypatch.setattr(
        ocr_module, "_dispatch_ai_analysis", lambda db, did: dispatched_ai.append(did)
    )
    monkeypatch.setattr(
        "app.tasks.embeddings.dispatch_embeddings_if_configured",
        lambda did: dispatched_embed.append(did),
    )

    ocr_module.process_ocr.run(str(job_id), str(doc_id))

    assert dispatched_ai == [str(doc_id)]
    assert dispatched_embed == []


def test_readonly_user_cannot_cancel_job():
    """Readonly users receive 403 when attempting to cancel a processing job."""
    app = FastAPI()
    app.include_router(jobs.router)
    readonly_user = SimpleNamespace(id=uuid.uuid4(), role="readonly", is_active=True)
    app.dependency_overrides[get_current_user] = lambda: readonly_user
    app.dependency_overrides[get_db] = lambda: SimpleNamespace()

    client = TestClient(app)
    resp = client.post(f"/api/jobs/{uuid.uuid4()}/cancel")
    assert resp.status_code == 403


def test_list_tags_query_excludes_soft_deleted_documents():
    """Verify list_tags compiles an outer join to documents filtered by deleted_at IS NULL."""
    captured = {}

    class RecordingQuery:
        def __init__(self, *cols):
            self.cols = cols
            self.joins = []

        def outerjoin(self, target, onclause=None):
            self.joins.append((target, str(onclause)))
            return self

        def filter(self, *args):
            return self

        def group_by(self, *args):
            return self

        def order_by(self, *args):
            return self

        def all(self):
            captured["joins"] = self.joins
            return []

    class FakeDB:
        def query(self, *cols):
            return RecordingQuery(*cols)

    admin = SimpleNamespace(id=uuid.uuid4(), role="admin")
    tags.list_tags(db=FakeDB(), user=admin)

    assert len(captured["joins"]) == 2
    target, onclause = captured["joins"][1]
    assert target.__tablename__ == "documents"
    assert "deleted_at IS NULL" in onclause


def test_admin_update_document_tags_uses_document_owner_id(monkeypatch):
    """When an admin updates tags on another user's document, tags are owned by doc.user_id."""
    owner_id = uuid.uuid4()
    admin_id = uuid.uuid4()
    doc_id = uuid.uuid4()

    doc = SimpleNamespace(
        id=doc_id,
        filename="a.pdf",
        original_name="a.pdf",
        content_text=None,
        ai_generated_name=None,
        document_type=None,
        ai_metadata=None,
        notes=None,
        file_path="a.pdf",
        mime_type="application/pdf",
        file_size=10,
        upload_date=datetime.now(timezone.utc),
        processed_date=None,
        created_at=datetime.now(timezone.utc),
        updated_at=datetime.now(timezone.utc),
        tags=[],
        bill_status=None,
        bill_due_date=None,
        bill_paid_at=None,
        user_id=owner_id,
    )

    added_tags = []

    class FakeQuery:
        def __init__(self, model):
            self.model = model

        def filter(self, *args):
            return self

        def options(self, *args):
            return self

        def first(self):
            if self.model is documents.Tag:
                return None
            return doc

    class FakeDB:
        def query(self, model):
            return FakeQuery(model)

        def add(self, obj):
            obj.id = uuid.uuid4()
            added_tags.append(obj)

        def flush(self):
            pass

        def commit(self):
            pass

    monkeypatch.setattr(documents, "_get_document_or_404", lambda db, did, user: doc)
    monkeypatch.setattr(documents, "update_search_vector", lambda db, did: None)
    monkeypatch.setattr(
        "app.tasks.embeddings.dispatch_embeddings_if_configured", lambda did: None
    )

    admin = SimpleNamespace(id=admin_id, role="admin")
    req = documents.DocumentUpdateRequest(tags=["taxes"])
    documents.update_document(doc_id, req, db=FakeDB(), user=admin)

    assert len(added_tags) == 1
    assert added_tags[0].name == "taxes"
    assert added_tags[0].user_id == owner_id
