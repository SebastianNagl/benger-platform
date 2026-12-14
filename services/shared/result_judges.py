"""The judge models that actually graded each evaluation config's results.

A saved evaluation config names the judge that grades its next results
(``metric_parameters.judge_model`` or ``metric_parameters.judges``) and
carries a name that usually ends in that judge ("Falllösung LLM Judge
(gpt-6-luna)"). Its stored results keep the judge that produced them: every
``task_evaluations`` row hangs off an ``evaluation_judge_runs`` row whose
``judge_model_id`` is the model that ran (the same id the run's
``metric_parameters_snapshot._resolved_judge`` records). The two part when a
config's judge changes after it graded, as when migrations
``161_retired_model_references``, ``162_retired_model_references_everywhere``
and ``180_gemini_4_argon_references`` pointed saved configs from retired
models to their replacements and renamed them, while the results stayed on
the retired model.

A view that labels stored results by their config uses
:func:`result_config_label`: the config's own name while its results come
from the judges it names, else the name with the judges that really graded
(" (gpt-5-nano)", or " (gpt-5-nano / gpt-6-luna, mixed)" when several did).
The frontend's ``resultEvalConfigName`` (``lib/evaluation/evalName.ts``)
follows the same rule; keep the two in step.
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence

from sqlalchemy import text

_RESULT_JUDGES_SQL = """
SELECT COALESCE(te.evaluation_config_id, '') AS config_id,
       jr.judge_model_id AS judge_model_id,
       COUNT(*) AS n
FROM task_evaluations te
JOIN evaluation_runs r ON r.id = te.evaluation_id
JOIN evaluation_judge_runs jr ON jr.id = te.judge_run_id
WHERE r.project_id = :project_id{run_status}
  AND jr.judge_model_id IS NOT NULL
  AND task_evaluation_has_result(te.metrics::jsonb)
GROUP BY 1, 2
"""

#: Result rows per (config, judge model that produced them) of one project:
#: rows that carry a result (``current_scores.sql_has_result``), so a failed
#: judge attempt names no judge, of runs in any state, like the rows the
#: results views show. Rows without a config count under "".
RESULT_JUDGES_SQL = _RESULT_JUDGES_SQL.format(run_status="")

#: :data:`RESULT_JUDGES_SQL` over completed runs only, the rows a report reads.
COMPLETED_RESULT_JUDGES_SQL = _RESULT_JUDGES_SQL.format(
    run_status="\n  AND r.status = 'completed'"
)

#: The word that marks a config whose results come from several judges it
#: does not all name together.
MIXED_MARKER = "mixed"

ResultJudges = Dict[str, List[Dict[str, Any]]]


def group_result_judges(rows: Iterable[Any]) -> ResultJudges:
    """``{config_id: [{"judge_model_id", "rows"}, ...]}`` from rows of
    :data:`RESULT_JUDGES_SQL` or :data:`COMPLETED_RESULT_JUDGES_SQL`, most rows first (ties by model id)."""
    out: ResultJudges = {}
    for row in rows:
        mapping = row._mapping if hasattr(row, "_mapping") else row
        out.setdefault(str(mapping["config_id"]), []).append(
            {"judge_model_id": str(mapping["judge_model_id"]), "rows": int(mapping["n"])}
        )
    for judges in out.values():
        judges.sort(key=lambda j: (-j["rows"], j["judge_model_id"]))
    return out


async def load_result_judges_async(db, project_id: str) -> ResultJudges:
    """:func:`group_result_judges` of a project, on an async session."""
    rows = (await db.execute(text(RESULT_JUDGES_SQL), {"project_id": project_id})).all()
    return group_result_judges(rows)


def _judge_pairs(params: Any) -> List[tuple]:
    """``[(model id, runs)]`` a config names, the way the display name rule
    of ``evalName.ts`` reads them: ``judges`` entries, else ``judge_model``."""
    if not isinstance(params, dict):
        return []
    pairs = []
    judges = params.get("judges")
    if isinstance(judges, list) and judges:
        for j in judges:
            if not isinstance(j, dict):
                continue
            mid = j.get("judge_model_id")
            if not isinstance(mid, str) or not mid:
                continue
            runs = j.get("runs")
            pairs.append((mid, runs if isinstance(runs, int) and not isinstance(runs, bool) else 1))
    else:
        legacy = params.get("judge_model")
        if isinstance(legacy, str) and legacy:
            pairs.append((legacy, 1))
    return pairs


def configured_judges(config: Mapping[str, Any]) -> List[str]:
    """The distinct judge model ids a saved config names, in order."""
    out: List[str] = []
    for mid, _runs in _judge_pairs(config.get("metric_parameters")):
        if mid not in out:
            out.append(mid)
    return out


def _configured_suffix(config: Mapping[str, Any]) -> Optional[str]:
    """The judge suffix the default name of ``config`` ends in
    (" (gpt-6-luna)", " (gpt-5-mini ×3)", " (a + b)"), or None."""
    order: List[str] = []
    runs_by: Dict[str, int] = {}
    for mid, runs in _judge_pairs(config.get("metric_parameters")):
        if mid not in runs_by:
            order.append(mid)
        runs_by[mid] = runs_by.get(mid, 0) + runs
    if not order:
        return None
    tokens = [m if runs_by[m] <= 1 else f"{m} ×{runs_by[m]}" for m in order]
    return f" ({' + '.join(tokens)})"


def unnamed_result_judges(
    config: Mapping[str, Any], judges: Optional[Sequence[Mapping[str, Any]]]
) -> List[str]:
    """The judge models that graded results of ``config`` but that the
    config does not name (empty when its label is truthful)."""
    named = set(configured_judges(config))
    return [
        str(j["judge_model_id"])
        for j in judges or ()
        if j.get("judge_model_id") and str(j["judge_model_id"]) not in named
    ]


def result_judges_suffix(
    judges: Sequence[Mapping[str, Any]], model_names: Optional[Mapping[str, str]] = None
) -> str:
    """" (gpt-5-nano)" or " (gpt-5-nano / gpt-6-luna, mixed)" for the judges
    that graded, most rows first."""
    names = model_names or {}
    ids = [str(j["judge_model_id"]) for j in judges if j.get("judge_model_id")]
    labels = [names.get(m) or m for m in ids]
    if len(labels) == 1:
        return f" ({labels[0]})"
    return f" ({' / '.join(labels)}, {MIXED_MARKER})"


def result_config_label(
    config: Mapping[str, Any],
    judges: Optional[Sequence[Mapping[str, Any]]],
    name: Optional[str] = None,
    model_names: Optional[Mapping[str, str]] = None,
) -> str:
    """The label of ``config`` next to its stored results.

    ``name`` is the label a view would show otherwise (default: the stored
    ``display_name``, else the metric or id). When every judge that graded
    the config's results (``judges``, from :func:`group_result_judges`) is
    one the config names, that label stays. Otherwise the config's own judge
    suffix is dropped from it, where it ends in one, and the judges that
    graded are named instead, so a score is never shown under a model that
    did not produce it.
    """
    if name is None:
        stored = config.get("display_name")
        name = (
            stored.strip()
            if isinstance(stored, str) and stored.strip()
            else str(config.get("metric") or config.get("id") or "")
        )
    if not judges or not unnamed_result_judges(config, judges):
        return name
    suffix = _configured_suffix(config)
    if suffix and name.endswith(suffix):
        name = name[: -len(suffix)]
    return f"{name}{result_judges_suffix(judges, model_names)}"


def result_judge_label(
    judges: Optional[Sequence[Mapping[str, Any]]],
    model_names: Optional[Mapping[str, str]] = None,
) -> Optional[str]:
    """The judges that graded, as one label ("gpt-5-nano", "a / b, mixed"),
    or None without any."""
    if not judges:
        return None
    return result_judges_suffix(judges, model_names)[2:-1]
