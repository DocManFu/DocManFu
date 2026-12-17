"""Nous Portal model catalog (https://portal.nousresearch.com)."""

import time

import httpx

NOUS_BASE_URL = "https://inference-api.nousresearch.com/v1"

_CHAT_ENDPOINT = "/api/v1/chat/completions"
_CACHE_TTL = 600
_cache: list[dict] = []
_cache_time: float = 0.0


def _is_chat_model(model: dict) -> bool:
    """True for models that answer chat completions with text.

    The catalog also lists embedding and batch-only models. Some chat models
    have no ``endpoints`` field, so a missing one doesn't exclude a model.
    """
    outputs = (model.get("architecture") or {}).get("output_modalities") or []
    endpoints = model.get("endpoints")
    return "text" in outputs and (not endpoints or _CHAT_ENDPOINT in endpoints)


def _price_per_million(value: str | None) -> float | None:
    """Convert a catalog price (USD per token, as a string) to USD per 1M tokens."""
    try:
        return round(float(value) * 1_000_000, 4)
    except (TypeError, ValueError):
        return None


def list_nous_models() -> list[dict]:
    """Return the chat models Nous Portal currently offers, sorted by name.

    The catalog is public, so no API key is needed. Cached for 10 minutes.
    Raises ``httpx.HTTPError`` or ``ValueError`` if it can't be fetched.
    """
    global _cache, _cache_time

    if _cache and time.monotonic() - _cache_time < _CACHE_TTL:
        return _cache

    response = httpx.get(f"{NOUS_BASE_URL}/models", timeout=15)
    response.raise_for_status()

    models = []
    for model in response.json().get("data") or []:
        if not _is_chat_model(model):
            continue
        pricing = model.get("pricing") or {}
        inputs = (model.get("architecture") or {}).get("input_modalities") or []
        models.append(
            {
                "id": model["id"],
                "name": model.get("name") or model["id"],
                "context_length": model.get("context_length"),
                "supports_vision": "image" in inputs,
                "input_price": _price_per_million(pricing.get("prompt")),
                "output_price": _price_per_million(pricing.get("completion")),
            }
        )
    models.sort(key=lambda m: m["name"].lower())

    _cache = models
    _cache_time = time.monotonic()
    return models
