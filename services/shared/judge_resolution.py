"""Which AI service a judge (or any model run) uses for a caller (core 2.133).

Custom (bring-your-own-model) models carry ids like ``custom-<uuid>``; the
provider heuristic maps those to the pseudo-provider ``"custom"``, which
``get_ai_service_for_user`` refuses by design, because the model row is
required to build the OpenAI-compatible client. The platform's bulk
evaluation resolves judges row first
(``ml_evaluation.llm_judge_evaluator.create_llm_judge_for_user``);
:func:`resolve_judge_ai_service` is the same rule for every other caller (an
immediate grading, a generator, a key check), in the api and the workers
alike, so a custom model works everywhere or fails everywhere with the same
"no key" outcome.

Platform imports stay inside the function, so the module imports anywhere.
"""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)


def resolve_judge_ai_service(
    db,
    user_id,
    judge_model,
    organization_id=None,
    org_billing_authorized=False,
    project_id=None,
    group_id=None,
):
    """The AI service a run of ``judge_model`` on behalf of ``user_id`` uses,
    or ``None`` when no usable key exists (the contract of
    ``get_ai_service_for_user``).

    A custom row (``is_official`` false) goes through
    ``get_ai_service_for_model_row`` with the caller's per-model credential,
    falling back to the organization's shared credential. Official models,
    and ids without a row, use the provider of the id and the caller's or the
    organization's key.

    ``org_billing_authorized`` is the policy-asserted flag that lets the
    caller spend the organization's key (see
    ``shared_org_api_key_service.resolve_api_key``). ``project_id`` lets the
    organization key resolution honour group-scoped keys (a project attached
    through an organization group spends that group's key); ``group_id`` is
    the same choice before the project exists (the creation wizard), honoured
    only for a caller who may create a project there.
    """
    from ai_services import user_aware_ai_service

    org_kwargs = {
        "organization_id": organization_id,
        "org_billing_authorized": org_billing_authorized,
        "project_id": project_id,
        "group_id": group_id,
    }

    try:
        from models import LLMModel

        row = db.query(LLMModel).filter(LLMModel.id == judge_model).first()
    except Exception as e:
        logger.warning("Judge model row lookup failed for %r: %s", judge_model, e, exc_info=True)
        row = None

    if row is not None and not getattr(row, "is_official", True):
        return user_aware_ai_service.get_ai_service_for_model_row(
            db, user_id, row, **org_kwargs
        )

    from ai_services.provider_capabilities import get_provider_from_model

    provider = get_provider_from_model(judge_model)
    return user_aware_ai_service.get_ai_service_for_user(db, user_id, provider, **org_kwargs)
