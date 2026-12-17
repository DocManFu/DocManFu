"""Nous Portal provider: catalog filtering, request shape, and settings API."""

from types import SimpleNamespace

import httpx
import openai
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import settings as settings_api
from app.core import ai_provider, nous
from app.core.auth import require_admin
from app.db.deps import get_db

CONFIG = {
    "ai_provider": "nous",
    "ai_api_key": "key",
    "ai_model": "vendor/any-model",
    "ai_base_url": "http://ollama:11434",  # left over from Ollama, must be ignored
}


def _response(content, finish_reason="stop"):
    message = SimpleNamespace(content=content)
    return SimpleNamespace(
        choices=[SimpleNamespace(message=message, finish_reason=finish_reason)]
    )


@pytest.fixture
def fake_openai(monkeypatch):
    """Replace the OpenAI client; ``replies`` are returned (or raised) in order."""
    fake = SimpleNamespace(client_args=None, calls=[], replies=[])

    def create(**kwargs):
        fake.calls.append(kwargs)
        reply = fake.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    def client(**kwargs):
        fake.client_args = kwargs
        return SimpleNamespace(
            chat=SimpleNamespace(completions=SimpleNamespace(create=create))
        )

    monkeypatch.setattr(openai, "OpenAI", client)
    return fake


@pytest.fixture
def api(monkeypatch):
    monkeypatch.setattr(settings_api, "get_ai_config", lambda db: dict(CONFIG))
    app = FastAPI()
    app.include_router(settings_api.router)
    app.dependency_overrides[require_admin] = lambda: SimpleNamespace(username="a")
    app.dependency_overrides[get_db] = lambda: None
    return TestClient(app)


@pytest.fixture
def catalog(monkeypatch):
    def model(id, outputs=("text",), inputs=("text",), **extra):
        return {
            "id": id,
            "name": id.upper(),
            "architecture": {
                "output_modalities": list(outputs),
                "input_modalities": list(inputs),
            },
            "pricing": {"prompt": "0.0000001050", "completion": "0.0000003000"},
            **extra,
        }

    data = [
        model("b/vision", inputs=("text", "image"), endpoints=[nous._CHAT_ENDPOINT]),
        model("a/no-endpoints-field"),
        model("a/chat:batch", endpoints=["/api/v1/batches"]),
        model("a/embed", outputs=("embeddings",)),
    ]
    monkeypatch.setattr(nous, "_cache", [])
    monkeypatch.setattr(
        nous.httpx,
        "get",
        lambda url, timeout: httpx.Response(
            200, json={"data": data}, request=httpx.Request("GET", url)
        ),
    )


def test_text_analysis_request(fake_openai):
    fake_openai.replies = [
        _response(
            '<think>{hmm}</think>\nHere it is:\n{"document_type": "bill"}\nDone.'
        ),
    ]
    result = ai_provider.analyze_document("text", "a.pdf", CONFIG)

    assert result.document_type == "bill"
    assert fake_openai.client_args["base_url"] == nous.NOUS_BASE_URL
    (call,) = fake_openai.calls
    assert call["model"] == "vendor/any-model"
    assert call["max_tokens"] == 16000
    assert "temperature" not in call and "response_format" not in call


def test_vision_uses_override_model(fake_openai):
    fake_openai.replies = [_response('{"document_type": "receipt"}')]
    result = ai_provider.analyze_document_vision(
        ["aW1n"], "a.pdf", {**CONFIG, "ai_vision_model": "vendor/vision"}
    )

    assert result.document_type == "receipt"
    (call,) = fake_openai.calls
    assert call["model"] == "vendor/vision"
    image = call["messages"][1]["content"][1]
    assert image["image_url"]["url"] == "data:image/png;base64,aW1n"


def _rejected():
    return openai.BadRequestError(
        "bad token limit",
        response=httpx.Response(400, request=httpx.Request("POST", "http://x")),
        body=None,
    )


def test_tries_other_token_limits_when_rejected(fake_openai):
    fake_openai.replies = [
        _rejected(),
        _rejected(),
        _response('{"document_type": "tax"}'),
    ]

    result = ai_provider.analyze_document("text", "a.pdf", CONFIG)
    assert result.document_type == "tax"
    limits = [
        {k: v for k, v in c.items() if k.startswith("max_")} for c in fake_openai.calls
    ]
    assert limits == list(ai_provider._NOUS_TOKEN_LIMITS)


def test_rejection_is_raised_when_no_limit_works(fake_openai):
    fake_openai.replies = [_rejected(), _rejected(), _rejected()]
    with pytest.raises(openai.BadRequestError):
        ai_provider.analyze_document("text", "a.pdf", CONFIG)


def test_unavailable_model_fails_without_retrying(fake_openai):
    # ValueError marks the job failed at once; anything else is retried
    fake_openai.replies = [
        openai.NotFoundError(
            "Couldn't find that, sorry.",
            response=httpx.Response(404, request=httpx.Request("POST", "http://x")),
            body=None,
        )
    ]
    with pytest.raises(ValueError, match="vendor/any-model.*Choose another model"):
        ai_provider.analyze_document("text", "a.pdf", CONFIG)
    assert len(fake_openai.calls) == 1


def test_empty_reply_is_a_clear_error(fake_openai):
    fake_openai.replies = [_response(None, "length")]
    with pytest.raises(RuntimeError, match="returned no text.*length"):
        ai_provider.analyze_document("text", "a.pdf", CONFIG)


def test_model_is_required(fake_openai):
    with pytest.raises(ValueError, match="AI_MODEL"):
        ai_provider.analyze_document("text", "a.pdf", {**CONFIG, "ai_model": ""})


def test_catalog_lists_only_chat_models(catalog, api):
    response = api.get("/api/admin/settings/ai/nous/models")
    assert response.status_code == 200
    assert [m["id"] for m in response.json()] == ["a/no-endpoints-field", "b/vision"]
    assert response.json()[1] == {
        "id": "b/vision",
        "name": "B/VISION",
        "context_length": None,
        "supports_vision": True,
        "input_price": 0.105,
        "output_price": 0.3,
    }


def test_catalog_failure_returns_502(monkeypatch, api):
    def fail(*args, **kwargs):
        raise httpx.ConnectError("down")

    monkeypatch.setattr(nous, "_cache", [])
    monkeypatch.setattr(nous.httpx, "get", fail)
    assert api.get("/api/admin/settings/ai/nous/models").status_code == 502


def test_connection_test(fake_openai, api):
    fake_openai.replies = [_response(None, "length")]
    response = api.post("/api/admin/settings/ai/test", json={})
    assert response.json()["success"] is True
    assert fake_openai.client_args["base_url"] == nous.NOUS_BASE_URL
    assert fake_openai.calls[0]["model"] == "vendor/any-model"


def test_connection_test_requires_model(api):
    response = api.post("/api/admin/settings/ai/test", json={"ai_model": ""})
    assert response.status_code == 400
