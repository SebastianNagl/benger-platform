"""
Evaluation configuration management endpoints.
"""

import logging
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

import extensions
from app.core.authorization import Permission, auth_service
from auth_module import User, require_user
from case_facts import FACTS_FIELD_PARAM
from database import get_async_db, get_db
from grade_scale_history import GRADE_SCALE_KEY, apply_grade_scale_write
from live_grading_mode import apply_live_grading_mode_write
from feature_flags.deps import flag_on_sync
from feature_flags.registry import VARIANT_EXPERIMENTS
from services.analysis_plans import (
    ANALYSIS_PLANS_KEY,
    apply_analysis_plans_write,
    validate_analysis_plans,
    without_analysis_plans,
)
from services.eval_subject_pools import count_eval_subject_pools
from services.evaluation.config import (
    HISTORICAL_METRICS,
    derive_evaluation_configs_from_selected_methods,
    metric_flag_on,
)
from services.evaluation.config import update_project_evaluation_config as generate_evaluation_config
from services.label_config.project_expansion import (
    expanded_project_label_config_async,
    repeater_item_counts_async,
)
from services.grade_scale_recompute import grade_scale_drift, recompute_grade_scale
from project_models import Project
from rubric_structure import (
    GRADE_SCALE_ORIGIN_KEY,
    SHEET_DEFAULT_MARKER_KEY,
)
from routers.evaluations.helpers import extract_metric_name
from services.project_access import check_project_accessible_async
from label_config_repeater import has_repeater
from metric_filters import historical_metric_message, is_reference_free
from task_rubric_resolution import (
    RUBRIC_JUDGE_METRIC,
    USE_TASK_RUBRIC_PARAM,
    metric_reads_task_sheet,
)
from task_rubric_service import (
    remirror_project_rubrics_sync,
    rubric_mirrors_changed,
    sheet_default_grade_scale_sync,
)
from utils.json_merge import deep_merge_dicts

logger = logging.getLogger(__name__)


def _has_config(project: Project) -> bool:
    """Whether the project stores a config beyond the server-owned marker a
    new project is created with (``SHEET_DEFAULT_MARKER_KEY``)."""
    config = project.evaluation_config
    return isinstance(config, dict) and any(k != SHEET_DEFAULT_MARKER_KEY for k in config)


def _stored_config_version(project: Project):
    return (
        project.evaluation_config.get("label_config_version")
        if _has_config(project)
        else None
    )


def _needs_version_stamp(project: Project, force_regenerate: bool) -> bool:
    """Old config predates version tracking — stamp it without regenerating."""
    return bool(
        _has_config(project)
        and not force_regenerate
        and _stored_config_version(project) is None
        and project.label_config_version
    )


REPEATER_ITEM_COUNTS_KEY = "repeater_item_counts"


def _needs_regeneration(
    project: Project,
    force_regenerate: bool,
    repeater_item_counts: Optional[Dict[str, int]] = None,
) -> bool:
    """Config missing, regeneration forced, label config actually changed, or
    (for a <Repeater> config) the tasks' item counts its indexed fields were
    expanded to changed."""
    stored_version = _stored_config_version(project)
    return bool(
        not _has_config(project)
        or force_regenerate
        or (
            project.label_config_version
            and stored_version is not None
            and stored_version != project.label_config_version
        )
        or (
            repeater_item_counts is not None
            and project.evaluation_config.get(REPEATER_ITEM_COUNTS_KEY) != repeater_item_counts
        )
    )


def _needs_lazy_migration(project: Project) -> bool:
    """Legacy per-field config without the newer evaluation_configs list."""
    config = project.evaluation_config
    return bool(config and config.get("selected_methods") and not config.get("evaluation_configs"))


# The extended overlay still imports the private spelling from this module
# (tests/contracts/overlay_imports.json); the function lives in
# services/evaluation/config.py.
_derive_evaluation_configs_from_selected_methods = derive_evaluation_configs_from_selected_methods


router = APIRouter()


# ============= LLM Judge Field Types Models =============


class FieldTypeInfo(BaseModel):
    """Field type information with LLM judge criteria recommendations."""

    type: str  # Answer type: span_selection, choices, text, rating, numeric
    tag: str  # Label Studio tag: Labels, Choices, TextArea, Rating, Number
    recommended_criteria: List[str]  # LLM judge criteria for this type


class FieldTypesResponse(BaseModel):
    """Response model for field types endpoint."""

    project_id: str
    field_types: Dict[str, FieldTypeInfo]


# ============= Endpoints =============


@router.get("/projects/{project_id}/evaluation-config")
async def get_project_evaluation_config(
    project_id: str,
    force_regenerate: bool = False,
    current_user: User = Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """
    Get evaluation configuration for a project.

    Users can view evaluation config if they are superadmin or member of org assigned to project.

    If no configuration exists, it will be generated based on the project's label_config.
    """
    try:
        # Verify project exists and user has access
        result = await db.execute(select(Project).where(Project.id == project_id))
        project = result.scalar_one_or_none()
        if not project:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Project '{project_id}' not found",
            )

        # Check if user can view this project's evaluation config
        if not await auth_service.check_project_access_async(
            current_user, project, Permission.PROJECT_VIEW, db
        ):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You don't have permission to view evaluation config for this project",
            )

        # A <Repeater> config's fields follow the tasks' item counts.
        repeater_item_counts = (
            await repeater_item_counts_async(db, project_id, project.label_config)
            if has_repeater(project.label_config)
            else None
        )

        # This GET has three derivation-write paths (version stamp,
        # regeneration, lazy migration). The hot read path stays lock-free;
        # when any write may be needed, the row is re-read FOR UPDATE and the
        # conditions re-checked on the refreshed state, so these writes can't
        # clobber a concurrent config PUT/PATCH (issue #291).
        if (
            _needs_version_stamp(project, force_regenerate)
            or _needs_regeneration(project, force_regenerate, repeater_item_counts)
            or _needs_lazy_migration(project)
        ):
            locked = await db.execute(
                select(Project)
                .where(Project.id == project_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            project = locked.scalar_one()

        from sqlalchemy.orm.attributes import flag_modified

        # If old config has no label_config_version, stamp it without regenerating
        # This preserves user selections from configs created before version tracking
        if _needs_version_stamp(project, force_regenerate):
            project.evaluation_config["label_config_version"] = project.label_config_version
            flag_modified(project, "evaluation_config")
            await db.commit()

        if _needs_regeneration(project, force_regenerate, repeater_item_counts):
            # Generate config based on label_config or return empty structure
            if project.label_config:
                # Preserve existing selected methods if regenerating
                existing_config = (
                    project.evaluation_config
                    if (force_regenerate or project.evaluation_config)
                    else None
                )
                # A <Repeater> lists its indexed fields (risk_0, risk_1, ...)
                label_config_for_fields, item_counts = await expanded_project_label_config_async(
                    db, project_id, project.label_config
                )
                regenerated = generate_evaluation_config(
                    project_id=project_id,
                    label_config=label_config_for_fields,
                    existing_config=existing_config,
                    label_config_version=project.label_config_version,
                )
                if has_repeater(project.label_config):
                    regenerated[REPEATER_ITEM_COUNTS_KEY] = item_counts
                else:
                    regenerated.pop(REPEATER_ITEM_COUNTS_KEY, None)
                project.evaluation_config = regenerated
                await db.commit()
            else:
                # Return empty config structure if no label_config
                return {
                    "detected_answer_types": [],
                    "available_methods": {},
                    "selected_methods": {},
                    "last_updated": None,
                }

        # Lazy migration: derive evaluation_configs from selected_methods
        # for legacy projects that only have the older per-field config format
        config = project.evaluation_config
        if _needs_lazy_migration(project):
            derived = derive_evaluation_configs_from_selected_methods(config["selected_methods"])
            if derived:
                config["evaluation_configs"] = derived
                flag_modified(project, "evaluation_config")
                await db.commit()

        return config

    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to fetch evaluation config: {str(e)}",
        )


def _config_label(cfg: dict) -> str:
    """A human-readable name for an evaluation config in an error message."""
    return str(cfg.get("display_name") or cfg.get("id") or cfg.get("metric") or "evaluation")


def _validate_config_fields(cfg: dict) -> None:
    """Reject a config whose prediction fields can never match anything.

    Shape only, never project data. Configs are legitimately saved into
    projects that have no annotations or generations yet - the creation
    wizard, the Bewertungsbogen setup and exam creation all do it - so
    "matches nothing today" is not a save-time error. What IS an error is a
    selector that cannot match under ANY data: a missing or empty list, a
    blank entry, a typo'd bulk selector or role prefix. Such configs used to
    save happily and then grade nothing, silently.

    Empty ``reference_fields`` are deliberately NOT rejected here. Live
    projects carry them (40 entries across three projects on 2026-09-14, none
    of which has ever produced a result) and the page that edits a project's
    evaluations posts the whole list, so a 422 would block every unrelated
    save on those projects. They surface as warnings instead, see
    ``collect_evaluation_config_warnings``.

    ``korrektur_*`` metrics are a person filling a form and are never
    dispatched; they legitimately carry empty lists.
    """
    import re

    from eval_field_classification import (
        BULK_SELECTORS,
        ROLE_PREFIXES,
        classify_pred_fields,
    )

    metric = cfg.get("metric") or ""
    if isinstance(metric, str) and metric.startswith("korrektur_"):
        return
    label = _config_label(cfg)
    where = f"evaluation '{label}' ({metric})"
    example = "e.g. 'human:loesung' for a submitted answer or '__all_model__' for model generations"

    pred = cfg.get("prediction_fields")
    if pred is None:
        raise HTTPException(
            status_code=422,
            detail=f"{where}: prediction_fields is missing, so it can never grade anything. Choose a field, {example}.",
        )
    if not isinstance(pred, list):
        raise HTTPException(
            status_code=422,
            detail=f"{where}: prediction_fields must be a list of field selectors, got {type(pred).__name__}.",
        )
    if not pred:
        raise HTTPException(
            status_code=422,
            detail=f"{where}: prediction_fields is empty, so it can never grade anything. Choose a field, {example}.",
        )

    known_roles = tuple(prefix.rstrip(":") for prefix in ROLE_PREFIXES)
    for selector in pred:
        if not isinstance(selector, str) or not selector.strip():
            raise HTTPException(
                status_code=422,
                detail=f"{where}: prediction_fields contains an empty selector. Every entry must name a field, {example}.",
            )
        # Scoped to the `__all…__` family on purpose: that is where the typos
        # live (`__all_annotations__`, `__all_models__`). Other dunder names
        # such as `__response__` are internal selectors the UI already knows.
        if re.fullmatch(r"__all\w*__", selector) and selector not in BULK_SELECTORS:
            valid = " and ".join(repr(s) for s in BULK_SELECTORS)
            raise HTTPException(
                status_code=422,
                detail=f"{where}: unknown bulk selector {selector!r}. The only bulk selectors are {valid}.",
            )
        role = re.match(r"^([A-Za-z][A-Za-z0-9_]*):", selector)
        if role and role.group(1) not in known_roles:
            raise HTTPException(
                status_code=422,
                detail=(
                    f"{where}: unknown role prefix '{role.group(1)}:' in {selector!r}. "
                    f"Use 'human:<field>' for a submitted answer or 'model:<field>' for a generation."
                ),
            )

    ref = cfg.get("reference_fields")
    if ref is not None and not isinstance(ref, list):
        raise HTTPException(
            status_code=422,
            detail=f"{where}: reference_fields must be a list of field names, got {type(ref).__name__}.",
        )

    # Pins the ClassifierRule contract at the API boundary: every selector
    # lands on exactly one side. A future per-metric rule that breaks this
    # fails here, at save, instead of by silently grading nothing.
    human, llm = classify_pred_fields(metric, pred)
    if sorted(human + llm) != sorted(pred) or set(human) & set(llm):
        raise HTTPException(
            status_code=422,
            detail=(
                f"{where}: prediction_fields {pred!r} do not resolve cleanly to the human or the "
                f"model side. This is a defect in a field-classification rule, not a user error."
            ),
        )


def collect_evaluation_config_warnings(eval_configs_list) -> list:
    """Problems worth telling the user at save time that must not block it.

    Currently one: an enabled, dispatchable config with no reference field.
    Every grading of a metric that is not reference-free is a (prediction,
    reference) pair, so such a config grades nothing; see
    ``_validate_config_fields`` for why it cannot be a 422.
    """
    warnings: list = []
    if not isinstance(eval_configs_list, list):
        return warnings
    for cfg in eval_configs_list:
        if not isinstance(cfg, dict) or cfg.get("enabled") is False:
            continue
        metric = cfg.get("metric") or ""
        if isinstance(metric, str) and (
            metric.startswith("korrektur_")
            or (is_reference_free(metric) and metric_flag_on(metric))
        ):
            continue
        ref = cfg.get("reference_fields")
        if isinstance(ref, list) and ref:
            continue
        warnings.append(
            {
                "config_id": cfg.get("id"),
                "metric": metric,
                "code": "no_reference_fields",
                "message": (
                    f"evaluation '{_config_label(cfg)}' ({metric}) has no reference field, "
                    f"so it will grade nothing. Choose one, e.g. 'task.musterloesung'."
                ),
            }
        )
    return warnings


def collect_evaluation_config_data_warnings(db: Session, project_id: str, eval_configs_list) -> list:
    """Configs whose prediction side has nothing to grade in this project.

    Data-dependent, so a warning and never a 422: configs are legitimately
    saved into projects before their data exists, and an empty project is not
    warned about at all. It fires only when the project HAS subjects but none
    on the side a config reads, which is the signature of a config pointed at
    the wrong role. An exam's Bewertungsbogen judge set to '__all_model__'
    grades nothing, because an exam has submitted answers and no model
    generations. The run itself fails with the same diagnosis; this says it
    before anyone starts one.

    Sides come from ``classify_pred_fields``, exactly as the worker decides
    them, and the pools from ``count_eval_subject_pools``, the same counts the
    cost preview multiplies.
    """
    from eval_field_classification import classify_pred_fields

    if not isinstance(eval_configs_list, list):
        return []
    candidates = []
    for cfg in eval_configs_list:
        if not isinstance(cfg, dict) or cfg.get("enabled") is False:
            continue
        metric = cfg.get("metric") or ""
        if not isinstance(metric, str) or metric.startswith("korrektur_"):
            continue
        pred = cfg.get("prediction_fields")
        if not isinstance(pred, list) or not pred:
            continue
        human, llm = classify_pred_fields(metric, pred)
        candidates.append((cfg, metric, human, llm))
    if not candidates:
        return []

    generations, annotations = count_eval_subject_pools(db, project_id)
    if generations == 0 and annotations == 0:
        return []

    warnings: list = []
    for cfg, metric, human, llm in candidates:
        if (llm and generations > 0) or (human and annotations > 0):
            continue
        where = f"evaluation '{_config_label(cfg)}' ({metric})"
        if llm:
            side = "model"
            fields = list(llm)
            selectors = ", ".join(repr(s) for s in llm)
            message = (
                f"{where} grades model generations ({selectors}), but this project has none. "
                f"It has {annotations} submitted answer(s). To grade those, choose a human field, "
                f"e.g. 'human:loesung' or '__all_human__'."
            )
        else:
            side = "human"
            fields = list(human)
            selectors = ", ".join(repr(s) for s in human)
            message = (
                f"{where} grades submitted answers ({selectors}), but this project has none. "
                f"It has {generations} model generation(s). To grade those, choose a model field, "
                f"e.g. '__all_model__'."
            )
        warnings.append(
            {
                "config_id": cfg.get("id"),
                "metric": metric,
                "code": "no_matching_subjects",
                "side": side,
                "generations": generations,
                "annotations": annotations,
                # The fields read on that side, so a client can phrase the
                # warning in its own language instead of showing `message`.
                "selectors": fields,
                "message": message,
            }
        )
    return warnings


# Tasks a save checks for judges that would grade without the case facts.
FACTS_WARNING_SAMPLE_SIZE = 20


def collect_evaluation_config_facts_warnings(db: Session, project, eval_configs_list) -> list:
    """LLM judges that would grade without the case facts.

    A judge that shows the facts (``case_facts.judge_uses_facts``) but finds
    none for a task that carries a facts-like field (``fall``, ``angabe``,
    ...) grades blind: ZJS Fälle kept its facts under ``Aufgabe`` and every
    Falllösung prompt said "(Kein Sachverhalt angegeben)". Checked on the
    first tasks of the project with the same resolution the worker uses (the
    config's facts field, the generation prompt's fields, the fallback
    keys). Data-dependent, so a warning like
    :func:`collect_evaluation_config_data_warnings`, never a 422; the run
    counts the gradings it still builds without facts.
    """
    from case_facts import (
        configured_facts_field,
        judge_uses_facts,
        missing_facts_fields,
        prompt_facts_paths,
    )
    from project_models import Task

    if not isinstance(eval_configs_list, list):
        return []
    judges = [
        cfg
        for cfg in eval_configs_list
        if isinstance(cfg, dict) and cfg.get("enabled") is not False and judge_uses_facts(cfg)
    ]
    if not judges:
        return []
    tasks = (
        db.query(Task)
        .filter(Task.project_id == project.id)
        .order_by(Task.inner_id)
        .limit(FACTS_WARNING_SAMPLE_SIZE)
        .all()
    )
    task_data = [t.data for t in tasks if isinstance(t.data, dict)]
    if not task_data:
        return []
    prompt_paths = prompt_facts_paths(project.generation_config)

    warnings: list = []
    for cfg in judges:
        blind = [missing_facts_fields(data, cfg, prompt_paths) for data in task_data]
        fields = sorted({field for found in blind for field in found})
        without = sum(1 for found in blind if found)
        if not without:
            continue
        facts_field = configured_facts_field(cfg.get("metric_parameters"))
        metric = cfg.get("metric") or ""
        warnings.append(
            {
                "config_id": cfg.get("id"),
                "metric": metric,
                "code": "judge_without_facts",
                "tasks_checked": len(task_data),
                "tasks_without_facts": without,
                "facts_field": facts_field,
                # The task fields that look like the facts, for the client's
                # own phrasing of the warning.
                "selectors": fields,
                "message": (
                    f"evaluation '{_config_label(cfg)}' ({metric}): the judge would see no "
                    f"case facts for {without} of {len(task_data)} checked tasks, although "
                    f"they have {', '.join(fields)}. Choose the facts field in the "
                    f"evaluation's reference step (metric_parameters.{FACTS_FIELD_PARAM})."
                ),
            }
        )
    return warnings


def _validate_text_pattern_parameters(mp: dict) -> None:
    from analysis.text_patterns import PatternSetError, normalize_pattern_set

    try:
        normalized = normalize_pattern_set(mp.get("pattern_set"), "/metric_parameters/pattern_set")
    except PatternSetError as exc:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "invalid_pattern_set",
                "message": "text_pattern needs a valid metric_parameters.pattern_set",
                "errors": exc.errors,
            },
        )
    code = mp.get("code")
    if code not in normalized["codes"]:
        raise HTTPException(
            status_code=422,
            detail=(
                "text_pattern needs metric_parameters.code naming a code of the pattern set "
                f"(one of {', '.join(sorted(normalized['codes']))})"
            ),
        )


def reject_historical_metric(metric: Any) -> None:
    """422 for a metric that only labels historical results
    (``metric_filters.HISTORICAL_METRICS``: the word-level mover distance
    and BERTScore or Semantic Similarity computed on lowercased text): it is
    never computed again, so no config may select it; saved selections name
    the metric each label stands for (migrations 183 and 184)."""
    if isinstance(metric, str) and metric in HISTORICAL_METRICS:
        raise HTTPException(
            status_code=422,
            detail=historical_metric_message(metric),
        )


def validate_evaluation_config_entries(eval_configs_list) -> None:
    """Per-entry validation of ``evaluation_configs`` (raises HTTPException 422).

    The single source of truth for what a valid entry looks like — used by
    the eval-config PUT below, and importable by extension code that writes
    eval configs through other paths (e.g. the Bewertungsbogen setup) so
    their tests can pin that written configs stay PUT-able.
    """
    if not isinstance(eval_configs_list, list):
        return
    for cfg in eval_configs_list:
        if not isinstance(cfg, dict):
            continue
        reject_historical_metric(cfg.get("metric"))
        # Field shape first: a config that can never match must not save,
        # whatever its metric parameters look like.
        _validate_config_fields(cfg)
        mp = cfg.get("metric_parameters")
        if not isinstance(mp, dict):
            continue
        # metric_parameters.judges shape: list of
        # {judge_model_id: str, runs: int (1..25)}.
        judges = mp.get("judges")
        if judges is not None:
            if not isinstance(judges, list) or not judges:
                raise HTTPException(
                    status_code=422,
                    detail="metric_parameters.judges must be a non-empty list",
                )
            for j in judges:
                if not isinstance(j, dict):
                    raise HTTPException(
                        status_code=422,
                        detail="each judges entry must be {judge_model_id: str, runs: int}",
                    )
                if not isinstance(j.get("judge_model_id"), str) or not j["judge_model_id"]:
                    raise HTTPException(
                        status_code=422,
                        detail="judges[].judge_model_id must be a non-empty string",
                    )
                runs = j.get("runs", 1)
                if not isinstance(runs, int) or runs < 1 or runs > 25:
                    raise HTTPException(
                        status_code=422,
                        detail="judges[].runs must be an integer between 1 and 25",
                    )

        # use_task_rubric makes a registered sheet judge metric grade along
        # the task's sheet (task_rubric_resolution.is_rubric_judge); on any
        # other metric the config would be held for a sheet it never reads.
        metric = cfg.get("metric")
        if (
            mp.get(USE_TASK_RUBRIC_PARAM) is True
            and metric != RUBRIC_JUDGE_METRIC
            and not (isinstance(metric, str) and metric_reads_task_sheet(metric))
        ):
            raise HTTPException(
                status_code=422,
                detail=(
                    f"metric_parameters.{USE_TASK_RUBRIC_PARAM} is only valid for "
                    f"{RUBRIC_JUDGE_METRIC} or a registered sheet judge metric; "
                    f"got {metric!r}"
                ),
            )

        # A text pattern code needs a valid pattern set and one of its codes
        # (services/shared/analysis/text_patterns.py); without them every
        # cell would record an error instead of a code.
        # Only while variant_experiments is on for the caller (core 2.75):
        # off, the config is stored as before and never runs.
        if cfg.get("metric") == "text_pattern" and metric_flag_on("text_pattern"):
            _validate_text_pattern_parameters(mp)

        # Phase 7 consolidation guard: Falllösung's prompt template
        # hardcodes a 0–100 raw rubric (10 dimensions summing to 100).
        # If a config sets score_scale to anything else, the worker's
        # score-scale ladder produces nonsense (e.g. score_scale="1-5"
        # would compute (75 - 1) / 4 = 18.5 from a 75/100 raw score).
        # Reject at config-save time so the misconfiguration fails
        # loud here instead of silently mis-grading every cell at
        # eval time.
        if cfg.get("metric") == "llm_judge_falloesung":
            score_scale = mp.get("score_scale")
            if score_scale is not None and score_scale != "0-100":
                raise HTTPException(
                    status_code=422,
                    detail=(
                        "llm_judge_falloesung requires "
                        "metric_parameters.score_scale='0-100' "
                        "(falloesung's prompt is a fixed 0–100 "
                        f"rubric); got {score_scale!r}"
                    ),
                )

        # llm_judge_rubric grades against per-task Bewertungsbogen
        # rows. The grading prompt template must exist because
        # multi-dim mode fails without one (the wizard editor and the
        # extended setup endpoint write a default; API callers must
        # supply their own). The generator model + prompt reference are
        # OPTIONAL: uploaded / hand-written rubrics need no generator
        # (the generate-missing-rubrics flow simply has nothing to run),
        # but when a key is set it must be a non-empty string.
        if cfg.get("metric") == "llm_judge_rubric":
            template = mp.get("custom_prompt_template")
            if not isinstance(template, str) or not template.strip():
                raise HTTPException(
                    status_code=422,
                    detail=(
                        "llm_judge_rubric requires metric_parameters."
                        "custom_prompt_template (the grading prompt template) "
                        "as a non-empty string"
                    ),
                )
            for key, label in (
                ("rubric_generator_model_id", "the rubric-generator model id"),
                ("rubric_prompt_key", "the generation_config.prompt_structures key"),
            ):
                if key not in mp or mp[key] is None:
                    continue
                value = mp[key]
                if not isinstance(value, str) or not value.strip():
                    raise HTTPException(
                        status_code=422,
                        detail=(
                            f"llm_judge_rubric: metric_parameters.{key} "
                            f"({label}) must be a non-empty string when set"
                        ),
                    )
            if mp.get("custom_criteria"):
                raise HTTPException(
                    status_code=422,
                    detail=(
                        "llm_judge_rubric resolves its criteria from the "
                        "task's Bewertungsbogen; metric_parameters."
                        "custom_criteria must be empty (use llm_judge_custom "
                        "for config-level criteria)"
                    ),
                )


def validate_eval_config_grade_scale(config) -> None:
    """Contract-check ``evaluation_config.grade_scale`` (raises 422).

    The exam-level Notenschlüssel: 18 non-decreasing
    thresholds for Notenpunkte 1..18, a rounding rule, a pass grade and an
    optional preset name. ``unit: "percent"`` thresholds are a share of
    whatever the graded sheet totals, so no point total is known (or needed)
    here; an absolute ``unit: "BE"`` key is only checked for shape.

    Called by :func:`validate_evaluation_config_write` on the MERGED
    document (the key as it will be stored) whenever the body carries the
    key. An explicit ``null`` clears the key and is accepted.
    """
    if not isinstance(config, dict) or config.get("grade_scale") is None:
        return
    from rubric_structure import validate_grade_scale

    problems = list(validate_grade_scale(config["grade_scale"]) or [])
    if problems:
        raise HTTPException(
            status_code=422,
            detail="Invalid Notenschlüssel: " + "; ".join(problems),
        )


def merge_evaluation_config(stored_config: Any, body: Any) -> Dict[str, Any]:
    """The ``evaluation_config`` document a write of ``body`` produces.

    Deep-merge (issue #289): nested dicts merge recursively, lists are
    replaced wholesale, explicit nulls delete keys. One exception: the
    Notenschlüssel (``grade_scale``) is one unit. Its thresholds only mean
    something together with its ``unit`` and ``preset``, so a key in the body
    REPLACES the stored one as a whole and ``null`` deletes it. Merged field
    by field, a valid body and a valid stored key could combine into an
    invalid one (absolute thresholds merged into a stored percent key). Every
    caller sends the full key: the extended Notenschlüssel card and the
    wizard's post-create hook (``saveProjectGradeScale``). The marker
    ``rubric_structure.SHEET_DEFAULT_MARKER_KEY`` is server-owned: the stored
    one is kept and a body's is ignored. A key in the body is somebody's
    choice, never the platform default, so its ``origin`` is dropped
    (``rubric_structure.grade_scale_is_default``).

    Shared by both writers of the document, the eval-config PUT and
    ``PATCH /projects/{id}``. Returns a new dict; neither input is mutated.
    A top-level null never ends up stored: ``deep_merge_dicts`` copies the
    body as is when the stored document is empty, nulls included, so they
    are dropped here too.
    """
    stored = stored_config if isinstance(stored_config, dict) else {}
    patch = body if isinstance(body, dict) else {}
    merged = deep_merge_dicts(stored, patch)
    for key, value in patch.items():
        if value is None:
            merged.pop(key, None)
    if patch.get(GRADE_SCALE_KEY) is not None:
        merged[GRADE_SCALE_KEY] = patch[GRADE_SCALE_KEY]
        if isinstance(merged[GRADE_SCALE_KEY], dict):
            merged[GRADE_SCALE_KEY] = {
                k: v for k, v in merged[GRADE_SCALE_KEY].items() if k != GRADE_SCALE_ORIGIN_KEY
            }
    merged.pop(SHEET_DEFAULT_MARKER_KEY, None)
    if SHEET_DEFAULT_MARKER_KEY in stored:
        merged[SHEET_DEFAULT_MARKER_KEY] = stored[SHEET_DEFAULT_MARKER_KEY]
    return merged


EVALUATION_CONFIGS_BASE_KEY = "evaluation_configs_base"
_ABSENT = object()


def rebase_evaluation_configs(stored_config: Any, body: Any) -> Dict[str, Any]:
    """Keep other writers' ``metric_parameters`` keys in a list write.

    ``evaluation_configs`` is replaced as a whole, so a client that sends its
    whole buffered list would put back an old value of every key another
    writer changed since the client read the list (e.g. a grading section that
    saves its policy keys into a config's ``metric_parameters`` on its own).
    A client can send ``evaluation_configs_base``, the list as it last read or
    saved it. Then, per config (matched by ``id``) that the base and the
    stored document both hold, each ``metric_parameters`` key whose body value
    equals its base value (the client did not change it) takes the stored
    value instead, including its absence. Keys the client changed or removed
    win. This holds in any order of the two writes. Without a base the body
    is used as is. The base itself is never stored. Returns a new dict.
    """
    patch = dict(body) if isinstance(body, dict) else {}
    base_list = patch.pop(EVALUATION_CONFIGS_BASE_KEY, None)
    body_list = patch.get("evaluation_configs")
    stored = stored_config if isinstance(stored_config, dict) else {}
    stored_list = stored.get("evaluation_configs")
    if not (
        isinstance(base_list, list)
        and isinstance(body_list, list)
        and isinstance(stored_list, list)
    ):
        return patch

    def by_id(items: list) -> Dict[Any, Dict[str, Any]]:
        return {
            item["id"]: item
            for item in items
            if isinstance(item, dict) and item.get("id") is not None
        }

    base_by_id = by_id(base_list)
    stored_by_id = by_id(stored_list)
    rebased = []
    for item in body_list:
        item_id = item.get("id") if isinstance(item, dict) else None
        base_item = base_by_id.get(item_id)
        stored_item = stored_by_id.get(item_id)
        if base_item is None or stored_item is None:
            rebased.append(item)
            continue
        base_params = base_item.get("metric_parameters") or {}
        stored_params = stored_item.get("metric_parameters") or {}
        body_params = item.get("metric_parameters") or {}
        if not all(isinstance(x, dict) for x in (base_params, stored_params, body_params)):
            rebased.append(item)
            continue
        params: Dict[str, Any] = {}
        for key in {*base_params, *stored_params, *body_params}:
            mine = body_params.get(key, _ABSENT)
            value = stored_params.get(key, _ABSENT) if mine == base_params.get(key, _ABSENT) else mine
            if value is not _ABSENT:
                params[key] = value
        new_item = dict(item)
        if params or "metric_parameters" in item:
            new_item["metric_parameters"] = params
        rebased.append(new_item)
    patch["evaluation_configs"] = rebased
    return patch


def _validate_selected_methods(config: Dict[str, Any]) -> None:
    """Legacy ``selected_methods`` against ``available_methods`` (raises 400)."""
    selected_methods = config.get("selected_methods")
    available_methods = config.get("available_methods")
    if not isinstance(selected_methods, dict) or not isinstance(available_methods, dict):
        return

    # All available field names from the detected answer types (warnings only)
    available_field_names = set()
    for answer_type in config.get("detected_answer_types") or []:
        if not isinstance(answer_type, dict):
            continue
        available_field_names.add(answer_type.get("name", ""))
        to_name = answer_type.get("to_name", "")
        if to_name:
            available_field_names.add(to_name)

    for field_name, selections in selected_methods.items():
        if field_name not in available_methods:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Field '{field_name}' not found in available methods",
            )
        if not isinstance(selections, dict):
            continue

        available = available_methods[field_name] or {}

        # Validate field mappings if present
        if "field_mapping" in selections:
            field_mapping = selections["field_mapping"] or {}
            pred_field = field_mapping.get("prediction_field", "")
            ref_field = field_mapping.get("reference_field", "")

            # Validate that mapped fields exist in available fields
            if pred_field and pred_field not in available_field_names:
                logger.warning(
                    f"Prediction field '{pred_field}' not found in detected answer types for field '{field_name}'"
                )
            if ref_field and ref_field not in available_field_names:
                logger.warning(
                    f"Reference field '{ref_field}' not found in detected answer types for field '{field_name}'"
                )

        # Validate automated metrics
        for metric in selections.get("automated", []):
            metric_name = extract_metric_name(metric)
            reject_historical_metric(metric_name)
            if metric_name not in available.get("available_metrics", []):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Metric '{metric_name}' not available for field '{field_name}'",
                )

        # Validate human evaluation methods
        for method in selections.get("human", []):
            method_name = extract_metric_name(method)
            if method_name not in available.get("available_human", []):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Human evaluation method '{method_name}' not available for field '{field_name}'",
                )


def validate_evaluation_config_write(body: Any, merged: Any) -> None:
    """The contract checks of an ``evaluation_config`` write (raises 400/422).

    Shared by both writers of the document, the eval-config PUT and
    ``PATCH /projects/{id}``, so neither can store what the other rejects.
    Runs on the MERGED document (:func:`merge_evaluation_config`), the one
    that will be stored, and before anything is written. Only the keys the
    body carries are checked: a stored legacy value must not block an
    unrelated save such as the eval-defaults PATCH. A key the body sets to
    ``null`` is deleted by the merge and so passes.
    """
    if not isinstance(body, dict) or not isinstance(merged, dict):
        return

    # Legacy format: selected methods must be offered by the available ones.
    if "selected_methods" in body and "available_methods" in body:
        _validate_selected_methods(merged)

    # runs_per_task at project-default level (multi-run for non-judge or
    # single-judge metrics). Bounded for the same fat-finger reason as the
    # generation router.
    if "runs_per_task" in body and merged.get("runs_per_task") is not None:
        rpt = merged["runs_per_task"]
        if not isinstance(rpt, int) or rpt < 1 or rpt > 25:
            raise HTTPException(
                status_code=422,
                detail="evaluation_config.runs_per_task must be an integer between 1 and 25",
            )

    # Every evaluation_config entry (judges shape + per-metric rules). Lists
    # replace wholesale, so the stored list is the body's list.
    for key in ("evaluation_configs", "multi_field_evaluations"):
        if key in body:
            validate_evaluation_config_entries(merged.get(key))

    # The exam-level Notenschlüssel, as it will be stored.
    if GRADE_SCALE_KEY in body:
        validate_eval_config_grade_scale(merged)

    # The live grading mode of a solution-graph sheet judge (two passes or
    # the one-pass fallback, shared/live_grading_mode.py).
    from live_grading_mode import MODE_KEY, validate_live_grading_mode

    if MODE_KEY in body:
        errors = validate_live_grading_mode(merged.get(MODE_KEY))
        if errors:
            raise HTTPException(status_code=422, detail="; ".join(errors))

    # Analysis plans: every spec through the analysis engine (422 with the
    # engine's messages). The list replaces the stored one, null deletes it.
    if ANALYSIS_PLANS_KEY in body:
        validate_analysis_plans(body[ANALYSIS_PLANS_KEY])


@router.put("/projects/{project_id}/evaluation-config")
def update_project_evaluation_config(
    project_id: str,
    config: Dict[str, Any],
    current_user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    """
    Update evaluation configuration for a project.

    This endpoint is used to save the user's selection of which evaluation methods to run.
    Requires edit rights (``Permission.PROJECT_EDIT``), like ``PUT
    /projects/{id}/generation-config``.

    The body is deep-merged into the stored ``evaluation_config`` document
    (same contract as ``PATCH /projects/{id}``): nested dicts merge
    recursively, lists are replaced wholesale, explicit nulls delete keys.
    Clients therefore send only the keys they own — e.g. the project page
    sends ``{"evaluation_configs": [...]}`` — and sibling keys survive
    (issue #289). The Notenschlüssel (``grade_scale``) is the one exception:
    it is replaced as a whole (see :func:`merge_evaluation_config`).

    ``analysis_plans`` (a list, so replaced as a whole) holds named analysis
    specs: each spec is validated by the analysis engine (422
    ``invalid_analysis_plan`` with its messages) and stored with the hash of
    its normalized form (``services/analysis_plans.py``).
    """
    try:
        # Verify project exists. FOR UPDATE: the deep-merge below is a
        # read-merge-write on the JSONB column; the row lock serializes
        # concurrent writers (issue #291)
        project = db.query(Project).filter(Project.id == project_id).with_for_update().first()
        if not project:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Project '{project_id}' not found",
            )

        # Edit gate — the same mechanism as the sibling
        # ``PUT /projects/{id}/generation-config``: PROJECT_EDIT is granted to
        # the creator / superadmin / ORG_ADMIN / CONTRIBUTOR members and
        # hard-denied to every non-creator on a PUBLIC project, so a signed-in
        # visitor of a public project (public_role ANNOTATOR *or* CONTRIBUTOR)
        # cannot rewrite the judge configuration. Read access alone used to
        # suffice here, which let any public visitor mutate it.
        if not auth_service.check_project_access(
            current_user, project, Permission.PROJECT_EDIT, db
        ):
            raise HTTPException(
                status_code=403,
                detail="You don't have permission to edit this project's evaluation config",
            )

        # Merge first, then validate the document as it will be stored
        # (shared with PATCH /projects/{id}): nested dicts merge recursively,
        # lists are replaced wholesale, explicit nulls delete keys, and the
        # Notenschlüssel is replaced as one unit. Lets callers send minimal
        # bodies (e.g. only evaluation_configs) without clobbering sibling
        # keys a concurrent eval-defaults PATCH wrote (issue #289 lost-update).
        # Nothing is written before the checks pass.
        # Analysis plans belong to variant_experiments (core 2.75): off for
        # the caller, the body's plans are ignored and the stored ones stay.
        if ANALYSIS_PLANS_KEY in config and not flag_on_sync(
            db, current_user, VARIANT_EXPERIMENTS
        ):
            config = without_analysis_plans(config)
        stored_config = project.evaluation_config or {}
        # Under the row lock: keys another writer changed since the client
        # read the list survive a whole-list write (see the function).
        config = rebase_evaluation_configs(stored_config, config)
        merged = merge_evaluation_config(stored_config, config)
        validate_evaluation_config_write(config, merged)
        eval_configs_list = config.get("evaluation_configs") or config.get("multi_field_evaluations") or []
        # A marked project that gets its first grading-sheet method without
        # a key of its own gets the 40 % key (rubric_structure.SHEET_DEFAULT_GRADE_PRESET).
        merged = sheet_default_grade_scale_sync(db, project.id, stored_config, merged, config)

        # Every Notenschlüssel change is recorded — the key
        # retroactively rewrites grades people have already seen, so a grade
        # must never move without a record of who moved it. The trail is
        # SERVER-OWNED: whatever the body said about `grade_scale_history` is
        # dropped and the stored list restored before the append, so this
        # endpoint cannot be used to rewrite the audit.
        merged = apply_grade_scale_write(
            stored_config, merged, actor_id=str(current_user.id)
        )
        # The live grading mode's trail, server-owned like the key's.
        merged = apply_live_grading_mode_write(
            stored_config, merged, actor_id=str(current_user.id)
        )
        # Analysis plans carry their spec hash and save stamp, both
        # server-owned (services/analysis_plans.py).
        merged = apply_analysis_plans_write(
            stored_config, merged, config, actor_id=str(current_user.id)
        )

        # IMPORTANT: Include label_config_version to prevent unnecessary regeneration on GET
        # Without this, the GET endpoint will regenerate the config on every page reload,
        # losing the user's selected methods (Issue #794 follow-up)
        merged["label_config_version"] = project.label_config_version
        project.evaluation_config = merged

        # Let extended derive any proprietary project fields (e.g. Korrektur)
        # from the new evaluation_configs. Hook is a no-op when extended is
        # not loaded. Receives the merged doc — the config as saved.
        extensions.run_after_eval_config_save(db, project, merged)

        # CRITICAL: Mark JSONB column as modified for SQLAlchemy
        # Without this, SQLAlchemy won't detect the mutation and won't persist changes
        from sqlalchemy.orm.attributes import flag_modified

        flag_modified(project, "evaluation_config")

        # The task-data mirror of every grading sheet ends in the key that
        # grades the exam (or carries none when no method grades on it), and
        # is otherwise refreshed only when a sheet is activated or edited. A
        # change of either re-renders them in the same transaction.
        if rubric_mirrors_changed(stored_config, project.evaluation_config):
            remirror_project_rubrics_sync(db, project.id, project.evaluation_config)

        db.commit()
        db.refresh(project)

        warnings = collect_evaluation_config_warnings(eval_configs_list)
        # The save is committed at this point. Counting subjects must never
        # turn it into an error response, so a failure here only loses the
        # data warnings, and says so in the log.
        try:
            warnings += collect_evaluation_config_data_warnings(
                db, project_id, eval_configs_list
            )
            warnings += collect_evaluation_config_facts_warnings(
                db, project, eval_configs_list
            )
        except Exception:
            logger.exception(
                f"[evaluation-config {project_id}] could not check the saved configs "
                f"against project data; data warnings skipped"
            )
        for warning in warnings:
            logger.warning(
                f"[evaluation-config {project_id}] saved with a warning: "
                f"{warning['message']}"
            )
        return {
            "message": "Evaluation configuration updated successfully",
            "config": merged,
            # Non-blocking: the save succeeded, but these configs will grade
            # nothing, or grade without the case facts, as written. Additive,
            # so existing clients ignore it.
            "warnings": warnings,
        }

    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to update evaluation config: {str(e)}",
        )


def _project_for_grade_scale_write(
    project_id: str, current_user: User, db: Session
) -> Project:
    """The project a Notenschlüssel recompute acts on, edit-gated.

    Same gate as the eval-config PUT that owns the key
    (``Permission.PROJECT_EDIT``): rewriting stored Notenpunkte is an
    assessment change, so a read-only visitor of a public project must not
    reach it — not even the drift count, which discloses how many gradings
    exist.
    """
    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Project '{project_id}' not found",
        )
    if not auth_service.check_project_access(
        current_user, project, Permission.PROJECT_EDIT, db
    ):
        raise HTTPException(
            status_code=403,
            detail="You don't have permission to edit this project's evaluation config",
        )
    return project


# Both handlers are declared SYNC on purpose: they walk the project's graded
# TaskEvaluation rows over the psycopg2 lane, so FastAPI runs them in the
# threadpool instead of blocking the event loop for the length of the scan.


@router.get("/projects/{project_id}/grade-scale/drift")
def get_grade_scale_drift(
    project_id: str,
    current_user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    """How many stored gradings no longer match the exam's Notenschlüssel.

    ``{"stale": int, "graded": int, "stale_runs": int, "replays_skipped":
    int, "scale_source": "project"|"rubric"|"default", "last_change":
    {…}|null}``; ``stale_runs`` counts run summaries whose Notenpunkte or
    pass-rate mean disagrees with their rows, ``replays_skipped`` the rows
    whose pinned replay grades were left out. Read-only — the rewrite is the POST below.
    """
    project = _project_for_grade_scale_write(project_id, current_user, db)
    return grade_scale_drift(db, project, viewer=current_user)


@router.post("/projects/{project_id}/grade-scale/recompute")
def post_grade_scale_recompute(
    project_id: str,
    current_user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    """Rewrite stale Notenpunkte onto the exam's current Notenschlüssel.

    ``{"updated": int, "scanned": int, "runs_updated": int}``: the rewritten
    rows, the graded rows, and the run summaries re-aggregated from their
    rows. Idempotent — running it twice changes nothing the second time.
    Only rows that ALREADY carry a grade are touched; published report
    snapshots and anything a solver has seen are untouched by design. Every rewritten row gets a new
    ``task_evaluations.updated_at``, so connected learning platforms receive
    the new grades through the extension's reconciliation.
    """
    project = _project_for_grade_scale_write(project_id, current_user, db)
    try:
        return recompute_grade_scale(db, project)
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to recompute Notenpunkte: {str(e)}",
        )


@router.get("/projects/{project_id}/outdated-gradings")
def get_outdated_gradings(
    project_id: str,
    current_user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    """How many current gradings rest on an older grading sheet or scheme.

    ``{"total", "ai", "human", "configs": [{"config_id", "metric",
    "display_name", "human", "graded", "outdated", "reasons": {"sheet",
    "scheme"}}]}`` per tracked config of the project
    (``shared/grading_basis.py``): ``outdated`` of its ``graded`` current
    rows were graded along another sheet than the task has now, or with
    another grading scheme than the config holds now. A run with
    ``outdated_only`` re-grades the model-graded ones; human gradings are
    never re-graded by a run. Edit-gated like the drift count above.
    """
    from grading_basis import outdated_gradings_summary

    project = _project_for_grade_scale_write(project_id, current_user, db)
    return {"project_id": project.id, **outdated_gradings_summary(db, project)}


@router.get("/projects/{project_id}/detect-answer-types")
async def detect_answer_types(
    project_id: str,
    current_user: User = Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """
    Detect answer types from the project's label configuration.

    This endpoint analyzes the label_config and returns detected answer types
    with their applicable evaluation methods.
    """
    try:
        # Get project
        result = await db.execute(select(Project).where(Project.id == project_id))
        project = result.scalar_one_or_none()
        if not project:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Project '{project_id}' not found",
            )

        if not await check_project_accessible_async(db, current_user, project_id):
            raise HTTPException(status_code=403, detail="Access denied")

        if not project.label_config:
            return {
                "project_id": project_id,
                "detected_types": [],
                "message": "No label configuration found",
            }

        # Generate evaluation config based on label_config (a <Repeater>
        # lists its indexed fields)
        label_config_for_fields, _ = await expanded_project_label_config_async(
            db, project_id, project.label_config
        )
        config = generate_evaluation_config(
            project_id=project_id,
            label_config=label_config_for_fields,
            existing_config=project.evaluation_config,
        )

        return {
            "project_id": project_id,
            "detected_types": config["detected_answer_types"],
            "available_methods": config["available_methods"],
        }

    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to detect answer types: {str(e)}",
        )


@router.get("/projects/{project_id}/field-types", response_model=FieldTypesResponse)
async def get_field_types_for_llm_judge(
    project_id: str,
    current_user: User = Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """
    Get field types with recommended LLM judge criteria for a project.

    This endpoint is used by the LLM-as-Judge configuration UI to:
    1. Auto-detect answer types when a field is selected
    2. Recommend appropriate evaluation criteria for each type
    3. Display type badges on field selection

    Returns:
        FieldTypesResponse with field_types mapping field names to their type info
    """
    try:
        result = await db.execute(select(Project).where(Project.id == project_id))
        project = result.scalar_one_or_none()
        if not project:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Project '{project_id}' not found",
            )

        if not await check_project_accessible_async(db, current_user, project_id):
            raise HTTPException(status_code=403, detail="Access denied")

        if not project.label_config:
            return FieldTypesResponse(
                project_id=project_id,
                field_types={},
            )

        # Generate evaluation config to get field types (a <Repeater> lists
        # its indexed fields)
        label_config_for_fields, _ = await expanded_project_label_config_async(
            db, project_id, project.label_config
        )
        config = generate_evaluation_config(
            project_id=project_id,
            label_config=label_config_for_fields,
            existing_config=project.evaluation_config,
        )

        # Build field types mapping with LLM judge criteria
        field_types = {}
        for field_name, field_info in config.get("available_methods", {}).items():
            field_types[field_name] = FieldTypeInfo(
                type=field_info.get("type", "custom"),
                tag=field_info.get("tag", "unknown"),
                recommended_criteria=field_info.get("llm_judge_criteria", []),
            )

        return FieldTypesResponse(
            project_id=project_id,
            field_types=field_types,
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Failed to get field types: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to get field types: {str(e)}",
        )
