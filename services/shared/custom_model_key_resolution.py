"""Unified "can this user invoke this custom model, and with which key" answer.

Single source of truth for the API lane's credential annotations and probe
fallbacks, mirroring the dispatch precedence the worker lane applies in
``user_aware_ai_service.get_ai_service_for_model_row``:

===========================  ==================================================
Route                        Conditions
===========================  ==================================================
``source="user"``            the invoking user stored a personal credential
                             (always wins)
``source="org"``             no personal credential AND a live
                             ``ModelOrganization`` share AND the user may
                             spend that org's keys (``org_key_access``: an
                             ACTIVE member, or a superadmin) AND the org provides
                             keys in the scope (``require_private_keys``
                             falsy for the org or, with a group override, for
                             the project's group / one of the user's groups)
                             AND an org shared credential exists
``source=None``              no usable key; ``can_invoke`` is then
                             ``not requires_api_key``
===========================  ==================================================

Org scoping: pass ``organization_id`` to resolve against ONE org context (the
available-models lane, where the caller supplies the org header), or
``search_user_orgs=True`` to consider every org whose keys the user may spend,
i.e. the orgs they actively belong to, or every org for a superadmin
(context-free lanes: the /test probe, response annotations). With neither, the
resolution is personal-only — matching generation without org context. When
several orgs could supply a shared key (only possible without
``organization_id``, which narrows to that one org), the lowest org id wins
so the answer is deterministic; it means "at least one usable route exists",
not billing attribution.

Callers must have already established VIEW access to the models (the routers
gate via ``require_custom_model_access`` / ``get_accessible_model_ids_async``).
"""

import logging
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from custom_model_credential_service import (
    get_credential_async,
    get_credential_model_ids_async,
)
from custom_model_org_credential_service import get_org_credential_async
from org_key_access import spendable_org_ids_async, user_may_spend_org_keys_async

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class CustomModelCredentialResolution:
    can_invoke: bool
    source: Optional[str]  # "user" | "org" | None
    organization_id: Optional[str]  # org whose shared key would be used
    api_key: Optional[str] = None  # decrypted, only when include_key=True

    @property
    def has_credential(self) -> bool:
        return self.source is not None


async def resolve_custom_model_credentials_async(
    db: AsyncSession,
    user_id: str,
    models: Sequence[Any],
    *,
    organization_id: Optional[str] = None,
    search_user_orgs: bool = False,
    project_id: Optional[str] = None,
) -> Dict[str, CustomModelCredentialResolution]:
    """Batch resolution for ``models`` (rows with ``id``/``requires_api_key``).

    ``project_id`` (with ``organization_id``) makes the who-pays scope exact:
    the project's attachment group in that org. Without it an org counts as
    paying when the org itself or any of the user's groups in it provides
    keys ("a usable route exists").

    At most 6 queries regardless of model count.
    """
    from models import (
        CustomModelOrgCredential,
        ModelOrganization,
        Organization,
        OrganizationGroup,
        OrganizationGroupMembership,
    )

    model_ids = [m.id for m in models]
    if not model_ids:
        return {}

    personal_ids = await get_credential_model_ids_async(db, user_id)

    # Candidate org routes: live share x the orgs whose keys the user may
    # spend (org_key_access: active membership, or superadmin).
    org_route_candidates: List = []
    if organization_id or search_user_orgs:
        stmt = select(
            ModelOrganization.model_id, ModelOrganization.organization_id
        ).where(ModelOrganization.model_id.in_(model_ids))
        if organization_id:
            stmt = stmt.where(ModelOrganization.organization_id == organization_id)
        shares = (await db.execute(stmt)).all()
        spendable = await spendable_org_ids_async(
            db, user_id, {oid for _, oid in shares}
        )
        org_route_candidates = [
            (mid, oid) for mid, oid in shares if str(oid) in spendable
        ]

    paying_org_ids: set = set()
    org_cred_pairs: set = set()
    candidate_org_ids = {oid for _, oid in org_route_candidates}
    if candidate_org_ids:
        # Orgs that provide keys in the scope (org_groups rule: the group's
        # override, else the org's require_private_keys, default True).
        from org_groups import (
            effective_require_private_keys,
            resolve_project_group_for_org_async,
        )

        org_rows = (
            await db.execute(
                select(Organization.id, Organization.settings).where(
                    Organization.id.in_(candidate_org_ids)
                )
            )
        ).all()
        scope_overrides: Dict[str, List] = {oid: [None] for oid, _ in org_rows}
        if project_id and organization_id:
            scope_group = await resolve_project_group_for_org_async(
                db, project_id, organization_id
            )
            if scope_group:
                override = (
                    await db.execute(
                        select(OrganizationGroup.require_private_keys).where(
                            OrganizationGroup.id == scope_group,
                            OrganizationGroup.organization_id == str(organization_id),
                        )
                    )
                ).scalar_one_or_none()
                scope_overrides[str(organization_id)] = [override]
        else:
            group_rows = (
                await db.execute(
                    select(
                        OrganizationGroup.organization_id,
                        OrganizationGroup.require_private_keys,
                    )
                    .join(
                        OrganizationGroupMembership,
                        OrganizationGroupMembership.group_id == OrganizationGroup.id,
                    )
                    .where(
                        OrganizationGroupMembership.user_id == user_id,
                        OrganizationGroup.organization_id.in_(candidate_org_ids),
                        OrganizationGroup.require_private_keys.isnot(None),
                    )
                )
            ).all()
            for oid, override in group_rows:
                scope_overrides.setdefault(oid, [None]).append(override)
        paying_org_ids = {
            oid
            for oid, settings in org_rows
            if any(
                not effective_require_private_keys(settings, override)
                for override in scope_overrides.get(oid, [None])
            )
        }
    if paying_org_ids:
        cred_rows = (
            await db.execute(
                select(
                    CustomModelOrgCredential.model_id,
                    CustomModelOrgCredential.organization_id,
                ).where(
                    CustomModelOrgCredential.model_id.in_(model_ids),
                    CustomModelOrgCredential.organization_id.in_(paying_org_ids),
                )
            )
        ).all()
        org_cred_pairs = {(mid, oid) for mid, oid in cred_rows}

    usable_orgs_by_model: Dict[str, List[str]] = {}
    for mid, oid in org_route_candidates:
        if oid in paying_org_ids and (mid, oid) in org_cred_pairs:
            usable_orgs_by_model.setdefault(mid, []).append(oid)

    resolutions: Dict[str, CustomModelCredentialResolution] = {}
    for model in models:
        if model.id in personal_ids:
            resolutions[model.id] = CustomModelCredentialResolution(
                can_invoke=True, source="user", organization_id=None
            )
        elif usable_orgs_by_model.get(model.id):
            # With an org context (organization_id) the shares were already
            # narrowed to that one org, so its key is the one used. Only
            # without context (search_user_orgs=True) can several orgs remain:
            # then the lowest org id wins, the same deterministic pick for a
            # member across their orgs as for a superadmin across every org
            # sharing the model.
            org_id = sorted(usable_orgs_by_model[model.id])[0]
            resolutions[model.id] = CustomModelCredentialResolution(
                can_invoke=True, source="org", organization_id=org_id
            )
        else:
            resolutions[model.id] = CustomModelCredentialResolution(
                can_invoke=not model.requires_api_key,
                source=None,
                organization_id=None,
            )
    return resolutions


async def resolve_custom_model_credential_async(
    db: AsyncSession,
    user_id: str,
    model: Any,
    *,
    organization_id: Optional[str] = None,
    search_user_orgs: bool = False,
    include_key: bool = False,
) -> CustomModelCredentialResolution:
    """Single-model wrapper; ``include_key=True`` additionally decrypts the
    winning lane's key (``api_key`` stays None on decrypt failure, matching
    the credential services' degradation)."""
    resolution = (
        await resolve_custom_model_credentials_async(
            db,
            user_id,
            [model],
            organization_id=organization_id,
            search_user_orgs=search_user_orgs,
        )
    )[model.id]

    if not include_key or resolution.source is None:
        return resolution

    if resolution.source == "user":
        api_key = await get_credential_async(db, user_id, model.id)
    else:
        api_key = await get_org_credential_async(
            db, resolution.organization_id, model.id
        )
    return CustomModelCredentialResolution(
        can_invoke=resolution.can_invoke,
        source=resolution.source,
        organization_id=resolution.organization_id,
        api_key=api_key,
    )


async def invokable_org_custom_model_ids_async(
    db: AsyncSession,
    user_id: str,
    organization_id: Optional[str],
    *,
    project_id: Optional[str] = None,
) -> List[str]:
    """The organisation's custom chat models ``user_id`` can run in its scope.

    A model counts when it is an active custom chat model with a live
    ``ModelOrganization`` share to ``organization_id``, the user may spend
    that organisation's keys (``org_key_access``), and the resolution above,
    scoped to that organisation and ``project_id``, says it can be invoked:
    the user's own key, the organisation's shared key, or an endpoint that
    needs none. This is the same answer the model picker gives
    (``has_credential`` / ``requires_api_key``); it does not call the
    endpoint. Without an organisation the answer is empty. Ordered by id.
    """
    from models import LLMModel, ModelOrganization

    if not organization_id:
        return []
    if not await user_may_spend_org_keys_async(db, user_id, organization_id):
        return []
    models = (
        (
            await db.execute(
                select(LLMModel)
                .join(ModelOrganization, ModelOrganization.model_id == LLMModel.id)
                .where(
                    ModelOrganization.organization_id == organization_id,
                    LLMModel.is_official.is_(False),
                    LLMModel.is_active.is_(True),
                    LLMModel.model_type == "chat",
                )
                .order_by(LLMModel.id)
            )
        )
        .scalars()
        .unique()
        .all()
    )
    resolutions = await resolve_custom_model_credentials_async(
        db, user_id, models, organization_id=organization_id, project_id=project_id
    )
    return [m.id for m in models if resolutions[m.id].can_invoke]


async def sole_invokable_org_custom_model_id_async(
    db: AsyncSession,
    user_id: str,
    organization_id: Optional[str],
    *,
    project_id: Optional[str] = None,
) -> Optional[str]:
    """The organisation's only custom model the user can run in the scope,
    or None when there is none or more than one.

    A fallback for a caller that must pick a model on the user's behalf (a
    judge when no recommended model has a working key): with exactly one
    candidate the choice is unambiguous; with several it is the user's.
    """
    ids = await invokable_org_custom_model_ids_async(
        db, user_id, organization_id, project_id=project_id
    )
    return ids[0] if len(ids) == 1 else None
