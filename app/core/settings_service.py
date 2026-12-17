"""Settings service — DB-first with in-memory cache and env var fallback."""

import logging
import time

from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.encryption import decrypt_value, encrypt_value
from app.models.app_setting import AppSetting

logger = logging.getLogger(__name__)

# 5-minute local cache, coordinated across workers via a Redis version counter
_CACHE_TTL = 300
_SETTINGS_VERSION_KEY = "docmanfu:settings:version"
_cache: dict[str, str | None] = {}
_cache_time: float = 0.0
_cache_version: str | None = None
_redis_client = None

# Keys that are encrypted in the DB
_SECRET_KEYS = {"ai_api_key"}

# Map setting keys to Settings attribute names for env var fallback
_ENV_FALLBACK = {
    "ai_provider": "AI_PROVIDER",
    "ai_api_key": "AI_API_KEY",
    "ai_model": "AI_MODEL",
    "ai_base_url": "AI_BASE_URL",
    "ai_max_text_length": "AI_MAX_TEXT_LENGTH",
    "ai_timeout": "AI_TIMEOUT",
    "ai_max_pages": "AI_MAX_PAGES",
    "ai_vision_dpi": "AI_VISION_DPI",
    "ai_vision_model": "AI_VISION_MODEL",
    "ai_embedding_provider": "AI_EMBEDDING_PROVIDER",
    "ai_embedding_model": "AI_EMBEDDING_MODEL",
}

# All AI setting keys
AI_SETTING_KEYS = list(_ENV_FALLBACK.keys())


def _get_redis():
    """Return a shared Redis client with short timeouts (best-effort)."""
    global _redis_client
    if _redis_client is None:
        import redis

        _redis_client = redis.Redis.from_url(
            settings.REDIS_URL,
            socket_connect_timeout=1,
            socket_timeout=1,
            decode_responses=True,
        )
    return _redis_client


def _get_remote_version() -> str | None:
    """Read the cross-worker settings cache version from Redis (best-effort)."""
    try:
        return _get_redis().get(_SETTINGS_VERSION_KEY)
    except Exception:
        return None


def _bump_remote_version() -> str | None:
    """Increment the cross-worker settings cache version in Redis (best-effort)."""
    try:
        return str(_get_redis().incr(_SETTINGS_VERSION_KEY))
    except Exception as exc:
        logger.warning("Failed to bump Redis settings version: %s", exc)
        return None


def clear_cache(bump_remote: bool = False):
    """Clear the settings cache (call after writes)."""
    global _cache, _cache_time, _cache_version
    _cache = {}
    _cache_time = 0.0
    if bump_remote:
        _cache_version = _bump_remote_version()
    else:
        _cache_version = None


def get_setting(db: Session, key: str) -> str | None:
    """Get a setting value: cache → DB → env var fallback."""
    global _cache, _cache_time, _cache_version

    now = time.time()
    remote_version = _get_remote_version()

    # Invalidate local cache when expired or when another worker wrote settings
    version_changed = remote_version is not None and remote_version != _cache_version
    if version_changed or (now - _cache_time >= _CACHE_TTL):
        _cache = {}
        _cache_time = now
        _cache_version = remote_version

    if key in _cache:
        return _cache[key]

    # Check DB
    row = db.query(AppSetting).filter(AppSetting.key == key).first()
    if row is not None:
        value = row.value
        if row.is_secret and value:
            value = decrypt_value(value)
        _cache[key] = value
        return value

    # Fall back to env var
    attr = _ENV_FALLBACK.get(key)
    if attr:
        return str(getattr(settings, attr, ""))

    return None


def get_setting_source(db: Session, key: str) -> str:
    """Return 'database', 'env', or 'default' for a given key."""
    row = db.query(AppSetting).filter(AppSetting.key == key).first()
    if row is not None:
        return "database"

    attr = _ENV_FALLBACK.get(key)
    if attr:
        env_value = str(getattr(settings, attr, ""))
        default_value = str(settings.model_fields[attr].default)
        if env_value != default_value:
            return "env"

    return "default"


def get_all_ai_settings(db: Session) -> dict:
    """Return all AI settings as a dict with values and sources."""
    result = {}
    for key in AI_SETTING_KEYS:
        value = get_setting(db, key)
        source = get_setting_source(db, key)

        # Mask API key
        if key == "ai_api_key" and value:
            masked = "****" + value[-4:] if len(value) > 4 else "****"
            result[key] = {"value": masked, "source": source, "is_set": True}
        else:
            result[key] = {"value": value, "source": source}

    return result


def set_ai_settings(db: Session, data: dict):
    """Write AI settings to the DB, encrypting secrets. Clears cache."""
    for key, value in data.items():
        if key not in _ENV_FALLBACK:
            continue

        is_secret = key in _SECRET_KEYS
        store_value = value

        # Don't overwrite with the masked placeholder
        if is_secret and value and value.startswith("****"):
            continue

        if is_secret and store_value:
            store_value = encrypt_value(store_value)

        row = db.query(AppSetting).filter(AppSetting.key == key).first()
        if row is None:
            row = AppSetting(key=key, value=store_value, is_secret=is_secret)
            db.add(row)
        else:
            row.value = store_value
            row.is_secret = is_secret

    db.commit()
    clear_cache(bump_remote=True)
    logger.info("AI settings updated in database")


def delete_all_ai_settings(db: Session):
    """Delete all DB-stored AI settings, reverting to env var / defaults."""
    db.query(AppSetting).filter(AppSetting.key.in_(AI_SETTING_KEYS)).delete(
        synchronize_session=False
    )
    db.commit()
    clear_cache(bump_remote=True)
    logger.info("AI settings reset to defaults")


def get_ai_config(db: Session) -> dict:
    """Return a flat dict of AI config values (for use by ai_provider)."""
    config = {}
    for key in AI_SETTING_KEYS:
        config[key] = get_setting(db, key)
    return config
