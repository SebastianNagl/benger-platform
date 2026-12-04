"""Superadmin-only endpoints for managing the LLM model catalog.

The catalog is seeded from `services/shared/seeds/llm_models.yaml` at startup,
gated by content hash. Use the reseed endpoint here to force a re-apply
without restarting the API container — useful after editing the YAML on a
running staging or prod environment.

Models can also be added at runtime, without a release, through
``/api/admin/llm-models/models`` (docs/llm-model-catalog.md). Such a model is
an official catalog row like a YAML one: it takes the same fields and
validation as a YAML entry, any user or organization provider key of its
provider pays for it, and the cost estimate, generation and judges use it
like any catalog model. Precedence with the YAML:

* the seed (startup or ``/reseed``) never overwrites or deactivates a row
  added through the API while the YAML does not list its id;
* the API refuses ids the YAML lists, and changes only rows it added (a
  YAML model is changed in the YAML);
* once a catalog PR adds the id to the YAML (``GET /export`` writes the
  entries), the next seed takes the row over and it becomes a YAML row.

Every change is recorded in ``llm_model_catalog_events``
(``GET /api/admin/llm-models/events``). An access key needs the
``admin:platform`` scope (``app/core/key_routes.py``).
"""

from __future__ import annotations

import glob
import logging
import os
import uuid
from datetime import date, datetime, timezone
from typing import Any, Dict, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from ai_services.provider_capabilities import reload_capability_caches
from auth_module.dependencies import require_superadmin
from auth_module.principal import get_principal
from database import get_async_db, get_db, initialize_llm_models
from auth_module import User
from models import LLMModel, LLMModelCatalogEvent, llm_model_display_order
from seeds.llm_models_loader import (
    CATALOG_PROVIDERS,
    ENTRY_FIELDS,
    REQUIRED_FIELDS,
    canonical_provider,
    entries_to_yaml,
    entry_errors,
    entry_from_row,
    load_catalog,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/admin/llm-models", tags=["admin", "llm-models"])

_LLM_SEED_FLAG_GLOB = "/tmp/.benger_llm_seed_*.done"

MAX_LIMIT = 200

_PROVIDER_HELP = ", ".join(sorted(CATALOG_PROVIDERS.values()))


@router.post("/reseed", response_model=Dict[str, Any])
def reseed_llm_models(
    current_user: User = Depends(require_superadmin),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Force re-apply the YAML catalog to the database.

    Useful after editing `seeds/llm_models.yaml` on a running deployment.
    Clears the per-hash flag file so the next normal startup also re-runs
    if needed. Models added through the catalog API stay as they are
    (``api_added_models`` counts them) unless the YAML now lists their id,
    in which case the YAML entry takes the row over.

    Kept sync (Tier 3.1): the body's only DB work is the sync seed routine
    ``initialize_llm_models(db)`` (a `db: Session` consumer with its own
    psycopg2 transaction semantics). There is no async twin of the seed
    path, and wrapping the whole handler in ``run_in_threadpool`` would buy
    nothing over leaving it sync. The companion ``get_catalog_version``
    endpoint takes no DB session at all, so neither needs the async lane.
    """
    catalog = load_catalog()
    rows_changed = initialize_llm_models(db)
    reload_capability_caches()
    api_added = (
        db.query(func.count(LLMModel.id)).filter(LLMModel.added_via_api.is_(True)).scalar()
    )

    # Drop any pre-existing flag files so the seed isn't accidentally skipped
    # next startup; the lifespan code will recreate the right one.
    for stale in glob.glob(_LLM_SEED_FLAG_GLOB):
        try:
            os.remove(stale)
        except OSError as e:
            logger.warning("Could not remove stale flag %s: %s", stale, e)

    logger.info(
        "Manual reseed by user %s: %d rows changed (catalog v%s)",
        current_user.id,
        rows_changed,
        catalog.content_hash[:8],
    )
    return {
        "catalog_version": catalog.content_hash[:8],
        "models_in_catalog": len(catalog.models),
        "rows_changed": rows_changed,
        "api_added_models": api_added,
        "sources": catalog.sources,
    }


@router.get("/catalog-version", response_model=Dict[str, Any])
def get_catalog_version(
    current_user: User = Depends(require_superadmin),
) -> Dict[str, Any]:
    """Return the content hash of the YAML the API is currently configured with.

    Compare against the deployed-vs-applied flag in /tmp to detect drift.
    """
    catalog = load_catalog()
    applied = sorted(
        os.path.basename(p).removeprefix(".benger_llm_seed_").removesuffix(".done")
        for p in glob.glob(_LLM_SEED_FLAG_GLOB)
    )
    return {
        "yaml_version": catalog.content_hash[:8],
        "yaml_full_hash": catalog.content_hash,
        "models_in_catalog": len(catalog.models),
        "sources": catalog.sources,
        "applied_versions": applied,
    }


# --------------------------------------------------------------------------- #
# Catalog models at runtime
# --------------------------------------------------------------------------- #

Source = Literal["yaml", "api"]


class _EntryFields(BaseModel):
    """The fields of a catalog entry, as in llm_models.yaml."""

    model_config = ConfigDict(extra="forbid", protected_namespaces=())

    name: str = Field(..., description="Display name in every model picker")
    description: Optional[str] = Field(
        None, description="One line for the picker: release, context window, notes"
    )
    provider: str = Field(
        ...,
        description=(
            f"One of {_PROVIDER_HELP} (the provider key, such as `deepinfra`, is "
            "accepted too). Calls spend the user's or organization's key of this "
            "provider, like for every catalog model."
        ),
    )
    model_type: str = Field("chat", description="`chat` for every model today")
    capabilities: List[str] = Field(
        ..., description="For example `text-generation`, `reasoning`, `multimodal`"
    )
    is_active: bool = Field(True, description="false hides the model and refuses new runs")
    input_cost_per_million: Optional[float] = Field(
        None, ge=0, description="USD per million input tokens"
    )
    output_cost_per_million: Optional[float] = Field(
        None, ge=0, description="USD per million output tokens"
    )
    default_config: Optional[Dict[str, Any]] = Field(
        None, description="As in the YAML, e.g. `reasoning_config` for a thinking control"
    )
    constraints: Optional[Dict[str, Any]] = Field(
        None,
        description=(
            "Parameter constraints as in the YAML (`temperature`, `max_tokens`, "
            "`seed.supported`, `unsupported_params`, ...); see "
            "docs/model-parameter-constraints.md"
        ),
    )
    recommended_parameters: Optional[Dict[str, Any]] = Field(
        None, description="Provider-recommended values with `provenance`, as in the YAML"
    )


class CatalogModelCreate(_EntryFields):
    id: str = Field(
        ...,
        description=(
            "The provider's API model id, sent as `model` with every call "
            "(for example `Qwen/Qwen4-35B-A3B` on DeepInfra). Must not be in use "
            "and must not start with `custom-`."
        ),
    )


class CatalogModelUpdate(BaseModel):
    """Fields to change; fields left out keep their value. ``null`` clears an
    optional field. ``is_active: false`` deactivates the model (it is never
    deleted, so results keep their model), ``true`` reactivates it."""

    model_config = ConfigDict(extra="forbid", protected_namespaces=())

    name: Optional[str] = None
    description: Optional[str] = None
    provider: Optional[str] = None
    model_type: Optional[str] = None
    capabilities: Optional[List[str]] = None
    is_active: Optional[bool] = None
    input_cost_per_million: Optional[float] = Field(None, ge=0)
    output_cost_per_million: Optional[float] = Field(None, ge=0)
    default_config: Optional[Dict[str, Any]] = None
    constraints: Optional[Dict[str, Any]] = None
    recommended_parameters: Optional[Dict[str, Any]] = None


class CatalogModelOut(CatalogModelCreate):
    model_config = ConfigDict(extra="forbid", protected_namespaces=())

    source: Source = Field(
        ...,
        description=(
            "`api`: added through this API, kept by every reseed until the YAML "
            "lists it; `yaml`: from llm_models.yaml, changed only there"
        ),
    )
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class CatalogModelList(BaseModel):
    items: List[CatalogModelOut]
    total: int


class CatalogEventOut(BaseModel):
    model_config = ConfigDict(protected_namespaces=())

    id: str
    model_id: str
    action: Literal["create", "update", "deactivate", "reactivate"]
    actor_user_id: Optional[str] = None
    actor_kind: Literal["session", "api_key"]
    key_prefix: Optional[str] = None
    changes: Dict[str, Any] = Field(
        default_factory=dict, description="`{field: {old, new}}` of the catalog fields"
    )
    created_at: Optional[datetime] = None


class CatalogEventList(BaseModel):
    items: List[CatalogEventOut]
    total: int


def _source(row: LLMModel) -> str:
    return "api" if row.added_via_api else "yaml"


def _model_out(row: LLMModel) -> Dict[str, Any]:
    out = {key: None for key in ENTRY_FIELDS}
    out.update(entry_from_row(row))
    out.update(source=_source(row), created_at=row.created_at, updated_at=row.updated_at)
    return out


def _invalid(errors: List[str]) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        detail={
            "code": "invalid_catalog_entry",
            "message": "The model is not a valid catalog entry.",
            "errors": errors,
        },
    )


def _normalized_entry(entry: Dict[str, Any]) -> Dict[str, Any]:
    """Validate a catalog entry like the YAML loader and normalize its provider
    to the YAML spelling (``deepinfra`` -> ``DeepInfra``); raises 422."""
    errors = entry_errors(entry)
    if errors:
        raise _invalid(errors)
    entry = dict(entry)
    entry["provider"] = canonical_provider(entry["provider"])
    return entry


def _columns(entry: Dict[str, Any]) -> Dict[str, Any]:
    """Column values of a catalog entry (every field, unset ones as NULL)."""
    values = {key: entry.get(key) for key in ENTRY_FIELDS}
    values["parameter_constraints"] = values.pop("constraints")
    return values


def _diff(old: Dict[str, Any], new: Dict[str, Any]) -> Dict[str, Any]:
    return {
        key: {"old": old.get(key), "new": new.get(key)}
        for key in ENTRY_FIELDS
        if old.get(key) != new.get(key)
    }


def _record_event(
    db: AsyncSession,
    request: Request,
    actor: User,
    *,
    model_id: str,
    action: str,
    changes: Dict[str, Any],
) -> None:
    """Stage one audit row; the caller commits it with the change itself."""
    principal = get_principal(request)
    is_key = principal is not None and principal.is_api_key
    db.add(
        LLMModelCatalogEvent(
            id=str(uuid.uuid4()),
            model_id=model_id,
            actor_user_id=actor.id,
            actor_kind="api_key" if is_key else "session",
            key_prefix=principal.key_prefix if is_key else None,
            action=action,
            changes=changes,
            # Wall-clock time (not the transaction's now()), so the events
            # keep their order.
            created_at=datetime.now(timezone.utc),
        )
    )


async def _row(db: AsyncSession, model_id: str) -> Optional[LLMModel]:
    return (
        await db.execute(select(LLMModel).where(LLMModel.id == model_id))
    ).scalar_one_or_none()


async def _catalog_row(db: AsyncSession, model_id: str) -> LLMModel:
    row = await _row(db, model_id)
    if row is None or not row.is_official:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "model_not_found", "message": "No catalog model with this id."},
        )
    return row


def _changed_caches() -> None:
    # This process sees the change at once; others within the runtime
    # entries' refresh interval (provider_capabilities).
    reload_capability_caches()


@router.get("/models", response_model=CatalogModelList)
async def list_catalog_models(
    source: Optional[Source] = Query(
        None, description="`api` = added through this API, `yaml` = from llm_models.yaml"
    ),
    is_active: Optional[bool] = Query(None, description="Only active or only inactive models"),
    provider: Optional[str] = Query(None, description=f"One of {_PROVIDER_HELP}"),
    _admin: User = Depends(require_superadmin),
    db: AsyncSession = Depends(get_async_db),
) -> Dict[str, Any]:
    """Every catalog model (official row) in picker order, with its source.

    ``GET /export`` writes the models added through the API as YAML.
    """
    query = select(LLMModel).where(LLMModel.is_official.is_(True))
    if source is not None:
        query = query.where(LLMModel.added_via_api.is_(source == "api"))
    if is_active is not None:
        query = query.where(LLMModel.is_active.is_(is_active))
    if provider is not None:
        spelled = canonical_provider(provider)
        if spelled is None:
            raise _invalid([f"unknown provider {provider!r}; one of {sorted(CATALOG_PROVIDERS.values())}"])
        query = query.where(func.lower(LLMModel.provider) == spelled.lower())
    rows = (await db.execute(query.order_by(*llm_model_display_order()))).scalars().all()
    return {"items": [_model_out(row) for row in rows], "total": len(rows)}


@router.post("/models", response_model=CatalogModelOut, status_code=status.HTTP_201_CREATED)
async def create_catalog_model(
    body: CatalogModelCreate,
    request: Request,
    current_user: User = Depends(require_superadmin),
    db: AsyncSession = Depends(get_async_db),
) -> Dict[str, Any]:
    """Add a model to the catalog without a release.

    The body is a catalog entry exactly as in llm_models.yaml and is
    validated the same way. The model is official at once: it lists in every
    picker, the cost estimate prices it, and generation, judges and
    grading sheets call it with the user's or organization's key of its
    provider. Reseeds keep it until the YAML lists the id (``GET /export``
    writes the entry for that catalog PR); the YAML entry then takes over.

    ``409 model_exists`` when the id is in use (``source`` says by what), and
    ``409 model_in_yaml_catalog`` when the YAML lists it but the seed has not
    run yet.
    """
    entry = _normalized_entry(body.model_dump())
    model_id = entry["id"]

    existing = await _row(db, model_id)
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "model_exists",
                "message": "A model with this id exists already.",
                "source": _source(existing) if existing.is_official else "custom",
            },
        )
    catalog = await run_in_threadpool(load_catalog)
    if any(m["id"] == model_id for m in catalog.models):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "model_in_yaml_catalog",
                "message": "llm_models.yaml lists this id; reseed to apply it.",
            },
        )

    row = LLMModel(
        id=model_id,
        is_official=True,
        added_via_api=True,
        **{k: v for k, v in _columns(entry).items() if k != "id"},
    )
    db.add(row)
    _record_event(
        db,
        request,
        current_user,
        model_id=model_id,
        action="create",
        changes=_diff({}, entry),
    )
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": "model_exists", "message": "A model with this id exists already."},
        ) from None
    await db.refresh(row)
    _changed_caches()
    logger.info(
        "Catalog model %s (%s) added via the API by user %s",
        model_id,
        entry["provider"],
        current_user.id,
    )
    return _model_out(row)


@router.get("/export", response_class=PlainTextResponse)
async def export_api_added_models(
    model_id: Optional[List[str]] = Query(
        None, description="Only these models (repeat the parameter); default: all"
    ),
    _admin: User = Depends(require_superadmin),
    db: AsyncSession = Depends(get_async_db),
) -> PlainTextResponse:
    """The models added through the API as llm_models.yaml entries.

    Paste each entry at its place in its provider's block of
    ``services/shared/seeds/llm_models.yaml`` in the next catalog PR; after
    that release the seed takes the rows over. Inactive models are included
    (their ``is_active: false`` keeps price data for cost reports).
    """
    query = select(LLMModel).where(
        LLMModel.is_official.is_(True), LLMModel.added_via_api.is_(True)
    )
    if model_id:
        query = query.where(LLMModel.id.in_(model_id))
    rows = (await db.execute(query.order_by(*llm_model_display_order()))).scalars().all()
    header = (
        f"# Catalog models added through the admin API, exported {date.today().isoformat()}.\n"
        "# Paste each entry at its place in its provider's block of\n"
        "# services/shared/seeds/llm_models.yaml (newest and most capable first).\n"
    )
    body = entries_to_yaml([entry_from_row(row) for row in rows]) if rows else "models: []\n"
    return PlainTextResponse(header + body, media_type="application/yaml")


@router.get("/events", response_model=CatalogEventList)
async def list_catalog_events(
    model_id: Optional[str] = Query(None, description="Only the events of this model"),
    limit: int = Query(50, ge=1, le=MAX_LIMIT),
    offset: int = Query(0, ge=0),
    _admin: User = Depends(require_superadmin),
    db: AsyncSession = Depends(get_async_db),
) -> Dict[str, Any]:
    """Audit trail of the catalog API, newest first: who added, changed,
    deactivated or reactivated which model, through a session or a key."""
    conditions = [LLMModelCatalogEvent.model_id == model_id] if model_id else []
    total = (
        await db.execute(select(func.count(LLMModelCatalogEvent.id)).where(*conditions))
    ).scalar_one()
    rows = (
        await db.execute(
            select(LLMModelCatalogEvent)
            .where(*conditions)
            .order_by(LLMModelCatalogEvent.created_at.desc(), LLMModelCatalogEvent.id.desc())
            .limit(limit)
            .offset(offset)
        )
    ).scalars().all()
    items = [
        {
            "id": e.id,
            "model_id": e.model_id,
            "action": e.action,
            "actor_user_id": e.actor_user_id,
            "actor_kind": e.actor_kind,
            "key_prefix": e.key_prefix,
            "changes": e.changes or {},
            "created_at": e.created_at,
        }
        for e in rows
    ]
    return {"items": items, "total": total}


@router.get("/models/{model_id:path}", response_model=CatalogModelOut)
async def get_catalog_model(
    model_id: str,
    _admin: User = Depends(require_superadmin),
    db: AsyncSession = Depends(get_async_db),
) -> Dict[str, Any]:
    """One catalog model with its source. Ids may contain slashes
    (``Qwen/Qwen4-Max``)."""
    return _model_out(await _catalog_row(db, model_id))


@router.patch("/models/{model_id:path}", response_model=CatalogModelOut)
async def update_catalog_model(
    model_id: str,
    body: CatalogModelUpdate,
    request: Request,
    current_user: User = Depends(require_superadmin),
    db: AsyncSession = Depends(get_async_db),
) -> Dict[str, Any]:
    """Change, deactivate (``{"is_active": false}``) or reactivate a model
    added through the API. The result is validated like a YAML entry.

    ``409 catalog_model_managed_by_yaml`` for a model from llm_models.yaml:
    change it there (the next seed would undo a change made here).
    """
    row = await _catalog_row(db, model_id)
    if not row.added_via_api:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "catalog_model_managed_by_yaml",
                "message": (
                    "This model comes from llm_models.yaml; change it there "
                    "(a change here would be undone by the next seed)."
                ),
            },
        )
    old = entry_from_row(row)
    entry = dict(old)
    for key in body.model_fields_set:
        entry[key] = getattr(body, key)
    # Required fields stay even when null, so the validation names them.
    entry = {k: v for k, v in entry.items() if v is not None or k in REQUIRED_FIELDS}
    entry = _normalized_entry(entry)
    changes = _diff(old, entry)
    if not changes:
        return _model_out(row)

    for column, value in _columns(entry).items():
        if column != "id":
            setattr(row, column, value)
    if "is_active" in changes:
        action = "reactivate" if entry["is_active"] else "deactivate"
    else:
        action = "update"
    _record_event(
        db, request, current_user, model_id=model_id, action=action, changes=changes
    )
    await db.commit()
    await db.refresh(row)
    _changed_caches()
    logger.info(
        "Catalog model %s %s via the API by user %s (%s)",
        model_id,
        action,
        current_user.id,
        ", ".join(sorted(changes)),
    )
    return _model_out(row)
