"""Diagnosis of why a configured evaluation matched no row: reason buckets, help texts and the summary.

Split out of ``services/workers/tasks.py``; behaviour unchanged. The task names, queues
and decorator arguments are the original ones. Names that live in ``tasks`` (the database
session, the logger, helpers other modules also call) are read through the ``tasks`` module
at call time, so patching ``tasks.<name>`` keeps working.
"""




# Whitelist of failure-reason buckets the classifier can emit. Anything
# off this list lands in `"other"` so a misbehaving LLM SDK emitting
# one new exception class per call can't grow `failures_by_reason`
# unboundedly inside the parent's JSON column.
_FAILURE_REASON_BUCKETS = frozenset({
    "rate_limit",
    "timeout",
    "content_policy",
    "quota_exceeded",
    "poison_cell_max_attempts",
    "other",
})


# Why an evaluation config matched no subject to grade. Same whitelist-only
# discipline as the failure buckets above: an unrecognised situation lands in
# `"other"` rather than leaking free text into `eval_metadata`.
#
# The split that matters is BENIGN vs blocking. "Everything was already
# graded" is a legitimate no-op; every other reason means the run asked for
# something that cannot exist, which is a misconfiguration an operator has to
# see. The old code conflated the two and reported both as success.
_CONFIG_MATCH_REASONS = frozenset({
    "all_cells_already_evaluated",
    "manual_metric",
    "no_prediction_fields",
    "no_generations",
    "generation_filters_excluded_all",
    "no_annotations",
    "all_annotations_cancelled",
    "annotator_filter_excluded_all",
    "classifier_unavailable",
    "side_not_selected",
    "other",
})

# The only reasons that must NOT fail a run.
_BENIGN_MATCH_REASONS = frozenset({
    "all_cells_already_evaluated",
    "manual_metric",
    "side_not_selected",
})


def _classify_config_match(
    side,
    *,
    gen_cells,
    ann_cells,
    gen_pool_scoped,
    gen_pool_raw,
    ann_pool_scoped,
    ann_pool_raw,
    ann_pre_filter,
    missing_only,
    generation_filters_active,
    annotator_filter_active,
    classifier_unavailable,
):
    """Why did this config contribute no cell? ``None`` when it did.

    Cells are built per SUBJECT (a generation or an annotation) and every cell
    carries the whole config list, so "this config produced no cell" really
    means "the side this config grades held no subject". Which side that is
    comes from ``eval_field_classification.classify_pred_fields``.

    Precedence is deliberate and ordered, so the reported reason is the most
    actionable one rather than whichever check ran first.
    """
    if classifier_unavailable:
        return "classifier_unavailable"

    metric = (side.get("metric") or "").strip()
    if metric.startswith("korrektur_"):
        # Human grading is a person filling a form, never dispatched.
        return "manual_metric"

    wants_human = bool(side.get("human_fields"))
    wants_llm = bool(side.get("llm_fields"))
    if not wants_human and not wants_llm:
        # The run left out the only side this config grades.
        if side.get("side_not_selected"):
            return "side_not_selected"
        return "no_prediction_fields"

    # Matched if EITHER side produced a cell.
    if (wants_llm and gen_cells) or (wants_human and ann_cells):
        return None

    # A config naming both sides reports the generation reason; an ambiguous
    # merge of two reasons would be less useful than a definite one.
    if wants_llm:
        if gen_pool_scoped > 0:
            # Subjects existed and every one was filtered out as done. Only
            # missing-only mode builds that skip set; under a forced rerun
            # zero cells can only mean a real mismatch.
            return "all_cells_already_evaluated" if missing_only else "other"
        if generation_filters_active and gen_pool_raw > 0:
            return "generation_filters_excluded_all"
        return "no_generations"

    if ann_pool_scoped > 0:
        return "all_cells_already_evaluated" if missing_only else "other"
    if annotator_filter_active and ann_pre_filter > 0:
        return "annotator_filter_excluded_all"
    if ann_pool_raw > 0:
        return "all_annotations_cancelled"
    return "no_annotations"


#: Operator-facing text per reason. `{label}` is the config's display name.
_MATCH_REASON_HELP = {
    "no_generations": (
        "grades model generations and this project has none. Generate "
        "responses first, or point the evaluation at a 'human:' field."
    ),
    "generation_filters_excluded_all": (
        "grades model generations, and this run's model / prompt-structure "
        "filters excluded every one of them."
    ),
    "no_annotations": (
        "grades human annotations and this project has none. Submit an "
        "annotation first, or point the evaluation at a 'model:' field."
    ),
    "all_annotations_cancelled": (
        "grades human annotations and every annotation on these tasks is "
        "cancelled."
    ),
    "annotator_filter_excluded_all": (
        "grades human annotations, and this run's annotator filter excluded "
        "every one of them."
    ),
    "no_prediction_fields": (
        "has no prediction field configured, so there is nothing to grade."
    ),
    "side_not_selected": (
        "grades only the side this run left out (no models or no annotators "
        "selected)."
    ),
    "classifier_unavailable": (
        "could not be classified: the shared field-classification module "
        "failed to import, so the worker cannot tell which side to grade."
    ),
    "other": "matched no subject to grade.",
}


def _match_reason_help(reason, subject_counts=None):
    """Operator-facing text for one match ``reason``.

    With ``subject_counts`` ({"generations": int, "answers": int} over the
    run's tasks), the two side-mismatch reasons say what the OTHER side holds
    and which selector would grade it. On prod an exam's judge aimed at
    '__all_model__' was told only that there were no generations, never that
    the exam had submitted answers it could have graded. Every other reason,
    and a call without counts, keeps the general text.
    """
    counts = subject_counts or {}
    generations = counts.get("generations")
    answers = counts.get("answers")
    have_counts = isinstance(generations, int) and isinstance(answers, int)
    if reason == "no_generations" and have_counts:
        if answers > 0:
            return (
                f"grades model generations and this project has none. It has "
                f"{answers} submitted answer(s): to grade them, point the "
                f"evaluation at a 'human:' field such as 'human:loesung', or at "
                f"'__all_human__'."
            )
        return (
            "grades model generations, and this project has no model "
            "generations and no submitted answers yet, so there is nothing to "
            "grade on either side."
        )
    if reason == "no_annotations" and have_counts:
        if generations > 0:
            return (
                f"grades human annotations and this project has none. It has "
                f"{generations} model generation(s): to grade them, point the "
                f"evaluation at a 'model:<field>' field or at '__all_model__'."
            )
        return (
            "grades human annotations, and this project has no submitted "
            "answers and no model generations yet, so there is nothing to "
            "grade on either side."
        )
    return _MATCH_REASON_HELP.get(reason, _MATCH_REASON_HELP["other"])


def _attach_subject_counts(records, subject_counts):
    """Store the run's subject counts on every config that matched nothing.

    The run page phrases each unmatched config's reason in the reader's
    language and names what the other side holds ("it has 3 submitted
    answers"). The English ``error_message`` already carries that; this puts
    the numbers into ``eval_metadata.match_by_config`` as data. Additive:
    existing keys stay, matched configs get nothing, ``None`` counts are a
    no-op. Mutates and returns ``records``.
    """
    if not subject_counts:
        return records
    counts = {
        "generations": int(subject_counts.get("generations") or 0),
        "annotations": int(subject_counts.get("answers") or 0),
    }
    for rec in records:
        if rec.get("reason") is not None:
            rec["subject_counts"] = dict(counts)
    return records


def _summarize_config_match(records, subject_counts=None):
    """``(should_fail, error_message)`` for a run that dispatched no cell.

    Fails when ANY config carries a blocking reason. The message names the
    configs and says what to do, in the spirit of the rubric-resolution error:
    state what was missing and how to fix it, not just that something was.
    ``subject_counts`` ({"generations": int, "answers": int} over the run's
    tasks) lets the side-mismatch reasons name what the other side holds.
    """
    blocking = [
        r
        for r in records
        # `reason is None` means the config DID match; only an actual reason
        # can block. Without this guard a matched config counted as blocking.
        if r.get("reason") is not None
        and r.get("reason") not in _BENIGN_MATCH_REASONS
    ]
    if not blocking:
        return False, ""

    parts = []
    for rec in blocking[:2]:
        label = rec.get("display_name") or rec.get("config_id") or rec.get("metric")
        reason = rec.get("reason") or "other"
        help_text = _match_reason_help(reason, subject_counts)
        fields = rec.get("human_fields", []) + rec.get("llm_fields", [])
        selectors = ", ".join(repr(f) for f in fields) or "none"
        parts.append(
            f"'{label}' ({rec.get('metric')}) - {reason}: "
            f"prediction field {selectors} {help_text}"
        )
    if len(blocking) > 2:
        parts.append(f"[+{len(blocking) - 2} more]")

    message = (
        f"no cells matched the evaluation configuration "
        f"({len(records) - len(blocking)} of {len(records)} configs matched "
        f"any cell): " + "; ".join(parts)
    )
    return True, message[:500]
