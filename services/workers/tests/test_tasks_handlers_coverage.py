"""Behavioral coverage for worker task handlers + helpers in tasks.py.

Targets uncovered handler/helper logic that the existing
``test_tasks_deep_coverage.py`` (generation + run_evaluation + single-sample),
``test_evaluation_fanout.py`` (signature/source contracts + bulk-upsert), and
``test_tasks_utils.py`` (label config / synthetic data / cleanup) do NOT cover:

- Pure transform helpers: ``get_insensitive``, ``_immediate_eval_metadata``,
  ``_llm_judge_columns_from_result``, ``_build_multidim_judge_row_metrics``,
  ``_row_is_terminal_error``, ``_normalize_field_key``,
  ``_classify_cell_failure`` (timeout / content_policy / quota / 429 buckets),
  ``extract_label_config_fields`` (malformed XML + tag filtering).
- Redis-backed poison-cell counter ``_record_cell_attempt`` (success + fallback).
- SQL counter helpers ``_record_cell_failure_reason`` /
  ``_bump_evaluation_counters`` (param shape + zero-guard short-circuit).
- ``_bulk_upsert_task_evaluations`` empty-rows guard + RETURNING-driven counts.
- ``get_supported_metrics`` task (success/all/error).
- ``finalize_evaluation_run`` early-return branches (not found, already terminal).

Mirrors the existing workers-test idioms exactly:
- ``MagicMock`` db sessions with chained ``query().filter().first()`` returns,
  the ``_FakeSession``/``_FakeQuery`` model-keyed pattern from
  ``test_import_task.py``, and ``patch.object(tasks_module, "SessionLocal", ...)``.
- Worker code is sync (no event loop); celery tasks are called DIRECTLY
  (``bind=True`` tasks auto-inject ``self``).
"""

import os
import sys
import types
from unittest.mock import MagicMock, patch

import pytest

workers_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if workers_root not in sys.path:
    sys.path.insert(0, workers_root)

import tasks as tasks_module
from tasks import (
    _build_multidim_judge_row_metrics,
    _bulk_upsert_task_evaluations,
    _bump_evaluation_counters,
    _classify_cell_failure,
    _finalize_judge_runs_by_rows,
    get_insensitive,
    _immediate_eval_metadata,
    _judge_response_blob,
    _llm_judge_columns_from_result,
    _normalize_field_key,
    _record_cell_attempt,
    _record_cell_failure_reason,
    _row_is_terminal_error,
    extract_label_config_fields,
    finalize_evaluation_run,
    get_supported_metrics,
)


# ===========================================================================
# get_insensitive
# ===========================================================================


class TestGetInsensitive:
    def test_exact_match_preferred(self):
        assert get_insensitive({"Answer": "x", "answer": "y"}, "Answer") == "x"

    def test_case_insensitive_fallback(self):
        assert get_insensitive({"ANSWER": "v"}, "answer") == "v"

    def test_missing_returns_default(self):
        assert get_insensitive({"foo": 1}, "bar") == ""
        assert get_insensitive({"foo": 1}, "bar", default="d") == "d"


# ===========================================================================
# _immediate_eval_metadata
# ===========================================================================


class TestImmediateEvalMetadata:
    def test_shape(self):
        out = _immediate_eval_metadata()
        assert out["metrics"] == {"llm_judge_falloesung": True}
        em = out["eval_metadata"]
        assert em["evaluation_type"] == "llm_judge"
        cfg = em["evaluation_configs"][0]
        assert cfg["id"] == "immediate_llm_judge_falloesung"
        assert cfg["metric"] == "llm_judge_falloesung"
        assert cfg["enabled"] is True


# ===========================================================================
# _llm_judge_columns_from_result
# ===========================================================================


class TestLLMJudgeColumnsFromResult:
    def test_none_or_non_dict_returns_empty(self):
        assert _llm_judge_columns_from_result(None) == {}
        assert _llm_judge_columns_from_result("not a dict") == {}

    def test_missing_call_metadata_yields_all_null_columns(self):
        # No _call_metadata KEY → `result.get(...) or {}` is still a dict, so
        # the helper emits the column kwargs with every value None/False (the
        # TaskEvaluation row writes NULLs for the academic-rigor columns).
        # (A non-dict _call_metadata is the only path that returns {}.)
        assert _llm_judge_columns_from_result({"value": 0.5}) == {
            "seed": None,
            "finish_reason": None,
            "truncated": False,
            "refusal": False,
            "error_type": None,
            "latency_ms": None,
            "input_tokens": None,
            "output_tokens": None,
            "raw_output": None,
        }

    def test_non_dict_call_metadata_returns_empty(self):
        assert _llm_judge_columns_from_result({"_call_metadata": "oops"}) == {}

    def test_full_extraction_and_bool_coercion(self):
        result = {
            "_call_metadata": {
                "seed": 42,
                "finish_reason": "stop",
                "truncated": 1,        # truthy non-bool → coerced to True
                "refusal": 0,          # falsy → False
                "error_type": "none",
                "response_time_ms": 123,
                "input_tokens": 10,
                "output_tokens": 20,
            },
            "_raw_output": "<judge text>",
        }
        cols = _llm_judge_columns_from_result(result)
        assert cols["seed"] == 42
        assert cols["finish_reason"] == "stop"
        assert cols["truncated"] is True
        assert cols["refusal"] is False
        assert cols["error_type"] == "none"
        assert cols["latency_ms"] == 123
        assert cols["input_tokens"] == 10
        assert cols["output_tokens"] == 20
        assert cols["raw_output"] == "<judge text>"

    def test_raw_output_control_chars_stripped(self):
        # LLM output can carry literal control bytes; they must never reach
        # the persisted column (keeping \n \r \t).
        result = {
            "_call_metadata": {},
            "_raw_output": "ok\x00\x1f\ndone\x7f\tend",
        }
        cols = _llm_judge_columns_from_result(result)
        assert cols["raw_output"] == "ok\ndone\tend"

    def test_defaults_when_call_metadata_empty(self):
        cols = _llm_judge_columns_from_result({"_call_metadata": {}})
        # Missing keys default; bool flags default False.
        assert cols["truncated"] is False
        assert cols["refusal"] is False
        assert cols["seed"] is None
        assert cols["raw_output"] is None


# ===========================================================================
# _build_multidim_judge_row_metrics
# ===========================================================================


class TestBuildMultidimJudgeRowMetrics:
    def test_none_multidim_is_terminal_error_row(self):
        metrics, value = _build_multidim_judge_row_metrics(None, "llm_judge", None)
        assert value is None
        entry = metrics["llm_judge"]
        assert entry["value"] is None
        assert entry["error"]  # carries a default error message
        # Must read as a terminal error so missing-only doesn't re-run it.
        assert _row_is_terminal_error(metrics) is True

    def test_error_field_uses_explicit_message(self):
        metrics, value = _build_multidim_judge_row_metrics(
            {"error": True, "error_message": "judge boom", "_raw_output": "r"},
            "llm_judge",
            None,
        )
        assert value is None
        assert metrics["llm_judge"]["error"] == "judge boom"
        assert "raw_output" not in metrics["llm_judge"]["details"]
        assert _llm_judge_columns_from_result(
            {"error": True, "error_message": "judge boom", "_raw_output": "r"}
        )["raw_output"] == "r"

    def test_error_msg_arg_wins_over_internal(self):
        metrics, _ = _build_multidim_judge_row_metrics(
            {"error": True, "error_message": "internal"},
            "llm_judge",
            "explicit override",
        )
        assert metrics["llm_judge"]["error"] == "explicit override"

    def test_success_normalizes_total_over_max(self):
        multidim = {
            "scores": {"clarity": 3},
            "total_score": 6.0,
            "total_max": 8.0,
            "overall_assessment": "ok",
            "_call_metadata": {"seed": 1},
            "_raw_output": "raw",
        }
        metrics, value = _build_multidim_judge_row_metrics(multidim, "llm_judge", None)
        assert value == pytest.approx(0.75)
        entry = metrics["llm_judge"]
        assert entry["value"] == pytest.approx(0.75)
        assert entry["error"] is None
        assert entry["details"]["total_score"] == 6.0
        assert entry["details"]["total_max"] == 8.0
        assert metrics["raw_score"] == pytest.approx(0.75)

    def test_zero_total_max_normalizes_to_zero(self):
        multidim = {"scores": {"x": 0}, "total_score": 0, "total_max": 0}
        metrics, value = _build_multidim_judge_row_metrics(multidim, "llm_judge", None)
        assert value == 0.0
        assert metrics["llm_judge"]["value"] == 0.0

    def test_control_chars_scrubbed_from_judge_text(self):
        # Strict json.loads decodes \u000X escapes in the judge's JSON into
        # real control characters — they must not reach persisted details.
        multidim = {
            "scores": {"clarity": {"score": 3, "feedback": "gut\x00gemacht"}},
            "total_score": 3.0,
            "total_max": 4.0,
            "overall_assessment": "solide\x1f Arbeit",
            "_call_metadata": {"seed": 1},
            "_raw_output": "raw\x08text\nzeile2",
        }
        metrics, _ = _build_multidim_judge_row_metrics(multidim, "llm_judge", None)
        details = metrics["llm_judge"]["details"]
        assert details["overall_assessment"] == "solide Arbeit"
        # The raw answer goes to the raw_output column only, scrubbed there.
        assert "raw_output" not in details
        assert _llm_judge_columns_from_result(multidim)["raw_output"] == "rawtext\nzeile2"
        assert details["scores"]["clarity"]["feedback"] == "gutgemacht"

    def test_call_columns_are_not_copied_into_details(self):
        """With call metadata the row's columns hold the raw answer, tokens,
        latency, seed and finish reason; details keep only what no column
        holds, so nothing is lost and nothing is stored twice."""
        call_metadata = {
            "seed": 7,
            "finish_reason": "stop",
            "truncated": False,
            "refusal": False,
            "response_time_ms": 1234,
            "input_tokens": 900,
            "output_tokens": 300,
            "total_tokens": 1200,
            "temperature": 0.0,
            "retry_attempts": 1,
            "provider_name": "openai",
            "billed_user_id": "u1",
        }
        multidim = {
            "scores": {"clarity": 3},
            "total_score": 3.0,
            "total_max": 4.0,
            "_call_metadata": dict(call_metadata),
            "_raw_output": "the judge's answer",
        }
        metrics, _ = _build_multidim_judge_row_metrics(multidim, "llm_judge", None)
        details = metrics["llm_judge"]["details"]
        columns = _llm_judge_columns_from_result(multidim)

        assert "raw_output" not in details
        assert details["call_metadata"] == {
            "total_tokens": 1200,
            "temperature": 0.0,
            "retry_attempts": 1,
            "provider_name": "openai",
            "billed_user_id": "u1",
        }
        assert columns["raw_output"] == "the judge's answer"
        assert (
            columns["seed"],
            columns["finish_reason"],
            columns["latency_ms"],
            columns["input_tokens"],
            columns["output_tokens"],
        ) == (7, "stop", 1234, 900, 300)

    def test_error_row_keeps_error_type_for_the_retry_check(self):
        """A timed-out judge must stay retryable: ``error_type`` is read from
        ``details.call_metadata`` by missing-only, so it is not moved out."""
        metrics, _ = _build_multidim_judge_row_metrics(
            {
                "error": True,
                "error_message": "judge failed",
                "_raw_output": "partial",
                "_call_metadata": {"error_type": "timeout", "input_tokens": 10},
            },
            "llm_judge",
            None,
        )
        details = metrics["llm_judge"]["details"]
        assert details["call_metadata"] == {"error_type": "timeout"}
        assert "raw_output" not in details
        assert _row_is_terminal_error(metrics) is False

    @pytest.mark.parametrize(
        "multidim",
        [None, {"error": True, "_call_metadata": "oops", "_raw_output": "raw"}],
    )
    def test_without_call_columns_details_keep_the_raw_answer(self, multidim):
        # No columns are written for these results (``_call_metadata`` is
        # malformed, or there is no result), so details stay the only copy.
        metrics, _ = _build_multidim_judge_row_metrics(multidim, "llm_judge", None)
        assert _llm_judge_columns_from_result(multidim) == {}
        details = metrics["llm_judge"]["details"]
        assert details["raw_output"] == ("raw" if multidim else "")
        assert details["call_metadata"] == ("oops" if multidim else {})

    def test_error_branch_scrubs_raw_output_and_message(self):
        result = {"error": True, "error_message": "boom\x00!", "_raw_output": "r\x1fx"}
        metrics, _ = _build_multidim_judge_row_metrics(result, "llm_judge", None)
        assert metrics["llm_judge"]["error"] == "boom!"
        assert "raw_output" not in metrics["llm_judge"]["details"]
        assert _llm_judge_columns_from_result(result)["raw_output"] == "rx"

    def test_rubric_id_lands_in_details_when_present(self):
        """llm_judge_rubric cells stamp the task_rubrics row id into the
        multidim dict; the builder must surface it under details for
        provenance queries."""
        multidim = {
            "scores": {"s01": {"score": 5, "max": 8, "reason": "ok"}},
            "total_score": 5.0,
            "total_max": 8.0,
            "_call_metadata": {},
            "_raw_output": "",
            "rubric_id": "rub-123",
        }
        metrics, _ = _build_multidim_judge_row_metrics(
            multidim, "llm_judge_rubric", None
        )
        assert metrics["llm_judge_rubric"]["details"]["rubric_id"] == "rub-123"

    def test_no_rubric_id_key_when_absent(self):
        multidim = {
            "scores": {"s01": {"score": 5, "max": 8, "reason": "ok"}},
            "total_score": 5.0,
            "total_max": 8.0,
        }
        metrics, _ = _build_multidim_judge_row_metrics(multidim, "llm_judge", None)
        assert "rubric_id" not in metrics["llm_judge"]["details"]
        # No grade stamped → no grade keys anywhere (Grundprinzipien-style rows).
        assert "grade_points" not in metrics["llm_judge"]["details"]
        assert "passed" not in metrics["llm_judge"]["details"]
        assert "llm_judge_grade_points" not in metrics
        assert "llm_judge_passed" not in metrics

    def test_grade_points_land_in_details_and_sibling_keys(self):
        """llm_judge_rubric cells stamp Notenpunkte (rubric_structure.grade_for_rubric)
        into the multidim dict; the builder mirrors the falloesung row shape:
        nested under details AND as <metric>_grade_points / <metric>_passed."""
        multidim = {
            "scores": {"s01": {"score": 5, "max": 8, "reason": "ok"}},
            "total_score": 5.0,
            "total_max": 8.0,
            "rubric_id": "rub-1",
            "grade_points": 7,
            "passed": True,
            "grade_scale_source": "default",
        }
        metrics, value = _build_multidim_judge_row_metrics(multidim, "llm_judge_rubric", None)
        details = metrics["llm_judge_rubric"]["details"]
        assert value == pytest.approx(0.625)
        assert details["grade_points"] == 7
        assert details["passed"] is True
        assert details["grade_scale_source"] == "default"
        assert metrics["llm_judge_rubric_grade_points"] == 7.0
        assert metrics["llm_judge_rubric_passed"] == 1.0

    def test_failed_grade_writes_zero_passed_sibling(self):
        multidim = {
            "scores": {"s01": {"score": 3, "max": 8, "reason": ""}},
            "total_score": 3.0,
            "total_max": 8.0,
            "grade_points": 2,
            "passed": False,
        }
        metrics, _ = _build_multidim_judge_row_metrics(multidim, "llm_judge_rubric", None)
        assert metrics["llm_judge_rubric"]["details"]["passed"] is False
        assert metrics["llm_judge_rubric_passed"] == 0.0
        assert metrics["llm_judge_rubric_grade_points"] == 2.0


# ===========================================================================
# _judge_response_blob
# ===========================================================================


class TestJudgeResponseBlob:
    """The single-score judge answer stored under ``<metric>_response``
    keeps only what the row's columns do not hold."""

    CALL_METADATA = {
        "seed": 7,
        "finish_reason": "stop",
        "truncated": False,
        "refusal": False,
        "response_time_ms": 1234,
        "input_tokens": 900,
        "output_tokens": 300,
        "total_tokens": 1200,
        "temperature": 0.0,
        "provider_name": "openai",
    }

    def test_raw_answer_and_column_keys_live_only_in_the_columns(self):
        result = {
            "score": 4,
            "justification": "gut",
            "_raw_output": '{"score": 4}',
            "_call_metadata": dict(self.CALL_METADATA),
        }
        original = {**result, "_call_metadata": dict(self.CALL_METADATA)}

        blob = _judge_response_blob(result)
        columns = _llm_judge_columns_from_result(result)

        assert blob == {
            "score": 4,
            "justification": "gut",
            "_call_metadata": {"total_tokens": 1200, "temperature": 0.0, "provider_name": "openai"},
        }
        assert (columns["raw_output"], columns["seed"], columns["finish_reason"],
                columns["latency_ms"], columns["input_tokens"], columns["output_tokens"]) == (
            '{"score": 4}', 7, "stop", 1234, 900, 300,
        )
        # The caller's result (its grade points, passed flag) is not changed.
        assert result == original

    def test_timed_out_judge_stays_retryable(self):
        result = {
            "error": True,
            "error_message": "judge failed",
            "_raw_output": "",
            "_call_metadata": {"error_type": "timeout", "input_tokens": None},
        }
        metrics = {"llm_judge_custom": None, "llm_judge_custom_response": _judge_response_blob(result)}

        assert metrics["llm_judge_custom_response"]["_call_metadata"] == {"error_type": "timeout"}
        assert _row_is_terminal_error(metrics) is False

    @pytest.mark.parametrize("result", [None, {"score": 3, "_call_metadata": "oops", "_raw_output": "raw"}])
    def test_without_call_columns_the_answer_is_kept_whole(self, result):
        assert _llm_judge_columns_from_result(result) == {}
        assert _judge_response_blob(result) == result


# ===========================================================================
# _apply_metric_max_tokens_floor
# ===========================================================================


class TestApplyMetricMaxTokensFloor:
    def test_floor_is_the_shared_rubric_budget(self):
        """One number for every place that sets the rubric judge's budget:
        the worker floor is the model_defaults object, not a copy."""
        import model_defaults

        assert model_defaults.RUBRIC_JUDGE_MAX_TOKENS == 32000
        assert model_defaults.METRIC_MAX_TOKENS_FLOOR == {
            "llm_judge_rubric": model_defaults.RUBRIC_JUDGE_MAX_TOKENS,
            "llm_judge_falloesung": model_defaults.FALLOESUNG_JUDGE_MAX_TOKENS,
            "llm_judge_feedback": model_defaults.FEEDBACK_JUDGE_MAX_TOKENS,
        }
        assert tasks_module.METRIC_MAX_TOKENS_FLOOR is model_defaults.METRIC_MAX_TOKENS_FLOOR
        assert tasks_module.RUBRIC_JUDGE_MAX_TOKENS == 32000

    def test_other_judge_floors_are_pinned(self):
        """Falllösung needs about 4000 tokens on gpt-5-mini with margin notes
        (measured 4015), the feedback call keeps the budget the feedback
        judge used to hard-code."""
        import model_defaults

        assert model_defaults.FALLOESUNG_JUDGE_MAX_TOKENS == 8000
        assert model_defaults.FEEDBACK_JUDGE_MAX_TOKENS == 16000

    @pytest.mark.parametrize(
        "metric,expected",
        [("llm_judge_falloesung", 8000), ("llm_judge_feedback", 16000)],
    )
    def test_falloesung_and_feedback_defaults_are_lifted(self, metric, expected):
        assert tasks_module._apply_metric_max_tokens_floor(metric, 1500, "system") == expected
        assert tasks_module._apply_metric_max_tokens_floor(metric, 4096, "recommended") == expected
        # An explicit user value is never touched.
        assert tasks_module._apply_metric_max_tokens_floor(metric, 1500, "user_project") == 1500

    def test_system_default_is_lifted_and_recorded(self):
        provenance = {"max_tokens": {"value": 1500, "source": "system"}}
        assert tasks_module._apply_metric_max_tokens_floor(
            "llm_judge_rubric", 1500, "system", provenance
        ) == tasks_module.METRIC_MAX_TOKENS_FLOOR["llm_judge_rubric"]
        assert provenance["max_tokens"]["floored_for_metric"] == "llm_judge_rubric"
        assert provenance["max_tokens"]["floored_from"] == 1500
        assert provenance["max_tokens"]["value"] == 32000

    def test_recommended_tier_is_lifted_too(self):
        assert tasks_module._apply_metric_max_tokens_floor("llm_judge_rubric", 4000, "recommended") == 32000

    def test_explicit_user_value_always_wins(self):
        provenance = {"max_tokens": {"value": 1500, "source": "user_per_model"}}
        assert tasks_module._apply_metric_max_tokens_floor(
            "llm_judge_rubric", 1500, "user_per_model", provenance
        ) == 1500
        assert "floored_for_metric" not in provenance["max_tokens"]

    def test_other_metrics_and_values_above_the_floor_untouched(self):
        assert tasks_module._apply_metric_max_tokens_floor("llm_judge_evaluator", 1500, "system") == 1500
        # Above the floor: a generous default is left exactly as resolved.
        assert tasks_module._apply_metric_max_tokens_floor("llm_judge_rubric", 64000, "system") == 64000
        assert tasks_module._apply_metric_max_tokens_floor(None, 1500, "system") == 1500
        assert tasks_module._apply_metric_max_tokens_floor("llm_judge_rubric", "abc", "system") == "abc"


# ===========================================================================
# _finalize_judge_runs_by_rows
# ===========================================================================


class TestFinalizeJudgeRunsByRows:
    """Row-derived judge_run settlement — shared by the batch chord callback
    and (since the immediate-finalization fix) the single-sample tail."""

    def _make_db(self, children, counts, meta=None):
        from models import EvaluationJudgeRun

        counts_iter = iter(counts)
        db = MagicMock()

        def _query(model):
            q = MagicMock()
            if model is EvaluationJudgeRun:
                q.filter.return_value.all.return_value = children
            else:
                q.filter.return_value.count.side_effect = lambda: next(counts_iter)
                q.filter.return_value.scalar.return_value = meta
            return q

        db.query.side_effect = _query
        return db

    def _child(self, cid, error_message=None):
        return types.SimpleNamespace(
            id=cid,
            status="running",
            error_message=error_message,
            samples_evaluated=None,
            completed_at=None,
        )

    def test_rows_complete_and_zero_rows_fail(self):
        graded = self._child("jr-1")
        empty = self._child("jr-2")
        # Per child: its rows, then its rows without an error.
        db = self._make_db([graded, empty], counts=[1, 1, 0, 0])
        completed, failed, children = _finalize_judge_runs_by_rows(db, "eval-1")
        assert (completed, failed) == (True, True)
        assert children == [graded, empty]
        assert graded.status == "completed"
        assert graded.samples_evaluated == 1
        assert graded.error_message is None
        assert graded.completed_at is not None
        assert empty.status == "failed"
        assert empty.samples_evaluated == 0
        assert empty.error_message == (
            "no rows produced: no cell wrote a result or recorded a reason"
        )
        assert db.commit.called

    def test_zero_rows_name_the_recorded_cell_messages(self):
        empty = self._child("jr-1")
        meta = {
            "failure_details": ["annotation a1: HTTP 400: context length", "RuntimeError: boom"],
            "failures_by_reason": {"other": 2},
        }
        db = self._make_db([empty], counts=[0, 0], meta=meta)
        _finalize_judge_runs_by_rows(db, "eval-1")
        assert empty.error_message == (
            "no rows produced: annotation a1: HTTP 400: context length; RuntimeError: boom"
        )

    def test_zero_rows_fall_back_to_the_failure_buckets(self):
        empty = self._child("jr-1")
        meta = {"failures_by_reason": {"timeout": 2, "rate_limit": 1}}
        db = self._make_db([empty], counts=[0, 0], meta=meta)
        _finalize_judge_runs_by_rows(db, "eval-1")
        assert empty.error_message == "no rows produced; cells failed: rate_limit x1, timeout x2"

    def test_existing_error_message_preserved_on_failed_child(self):
        stuck = self._child("jr-1", error_message="No AI service")
        db = self._make_db([stuck], counts=[0, 0])
        _finalize_judge_runs_by_rows(db, "eval-1")
        assert stuck.status == "failed"
        assert stuck.error_message == "No AI service"

    def test_no_children_returns_empty(self):
        db = self._make_db([], counts=[])
        completed, failed, children = _finalize_judge_runs_by_rows(db, "eval-1")
        assert (completed, failed, children) == (False, False, [])


# ===========================================================================
# _row_is_terminal_error
# ===========================================================================


class TestRowIsTerminalError:
    def test_empty_or_none_is_not_terminal(self):
        assert _row_is_terminal_error(None) is False
        assert _row_is_terminal_error({}) is False

    def test_dict_with_error_is_terminal(self):
        assert _row_is_terminal_error(
            {"llm_judge": {"value": None, "error": "boom"}}
        ) is True

    def test_dict_without_error_is_not_terminal(self):
        assert _row_is_terminal_error(
            {"rouge": {"value": 0.5, "error": None}}
        ) is False

    def test_top_level_error_key_is_ignored(self):
        # The bare "error" key is skipped by the loop; a numeric metric with
        # no nested error is not terminal.
        assert _row_is_terminal_error({"error": "ignored", "rouge": 0.5}) is False


# ===========================================================================
# _normalize_field_key
# ===========================================================================


class TestNormalizeFieldKey:
    def test_none_passthrough(self):
        assert _normalize_field_key(None, is_annotation=False) is None

    def test_bare_legacy_name_unchanged(self):
        assert _normalize_field_key("loesung", is_annotation=True) == "loesung"

    def test_pipe_format_passthrough_when_already_prefixed(self):
        assert (
            _normalize_field_key("cfg|human:pred|ref", is_annotation=True)
            == "cfg|human:pred|ref"
        )

    def test_colon_legacy_converted_to_pipe(self):
        assert (
            _normalize_field_key("cfg:pred:ref", is_annotation=False)
            == "cfg|pred|ref"
        )

    def test_annotation_gets_human_prefix(self):
        assert (
            _normalize_field_key("cfg|pred|ref", is_annotation=True)
            == "cfg|human:pred|ref"
        )

    def test_model_prefix_not_double_prefixed(self):
        assert (
            _normalize_field_key("cfg|model:pred|ref", is_annotation=True)
            == "cfg|model:pred|ref"
        )

    def test_wrong_part_count_unchanged(self):
        assert (
            _normalize_field_key("a|b|c|d", is_annotation=True) == "a|b|c|d"
        )


# ===========================================================================
# _classify_cell_failure  (existing fanout test covers rate_limit/other;
# these pin the remaining buckets + message-driven paths)
# ===========================================================================


class TestClassifyCellFailureExtraBuckets:
    def test_timeout_by_class_suffix(self):
        class ReadTimeout(Exception):
            pass

        assert _classify_cell_failure(ReadTimeout("...")) == "timeout"
        assert _classify_cell_failure(TimeoutError("...")) == "timeout"

    def test_rate_limit_by_message_and_429(self):
        assert _classify_cell_failure(Exception("HTTP 429 Too Many Requests")) == "rate_limit"
        assert _classify_cell_failure(Exception("rate limit reached")) == "rate_limit"
        assert _classify_cell_failure(Exception("rate_limit exceeded")) == "rate_limit"

    def test_content_policy_by_message(self):
        assert _classify_cell_failure(Exception("content policy violation")) == "content_policy"
        assert _classify_cell_failure(Exception("content filter triggered")) == "content_policy"

    def test_quota_exceeded_by_message(self):
        assert _classify_cell_failure(Exception("quota exceeded for org")) == "quota_exceeded"
        assert _classify_cell_failure(Exception("monthly quota limit hit")) == "quota_exceeded"

    def test_unknown_message_is_other(self):
        assert _classify_cell_failure(Exception("disk full")) == "other"


# ===========================================================================
# extract_label_config_fields  (malformed XML + tag filtering branches)
# ===========================================================================


class TestExtractLabelConfigFieldsBranches:
    def test_collects_only_annotation_output_tags(self):
        cfg = """
        <View>
          <Header value="ignored"/>
          <Text name="passage" value="$text"/>
          <TextArea name="answer"/>
          <Choices name="label"><Choice value="a"/></Choices>
          <Rating name="quality"/>
          <Number name="score"/>
        </View>
        """
        fields = extract_label_config_fields(cfg)
        assert fields == ["answer", "label", "quality", "score"]

    def test_element_without_name_skipped(self):
        cfg = '<View><TextArea/><TextArea name="x"/></View>'
        assert extract_label_config_fields(cfg) == ["x"]

    def test_malformed_xml_returns_empty_without_raising(self):
        assert extract_label_config_fields("<View><not closed") == []

    def test_empty_string_returns_empty(self):
        assert extract_label_config_fields("") == []


# ===========================================================================
# _record_cell_attempt  (Redis-backed counter + fallback)
# ===========================================================================


class TestRecordCellAttempt:
    def test_returns_incremented_count_and_sets_ttl(self):
        fake_client = MagicMock()
        fake_client.incr.return_value = 2
        with patch.object(tasks_module.redis, "from_url", return_value=fake_client):
            n = _record_cell_attempt("eval-1", "cell-abc")
        assert n == 2
        fake_client.incr.assert_called_once_with(
            "benger:cell_attempts:eval-1:cell-abc"
        )
        fake_client.expire.assert_called_once_with(
            "benger:cell_attempts:eval-1:cell-abc",
            tasks_module._CELL_ATTEMPT_TTL_SECS,
        )

    def test_redis_error_falls_back_to_first_attempt(self):
        with patch.object(
            tasks_module.redis, "from_url", side_effect=RuntimeError("no redis")
        ):
            n = _record_cell_attempt("eval-1", "cell-abc")
        # Fail-open during outage: treat as first attempt (don't bail the cell).
        assert n == 1


# ===========================================================================
# _record_cell_failure_reason  (SQL UPDATE param shape)
# ===========================================================================


class TestRecordCellFailureReason:
    def test_executes_update_with_reason_and_id(self):
        db = MagicMock()
        _record_cell_failure_reason(db, "eval-9", "rate_limit")
        assert db.execute.call_count == 1
        args, _ = db.execute.call_args
        params = args[1]
        assert params == {"evaluation_id": "eval-9", "reason": "rate_limit"}
        sql = str(args[0]).lower()
        assert "failures_by_reason" in sql
        # Guarded by the same terminal-status filter as the counter bump.
        assert "status not in" in sql


# ===========================================================================
# _bump_evaluation_counters  (zero-guard short-circuit + param shape)
# ===========================================================================


class TestBumpEvaluationCounters:
    def test_all_zero_is_noop(self):
        db = MagicMock()
        _bump_evaluation_counters(
            db,
            evaluation_id="e1",
            samples_evaluated=0,
            samples_passed=0,
            samples_failed=0,
        )
        db.execute.assert_not_called()

    def test_nonzero_executes_atomic_update(self):
        db = MagicMock()
        _bump_evaluation_counters(
            db,
            evaluation_id="e1",
            samples_evaluated=3,
            samples_passed=2,
            samples_failed=1,
        )
        assert db.execute.call_count == 1
        args, _ = db.execute.call_args
        params = args[1]
        assert params == {
            "n": 3,
            "p": 2,
            "f": 1,
            "evaluation_id": "e1",
        }
        sql = str(args[0]).lower()
        assert "samples_evaluated = coalesce(samples_evaluated, 0) + :n" in sql
        assert "has_sample_results = true" in sql


# ===========================================================================
# _bulk_upsert_task_evaluations  (empty guard + RETURNING-driven math)
# ===========================================================================


class TestBulkUpsertCounts:
    def test_empty_rows_short_circuits(self):
        db = MagicMock()
        assert _bulk_upsert_task_evaluations(db, []) == (0, 0, 0, 0)
        db.execute.assert_not_called()

    def test_counts_derive_from_returning_passed(self):
        # Two rows land via RETURNING (one passed, one failed); the function
        # must report (inserted=2, passed=1, failed=1) — never the requested
        # row count.
        def fake_execute(stmt):
            result = MagicMock()
            result.fetchall.return_value = [
                types.SimpleNamespace(passed=True, inserted=True),
                types.SimpleNamespace(passed=False, inserted=True),
            ]
            return result

        db = MagicMock()
        db.execute.side_effect = fake_execute
        rows = [
            {
                "id": "11111111-1111-1111-1111-111111111111",
                "evaluation_id": "e",
                "field_name": "f|p|r",
                "metrics": {},
                "passed": True,
            }
        ]
        assert _bulk_upsert_task_evaluations(db, rows) == (2, 1, 1, 2)

    def test_a_replaced_error_row_moves_its_count_instead_of_adding_one(self):
        # A retry regrades a rate-limited cell into the same key: the row
        # replaces the earlier failed error row, which the run already
        # counted once as a failed sample. Replacements that pass move one
        # count from failed to passed; one that fails again changes no
        # counter, but every replaced row counts as written.
        def fake_execute(stmt):
            result = MagicMock()
            result.fetchall.return_value = [
                types.SimpleNamespace(passed=True, inserted=False),
                types.SimpleNamespace(passed=False, inserted=False),
                types.SimpleNamespace(passed=False, inserted=True),
            ]
            return result

        db = MagicMock()
        db.execute.side_effect = fake_execute
        rows = [
            {
                "id": "11111111-1111-1111-1111-111111111111",
                "evaluation_id": "e",
                "field_name": "f|p|r",
                "metrics": {},
                "passed": True,
            }
        ]
        assert _bulk_upsert_task_evaluations(db, rows) == (1, 1, 0, 3)


# ===========================================================================
# get_supported_metrics  (task: success specific / success all / error)
# ===========================================================================


class TestGetSupportedMetricsTask:
    def test_specific_task_type(self):
        reg = MagicMock()
        reg.get_supported_metrics.return_value = ["bleu", "rouge"]
        with patch.object(tasks_module, "evaluator_registry", reg):
            out = get_supported_metrics("text_generation")
        assert out["status"] == "success"
        assert out["task_type"] == "text_generation"
        assert out["metrics"] == ["bleu", "rouge"]

    def test_all_task_types(self):
        reg = MagicMock()
        reg.get_supported_task_types.return_value = ["a", "b"]
        reg.get_supported_metrics.side_effect = lambda t: [f"{t}_metric"]
        with patch.object(tasks_module, "evaluator_registry", reg):
            out = get_supported_metrics()
        assert out["status"] == "success"
        assert out["supported_task_types"] == ["a", "b"]
        assert out["metrics_by_task_type"] == {"a": ["a_metric"], "b": ["b_metric"]}

    def test_error_path(self):
        reg = MagicMock()
        reg.get_supported_metrics.side_effect = RuntimeError("registry down")
        with patch.object(tasks_module, "evaluator_registry", reg):
            out = get_supported_metrics("text_generation")
        assert out["status"] == "error"
        assert "registry down" in out["message"]


# ===========================================================================
# finalize_evaluation_run  (chord callback early-return branches)
# ===========================================================================


class _EvalFakeQuery:
    def __init__(self, first=None):
        self._first = first

    def filter(self, *a, **k):
        return self

    def first(self):
        return self._first


class _EvalFakeSession:
    def __init__(self, evaluation):
        self._evaluation = evaluation
        self.commits = 0
        self.rollbacks = 0
        self.closed = False

    def query(self, model):
        return _EvalFakeQuery(first=self._evaluation)

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1

    def close(self):
        self.closed = True


class TestFinalizeEvaluationRunEarlyReturns:
    def test_evaluation_not_found(self):
        session = _EvalFakeSession(evaluation=None)
        with patch.object(tasks_module, "SessionLocal", return_value=session):
            out = finalize_evaluation_run(None, "eval-missing")
        assert out == {"status": "skipped", "reason": "evaluation_not_found"}
        assert session.closed is True

    @pytest.mark.parametrize("terminal", ["completed", "failed", "cancelled"])
    def test_already_terminal_is_noop(self, terminal):
        ev = types.SimpleNamespace(id="eval-1", status=terminal)
        session = _EvalFakeSession(evaluation=ev)
        with patch.object(tasks_module, "SessionLocal", return_value=session):
            out = finalize_evaluation_run(None, "eval-1")
        assert out["status"] == "noop"
        assert out["reason"] == "already_terminal"
        assert out["current_status"] == terminal
        # No mutation/commit on a terminal re-entry.
        assert session.commits == 0
        assert session.closed is True


class TestBuildMultidimJudgeRowMetricsEvidence:
    def test_rubric_evidence_fields_survive_per_step(self):
        """llm_judge_rubric steps carry evidence / evidence_verified /
        model_score; the batch builder persists them (control chars
        scrubbed) and adds no top-level details key."""
        multidim = {
            "scores": {
                "s01": {
                    "score": 0.0,
                    "max": 2.0,
                    "reason": "angesprochen [Punkte nicht vergeben]",
                    "evidence": "Zitat\x00 aus der Bearbeitung",
                    "evidence_verified": False,
                    "model_score": 1.5,
                },
                "s02": {
                    "score": 1.0,
                    "max": 1.0,
                    "reason": "ok",
                    "evidence": "echtes Zitat",
                    "evidence_verified": True,
                    "model_score": 1.0,
                },
            },
            "total_score": 1.0,
            "total_max": 3.0,
            "overall_assessment": "",
            "_call_metadata": {},
            "_raw_output": "",
        }
        metrics, value = _build_multidim_judge_row_metrics(multidim, "llm_judge_rubric", None)
        details = metrics["llm_judge_rubric"]["details"]
        assert details["scores"]["s01"] == {
            "score": 0.0,
            "max": 2.0,
            "reason": "angesprochen [Punkte nicht vergeben]",
            "evidence": "Zitat aus der Bearbeitung",
            "evidence_verified": False,
            "model_score": 1.5,
        }
        assert details["scores"]["s02"]["evidence_verified"] is True
        assert set(details) == {
            "scores", "total_score", "total_max", "overall_assessment",
            "call_metadata",
        }
        assert details["total_score"] == 1.0
        assert value == pytest.approx(1 / 3)
