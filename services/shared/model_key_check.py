"""Does the key a model run would spend actually work? One cheap check per key (core 2.134).

:func:`resolve_model_keys` finds, for each model, the key a run in a given
scope would spend: resolved exactly as the run resolves it
(``judge_resolution.resolve_judge_ai_service``: the project's organization
key, the group's key, or the caller's own). :func:`check_model_keys` then
asks the provider with the platform's key validator
(``user_api_key_service.validate_api_key``), which lists the provider's
models, so no tokens are spent.

Each key ends in one state: :data:`KEY_WORKING`; :data:`KEY_NOT_WORKING`
(saved, but empty or refused by the provider: expired, revoked, malformed);
:data:`KEY_MISSING` (no key in the scope); :data:`KEY_UNCHECKED` (the check
could not reach the provider, or a custom model, whose own endpoint is never
asked).

Answers of the provider are cached in Redis for :data:`CHECK_TTL_SECONDS`
under a hash of provider and key, so the key itself is never stored and a
changed key is checked again at once. An unchecked result is never cached,
and without Redis every call checks again.

Who may spend the organization's key is a policy question this module does
not answer: callers pass ``org_billing_authorized``, a function
``(db, user_id, project_id, organization_id, model_id) -> bool``, the same
flag a run of that model would get. Without one the platform's default
resolution applies (the organization key only where the organization's own
rules allow it).

Platform imports stay inside the functions, so the module imports anywhere.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from datetime import datetime, timezone
from typing import Any, Callable, Collection, Dict, Optional

logger = logging.getLogger(__name__)

KEY_WORKING = "working"
KEY_NOT_WORKING = "not_working"
KEY_MISSING = "no_key"
KEY_UNCHECKED = "unchecked"
KEY_STATES = (KEY_WORKING, KEY_NOT_WORKING, KEY_MISSING, KEY_UNCHECKED)

#: The provider of a custom (bring-your-own) model in :func:`resolve_model_keys`.
CUSTOM_PROVIDER = "custom"

CHECK_TTL_SECONDS = 600
_CACHE_PREFIX = "benger:model_keycheck"

# Error types of the platform validator that mean the provider refused the
# key; every other failure (timeout, network, connection or API error) says
# nothing about the key.
_REFUSED_ERROR_TYPES = frozenset({"auth", "invalid_key", "invalid_format"})

BillingPolicy = Callable[[Any, str, Optional[str], Optional[str], str], bool]


def _client():
    """The Redis client (api or worker), or None. A seam for tests."""
    from redis_client import get_redis_client

    return get_redis_client()


def _cache_key(provider: str, api_key: str) -> str:
    digest = hashlib.sha256(f"{provider}\0{api_key}".encode("utf-8")).hexdigest()
    return f"{_CACHE_PREFIX}:{provider}:{digest}"


def _cache_get(key: str) -> Optional[Dict[str, Any]]:
    try:
        client = _client()
        if client is None:
            return None
        raw = client.get(key)
        if not raw:
            return None
        value = json.loads(raw)
        return value if isinstance(value, dict) else None
    except Exception:
        logger.warning("model key check: cache read failed", exc_info=True)
        return None


def _cache_set(key: str, value: Dict[str, Any]) -> None:
    try:
        client = _client()
        if client is not None:
            client.setex(key, CHECK_TTL_SECONDS, json.dumps(value))
    except Exception:
        logger.warning("model key check: cache write failed", exc_info=True)


async def _validate(api_key: str, provider: str):
    """``(is_valid, error_type)`` from the platform's key validator. A seam for tests."""
    from user_api_key_service import user_api_key_service

    is_valid, _message, error_type = await user_api_key_service.validate_api_key(
        api_key, provider
    )
    return bool(is_valid), (None if is_valid else (error_type or "unknown"))


def scope_service(
    db,
    user_id: str,
    model_id: str,
    organization_id: Optional[str],
    project_id: Optional[str],
    group_id: Optional[str] = None,
    org_billing_authorized: Optional[BillingPolicy] = None,
):
    """The AI service a run of ``model_id`` in this scope would use, or None.

    Resolved as the run resolves it
    (``judge_resolution.resolve_judge_ai_service``); ``org_billing_authorized``
    decides the organization-key flag per model (see the module docstring). A
    failing resolution counts as no key.
    """
    from judge_resolution import resolve_judge_ai_service

    try:
        authorized = (
            bool(org_billing_authorized(db, user_id, project_id, organization_id, model_id))
            if org_billing_authorized is not None
            else False
        )
        return resolve_judge_ai_service(
            db,
            user_id,
            model_id,
            organization_id=organization_id,
            org_billing_authorized=authorized,
            project_id=project_id,
            group_id=group_id,
        )
    except Exception:
        logger.warning("key check: resolution failed for %s", model_id, exc_info=True)
        return None


def service_api_key(service) -> Optional[str]:
    """The key a resolved AI service would spend, or None."""
    api_key = getattr(service, "api_key", None) if service is not None else None
    return api_key if isinstance(api_key, str) else None


def resolve_model_keys(
    user_id: str,
    organization_id: Optional[str],
    project_id: Optional[str],
    model_ids: Collection[str],
    db=None,
    group_id: Optional[str] = None,
    org_billing_authorized: Optional[BillingPolicy] = None,
) -> Dict[str, Dict[str, Any]]:
    """What a run of each of ``model_ids`` would spend in this scope:
    ``{model_id: {provider, key, custom}}``.

    A catalog model gets its provider's key (``key`` None: no key). A custom
    model (``is_official`` false) runs on its own endpoint with the
    credential the platform resolves for its row; the provider's model list
    cannot check that, so ``key`` is a marker: ``""`` when the platform
    resolved a service, None when it did not. ``group_id`` is the creation
    wizard's group before the project exists. Sync (the resolution reads
    with a sync session; without ``db`` one is opened and closed here); call
    it from a thread in async code.
    """
    own = db is None
    if own:
        from database import SessionLocal

        db = SessionLocal()
    try:
        from ai_services.provider_capabilities import get_provider_from_model
        from models import LLMModel

        out: Dict[str, Dict[str, Any]] = {}
        for model_id in model_ids:
            row = db.query(LLMModel).filter(LLMModel.id == model_id).first()
            custom = row is not None and not getattr(row, "is_official", True)
            service = scope_service(
                db,
                user_id,
                model_id,
                organization_id,
                project_id,
                group_id,
                org_billing_authorized,
            )
            if custom:
                out[model_id] = {
                    "provider": CUSTOM_PROVIDER,
                    "key": "" if service is not None else None,
                    "custom": True,
                }
            else:
                out[model_id] = {
                    "provider": get_provider_from_model(model_id),
                    "key": service_api_key(service),
                    "custom": False,
                }
        return out
    finally:
        if own:
            db.close()


async def check_key(
    provider: str,
    api_key: Optional[str],
    *,
    validate: Optional[Callable] = None,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """``{key, error_type, checked_at, cached}`` of one provider key: missing,
    empty, the cached answer, or the provider's answer now."""
    validate = validate or _validate
    stamp = (now or datetime.now(timezone.utc)).isoformat()
    entry: Dict[str, Any] = {
        "key": KEY_MISSING,
        "error_type": None,
        "checked_at": None,
        "cached": False,
    }
    if api_key is None:
        return entry
    if not api_key.strip():
        entry.update(key=KEY_NOT_WORKING, error_type="empty", checked_at=stamp)
        return entry
    cache_key = _cache_key(provider, api_key)
    hit = _cache_get(cache_key)
    if hit is not None and hit.get("key") in (KEY_WORKING, KEY_NOT_WORKING):
        entry.update(
            key=hit["key"],
            error_type=hit.get("error_type"),
            checked_at=hit.get("checked_at"),
            cached=True,
        )
        return entry
    try:
        ok, error_type = await validate(api_key, provider)
    except Exception:
        logger.warning("model key check: validation failed for %s", provider, exc_info=True)
        ok, error_type = False, "unknown"
    if ok:
        state = KEY_WORKING
    elif error_type in _REFUSED_ERROR_TYPES:
        state = KEY_NOT_WORKING
    else:
        state = KEY_UNCHECKED
    entry.update(key=state, error_type=error_type, checked_at=stamp)
    if state != KEY_UNCHECKED:
        _cache_set(cache_key, {"key": state, "error_type": error_type, "checked_at": stamp})
    return entry


async def check_model_keys(
    resolved: Dict[str, Dict[str, Any]],
    *,
    validate: Optional[Callable] = None,
    now: Optional[datetime] = None,
) -> Dict[str, Dict[str, Any]]:
    """``{model_id: {model_id, provider, key, error_type, checked_at, cached}}``
    for the keys of :func:`resolve_model_keys`. A custom model whose
    credential the platform resolved counts as :data:`KEY_UNCHECKED` (its
    endpoint is not asked), one without as :data:`KEY_MISSING`."""
    stamp = now or datetime.now(timezone.utc)

    async def one(model_id: str, info: Dict[str, Any]) -> Dict[str, Any]:
        entry: Dict[str, Any] = {"model_id": model_id, "provider": info["provider"]}
        if info.get("custom"):
            entry.update(
                key=KEY_UNCHECKED if info.get("key") is not None else KEY_MISSING,
                error_type=None,
                checked_at=None,
                cached=False,
            )
            return entry
        entry.update(
            await check_key(info["provider"], info.get("key"), validate=validate, now=stamp)
        )
        return entry

    items = list(resolved.items())
    results = await asyncio.gather(*(one(m, info) for m, info in items))
    return {m: r for (m, _), r in zip(items, results, strict=True)}
