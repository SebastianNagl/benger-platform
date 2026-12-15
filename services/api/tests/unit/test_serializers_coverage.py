"""
Unit tests for routers/projects/serializers.py — coverage for uncovered branches.

Tests serialize_task, serialize_annotation, serialize_generation,
serialize_task_evaluation, serialize_evaluation_run, build_judge_model_lookup,
build_evaluation_indexes.
"""

from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock


def _mock_dt():
    return datetime(2026, 1, 15, 12, 0, 0)


class TestIsoformat:
    def test_with_datetime(self):
        from routers.projects.serializers import _isoformat
        dt = _mock_dt()
        assert _isoformat(dt) == dt.isoformat()

    def test_with_none(self):
        from routers.projects.serializers import _isoformat
        assert _isoformat(None) is None


class TestSerializeTask:
    def _mock_task(self, **overrides):
        defaults = {
            "id": "t1", "inner_id": 1, "title": None, "data": {"text": "hello"},
            "meta": {}, "is_labeled": False,
            "created_at": _mock_dt(), "updated_at": _mock_dt(),
            "project_id": "p1", "created_by": "u1", "updated_by": None,
            "total_annotations": 0, "cancelled_annotations": 0,
            "comment_count": 0, "unresolved_comment_count": 0,
            "last_comment_updated_at": None, "comment_authors": None,
            "file_upload_id": None, "source_task_id": "origin-t1",
            "window_mode": None, "window_start_at": None, "window_end_at": None,
            "time_limit_mode": None, "time_limit_seconds": None,
        }
        defaults.update(overrides)
        return SimpleNamespace(**defaults)

    def test_data_mode(self):
        from routers.projects.serializers import serialize_task
        task = self._mock_task()
        d = serialize_task(task, mode="data")
        assert d["id"] == "t1"
        assert d["title"] is None
        assert "project_id" not in d

    def test_full_mode(self):
        from routers.projects.serializers import serialize_task
        task = self._mock_task()
        d = serialize_task(task, mode="full", total_generations=5)
        assert d["project_id"] == "p1"
        assert d["total_generations"] == 5
        assert d["created_by"] == "u1"


class TestSerializeAnnotation:
    def _mock_ann(self, **overrides):
        defaults = {
            "id": "a1", "result": [{"type": "choices"}],
            "completed_by": "u1",
            "created_at": _mock_dt(), "updated_at": _mock_dt(),
            "was_cancelled": False, "ground_truth": False,
            "lead_time": 10.5, "active_duration_ms": 5000,
            "focused_duration_ms": 4000, "tab_switches": 2,
            "task_id": "t1", "project_id": "p1", "draft": None,
            "prediction_scores": None,
            # Round-trip fields added in the export-fidelity audit.
            "auto_submitted": False, "instruction_variant": None,
            "ai_assisted": False, "reviewed_by": None, "reviewed_at": None,
            "review_result": None, "review_annotation": None,
            "review_comment": None,
            "withdrawn_at": None, "withdrawn_by": None, "withdrawal_reason": None,
            "original_result": None,
        }
        defaults.update(overrides)
        return SimpleNamespace(**defaults)

    def test_data_mode_no_questionnaire(self):
        from routers.projects.serializers import serialize_annotation
        ann = self._mock_ann()
        d = serialize_annotation(ann, mode="data")
        assert d["questionnaire_response"] is None

    def test_data_mode_with_questionnaire(self):
        from routers.projects.serializers import serialize_annotation
        ann = self._mock_ann()
        qr = SimpleNamespace(result={"q1": "A"}, config_hash=None, created_at=_mock_dt())
        d = serialize_annotation(ann, mode="data", questionnaire_response=qr)
        assert d["questionnaire_response"]["result"] == {"q1": "A"}
        assert d["questionnaire_response"]["config_hash"] is None

    def test_full_mode(self):
        from routers.projects.serializers import serialize_annotation
        ann = self._mock_ann()
        d = serialize_annotation(ann, mode="full")
        assert d["task_id"] == "t1"
        assert d["project_id"] == "p1"
        assert "questionnaire_response" not in d


class TestSerializeGeneration:
    def _mock_gen(self, **overrides):
        defaults = {
            "id": "g1", "model_id": "gpt-4", "response_content": "answer", "reasoning": None,
            "case_data": {"q": "question"}, "created_at": _mock_dt(),
            "response_metadata": {}, "generation_id": "gen-1",
            "task_id": "t1", "usage_stats": {}, "status": "completed",
            "error_message": None,
            # Round-trip parse + label-config snapshot fields.
            "parse_status": "pending", "parse_error": None,
            "parsed_annotation": None, "parse_metadata": None,
            "label_config_version": None, "label_config_snapshot": None,
            # Run index and per-call telemetry (full mode).
            "run_index": 1, "seed": 7, "finish_reason": "stop",
            "truncated": False, "refusal": False, "error_type": None,
            "latency_ms": 900, "input_tokens": 100, "output_tokens": 40,
        }
        defaults.update(overrides)
        return SimpleNamespace(**defaults)

    def test_data_mode(self):
        from routers.projects.serializers import serialize_generation
        gen = self._mock_gen()
        d = serialize_generation(gen, mode="data")
        assert d["evaluations"] == []
        assert "generation_id" not in d

    def test_data_mode_with_evaluations(self):
        from routers.projects.serializers import serialize_generation
        gen = self._mock_gen()
        evals = [{"metric": "bleu", "score": 0.8}]
        d = serialize_generation(gen, mode="data", evaluations=evals)
        assert d["evaluations"] == evals

    def test_full_mode(self):
        from routers.projects.serializers import serialize_generation
        gen = self._mock_gen()
        d = serialize_generation(gen, mode="full")
        assert d["generation_id"] == "gen-1"
        assert d["task_id"] == "t1"
        assert "evaluations" not in d


class TestSerializeTaskEvaluation:
    def _mock_te(self, **overrides):
        defaults = {
            "id": "te1", "annotation_id": "a1", "field_name": "answer",
            "answer_type": "text", "ground_truth": "ref",
            "prediction": "pred", "metrics": {"accuracy": 0.9},
            "passed": True, "confidence_score": 0.95,
            "error_message": None, "processing_time_ms": 100,
            "created_at": _mock_dt(), "evaluation_id": "ev1",
            "task_id": "t1", "generation_id": "g1",
            # Round-trip judge-prompt provenance.
            "judge_prompts_used": None,
            "raw_reasoning": None,
            "judge_run_id": None,
            # PR #112 exposed task_evaluation.created_by in the serializer
            # (grader user_id for korrektur / LLM-judge rows). The fake
            # needs the attribute or serializer raises AttributeError.
            "created_by": "u1",
            # Same story for the per-config linkage the serializer now
            # exports so a re-import keeps per-config selectability.
            "evaluation_config_id": "cfg1",
            # The judge's raw answer and per-call telemetry (full mode).
            "raw_output": '{"score": 1}', "seed": None, "finish_reason": "stop",
            "truncated": False, "refusal": False, "error_type": None,
            "latency_ms": 1200, "input_tokens": 300, "output_tokens": 60,
            "updated_at": None,
        }
        defaults.update(overrides)
        return SimpleNamespace(**defaults)

    def test_data_mode_basic(self):
        from routers.projects.serializers import serialize_task_evaluation
        te = self._mock_te()
        d = serialize_task_evaluation(te, mode="data")
        assert d["evaluation_run_id"] == "ev1"
        assert d["evaluated_model"] is None  # No eval_run provided

    def test_data_mode_with_eval_run(self):
        from routers.projects.serializers import serialize_task_evaluation
        te = self._mock_te()
        eval_run = SimpleNamespace(model_id="gpt-4")
        d = serialize_task_evaluation(te, mode="data", eval_run=eval_run)
        assert d["evaluated_model"] == "gpt-4"

    def test_data_mode_with_judge_model_lookup(self):
        from routers.projects.serializers import serialize_task_evaluation
        te = self._mock_te(judge_run_id="jr-1")
        lookup = {"jr-1": "claude-3"}
        d = serialize_task_evaluation(te, mode="data", judge_model_lookup=lookup)
        assert d["judge_model"] == "claude-3"

    def test_data_mode_no_judge_run_id(self):
        from routers.projects.serializers import serialize_task_evaluation
        te = self._mock_te(judge_run_id=None)
        d = serialize_task_evaluation(te, mode="data", judge_model_lookup={"jr-1": "claude-3"})
        assert d["judge_model"] is None

    def test_full_mode(self):
        from routers.projects.serializers import serialize_task_evaluation
        te = self._mock_te()
        d = serialize_task_evaluation(te, mode="full")
        assert d["evaluation_id"] == "ev1"
        assert d["task_id"] == "t1"
        assert d["generation_id"] == "g1"
        assert "evaluation_run_id" not in d


class TestSerializeEvaluationRun:
    def _mock_er(self, **overrides):
        defaults = {
            "id": "er1", "model_id": "gpt-4",
            "evaluation_type_ids": ["bleu"], "metrics": {"bleu": 0.8},
            "status": "completed", "samples_evaluated": 100,
            "created_at": _mock_dt(), "completed_at": _mock_dt(),
            "project_id": "p1", "task_id": "t1",
            "eval_metadata": {}, "error_message": None,
            "has_sample_results": True, "created_by": "u1",
        }
        defaults.update(overrides)
        return SimpleNamespace(**defaults)

    def test_data_mode(self):
        from routers.projects.serializers import serialize_evaluation_run
        er = self._mock_er()
        d = serialize_evaluation_run(er, mode="data")
        assert d["has_sample_results"] == True  # noqa: E712
        assert d["created_by"] == "u1"
        assert "project_id" not in d

    def test_full_mode(self):
        from routers.projects.serializers import serialize_evaluation_run
        er = self._mock_er()
        d = serialize_evaluation_run(er, mode="full")
        assert d["project_id"] == "p1"
        assert d["task_id"] == "t1"
        # Without it an imported run's detail page never loads its samples.
        assert d["has_sample_results"] is True


class TestBuildJudgeModelLookup:
    """Coverage for build_judge_model_lookup.

    PR #79a3cf0 rewrote this helper: it now reads judge_model_id per-row
    directly from `evaluation_judge_runs` (one row per (run, judge_model,
    run_index)) and returns ``{judge_run_id: judge_model_id}``. The
    previous (run_id, config_id) -> judge_model lookup keyed off
    eval_metadata and silently collapsed multi-judge configs.
    """

    def test_empty_runs(self):
        from routers.projects.serializers import build_judge_model_lookup
        db = MagicMock()
        assert build_judge_model_lookup([], db) == {}
        db.query.assert_not_called()

    def test_single_judge_run_round_trips(self):
        from routers.projects.serializers import build_judge_model_lookup
        er = SimpleNamespace(id="er1")
        ejr = SimpleNamespace(id="jr1", judge_model_id="claude-3")
        db = MagicMock()
        db.query.return_value.filter.return_value.all.return_value = [ejr]

        assert build_judge_model_lookup([er], db) == {"jr1": "claude-3"}

    def test_multi_judge_run_distinct_models(self):
        from routers.projects.serializers import build_judge_model_lookup
        # One evaluation run with multiple judge runs (multi-judge config).
        er = SimpleNamespace(id="er1")
        rows = [
            SimpleNamespace(id="jr1", judge_model_id="claude-3"),
            SimpleNamespace(id="jr2", judge_model_id="gpt-4"),
            SimpleNamespace(id="jr3", judge_model_id="gemini-pro"),
        ]
        db = MagicMock()
        db.query.return_value.filter.return_value.all.return_value = rows

        result = build_judge_model_lookup([er], db)
        assert result == {"jr1": "claude-3", "jr2": "gpt-4", "jr3": "gemini-pro"}

    def test_judge_model_id_none_round_trips(self):
        from routers.projects.serializers import build_judge_model_lookup
        # Non-LLM-judge metrics (bleu/rouge/etc.) carry judge_model_id=None
        # per migration 042/043 backfill — must round-trip as None.
        er = SimpleNamespace(id="er1")
        ejr = SimpleNamespace(id="jr1", judge_model_id=None)
        db = MagicMock()
        db.query.return_value.filter.return_value.all.return_value = [ejr]

        assert build_judge_model_lookup([er], db) == {"jr1": None}

    def test_no_judge_runs_for_runs(self):
        from routers.projects.serializers import build_judge_model_lookup
        # Run exists but produced no EvaluationJudgeRun rows — must not crash.
        er = SimpleNamespace(id="er1")
        db = MagicMock()
        db.query.return_value.filter.return_value.all.return_value = []

        assert build_judge_model_lookup([er], db) == {}


class TestBuildEvaluationIndexes:
    def test_empty(self):
        from routers.projects.serializers import build_evaluation_indexes
        te_by_task, te_by_gen = build_evaluation_indexes([])
        assert te_by_task == {}
        assert te_by_gen == {}

    def test_single_evaluation_with_generation(self):
        from routers.projects.serializers import build_evaluation_indexes
        te = SimpleNamespace(task_id="t1", generation_id="g1")
        te_by_task, te_by_gen = build_evaluation_indexes([te])
        assert "t1" in te_by_task
        assert "g1" in te_by_gen

    def test_evaluation_without_generation(self):
        from routers.projects.serializers import build_evaluation_indexes
        te = SimpleNamespace(task_id="t1", generation_id=None)
        te_by_task, te_by_gen = build_evaluation_indexes([te])
        assert "t1" in te_by_task
        assert te_by_gen == {}

    def test_multiple_evaluations_same_task(self):
        from routers.projects.serializers import build_evaluation_indexes
        te1 = SimpleNamespace(task_id="t1", generation_id="g1")
        te2 = SimpleNamespace(task_id="t1", generation_id="g2")
        te_by_task, te_by_gen = build_evaluation_indexes([te1, te2])
        assert len(te_by_task["t1"]) == 2
        assert len(te_by_gen["g1"]) == 1
        assert len(te_by_gen["g2"]) == 1

    def test_multiple_tasks(self):
        from routers.projects.serializers import build_evaluation_indexes
        te1 = SimpleNamespace(task_id="t1", generation_id="g1")
        te2 = SimpleNamespace(task_id="t2", generation_id="g2")
        te_by_task, te_by_gen = build_evaluation_indexes([te1, te2])
        assert "t1" in te_by_task
        assert "t2" in te_by_task
