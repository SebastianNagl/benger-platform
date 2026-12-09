"""Method groups and research data (``services/shared/evaluation_methods.py``)."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from evaluation_methods import (
    build_method_selection,
    project_configs,
    teacher_current_rows,
    teacher_rows,
)

pytestmark = pytest.mark.unit

A = {"id": "judge-a", "metric": "llm_judge_custom", "display_name": "Score (model A)"}
B = {"id": "judge-b", "metric": "llm_judge_custom", "display_name": "Score (model B)"}
C = {"id": "bleu-1", "metric": "bleu", "display_name": "BLEU"}


def test_without_groups_every_config_is_official():
    sel = build_method_selection([A, B, C])
    assert sel.groups == {}
    assert all(sel.is_official(c["id"]) for c in (A, B, C))
    assert sel.default_research_config_ids() == set()
    assert sel.method_key("judge-a") == "judge-a"


def test_group_first_config_is_the_default_official():
    sel = build_method_selection(
        [A, B, C], {"groups": {"score": {"config_ids": ["judge-a", "judge-b"]}}}
    )
    assert sel.groups == {"score": ["judge-a", "judge-b"]}
    assert sel.is_official("judge-a") and not sel.is_official("judge-b")
    assert sel.is_official("bleu-1")
    assert sel.default_research_config_ids() == {"judge-b"}
    assert sel.method_key("judge-b") == "group:score"


def test_official_answer_and_label_reach_the_public_shape():
    sel = build_method_selection(
        [A, B],
        {
            "groups": {"score": {"config_ids": ["judge-a", "judge-b"], "label": "Score"}},
            "official": {"score": "judge-b"},
        },
    )
    assert sel.official_config("score") == "judge-b"
    public = sel.to_public({"judge-a": "Score (model A)", "judge-b": "Score (model B)"})
    assert public["groups"] == [
        {
            "key": "score",
            "method_key": "group:score",
            "label": "Score",
            "config_ids": ["judge-a", "judge-b"],
            "default_official_config_id": "judge-b",
        }
    ]
    assert public["research_config_ids"] == ["judge-a"]


def test_static_config_fields_do_not_group():
    sel = build_method_selection(
        [
            dict(A, method_group="score", method_official=True),
            dict(B, method_group="score"),
            dict(C, research_only=True),
        ]
    )
    assert sel.groups == {}
    assert sel.research_only == set()
    assert all(sel.is_official(c["id"]) for c in (A, B, C))


def test_research_only_answer():
    sel = build_method_selection([A, C], {"research_only": ["bleu-1"]})
    assert not sel.is_official("bleu-1")
    assert sel.default_research_config_ids() == {"bleu-1"}


def test_hook_answer_groups_and_per_user_official():
    answer = {
        "groups": {"score": {"config_ids": ["judge-b", "judge-a", "unknown"], "label": "Score"}},
        "official": {"score": "judge-b"},
        "official_by_user": {"u-free": {"score": "judge-a"}, "u-bad": {"score": "unknown"}},
        "research_only": ["bleu-1", "nope"],
    }
    sel = build_method_selection([A, B, C], answer)
    # Members keep the configs' own order; unknown ids are dropped.
    assert sel.groups == {"score": ["judge-a", "judge-b"]}
    assert sel.labels == {"score": "Score"}
    assert sel.is_official("judge-b") and not sel.is_official("judge-a")
    assert sel.is_official("judge-a", "u-free") and not sel.is_official("judge-b", "u-free")
    # An answer naming an unknown config falls back to the default.
    assert sel.is_official("judge-b", "u-bad")
    assert sel.research_only == {"bleu-1"}


def test_a_config_belongs_to_one_group_and_one_config_is_no_group():
    sel = build_method_selection(
        [A, B, C],
        {
            "groups": {
                "first": {"config_ids": ["judge-a", "judge-b"]},
                "second": {"config_ids": ["judge-b", "bleu-1"]},
            }
        },
    )
    # "second" keeps only bleu-1, which is no group.
    assert sel.groups == {"first": ["judge-a", "judge-b"]}
    assert sel.is_official("bleu-1")


def test_disabled_configs_and_junk_are_ignored():
    sel = build_method_selection(
        [A, dict(B, enabled=False), "junk", {"metric": "x"}],
        {"groups": {"g": {"config_ids": ["judge-a", "judge-b"]}}},
    )
    assert sel.config_ids == ["judge-a"]
    assert sel.groups == {}


def test_an_answer_that_is_not_a_dict_groups_nothing():
    sel = build_method_selection([A, B], "not a dict")
    assert sel.groups == {} and sel.research_only == set()


def test_project_configs():
    class P:
        evaluation_config = {"evaluation_configs": [A, dict(B, enabled=False)]}

    assert [c["id"] for c in project_configs(P())] == ["judge-a"]
    assert project_configs(object()) == []


# --------------------------------------------------------------------------- #
# teacher_current_rows: the score a teacher view shows per method and subject.
# --------------------------------------------------------------------------- #
D = {"id": "judge-d", "metric": "llm_judge_custom", "display_name": "Score (model D)"}
GROUPED = {"groups": {"score": {"config_ids": ["judge-a", "judge-b", "judge-d"]}}}


def _row(
    row_id,
    config_id,
    *,
    annotation="ann-1",
    generation=None,
    score=0.5,
    ref="task.musterloesung",
    created_at=None,
):
    return {
        "id": row_id,
        "task_id": "task-1",
        "annotation_id": None if generation else annotation,
        "generation_id": generation,
        "evaluation_config_id": config_id,
        "field_name": f"{config_id}|human:loesung|{ref}",
        "metrics": {"llm_judge_custom": score} if score is not None else {"error": "boom"},
        "created_at": created_at,
    }


def test_teacher_rows_without_a_group_keep_every_config():
    sel = build_method_selection([A, B, C])
    rows = [_row("r-a", "judge-a"), _row("r-b", "judge-b"), _row("r-c", "bleu-1", score=None)]
    assert teacher_current_rows(sel, rows, {"ann-1": "u-1"}) == {
        "r-a": None, "r-b": None, "r-c": None,
    }


def test_teacher_rows_take_the_official_config_when_it_has_a_score():
    sel = build_method_selection([A, B, D, C], GROUPED)
    rows = [_row("r-a", "judge-a"), _row("r-b", "judge-b"), _row("r-c", "bleu-1")]
    assert teacher_current_rows(sel, rows, {"ann-1": "u-1"}) == {"r-a": None, "r-c": None}


def test_teacher_rows_fall_back_to_another_config_of_the_group():
    # The per-account answer makes judge-a official for u-1, but judge-a
    # graded only u-1's other answer (ann-2): judge-b stands in on ann-1.
    answer = dict(GROUPED, official_by_user={"u-1": {"score": "judge-a"}})
    sel = build_method_selection([A, B, D], answer)
    rows = [
        _row("r-b1", "judge-b", annotation="ann-1"),
        _row("r-a2", "judge-a", annotation="ann-2"),
        _row("r-b2", "judge-b", annotation="ann-2"),
    ]
    assert teacher_current_rows(sel, rows, {"ann-1": "u-1", "ann-2": "u-1"}) == {
        "r-b1": "judge-a",
        "r-a2": None,
    }


def test_teacher_rows_fall_back_in_group_order_and_over_a_failed_official():
    sel = build_method_selection([A, B, D], dict(GROUPED, official={"score": "judge-d"}))
    rows = [
        _row("r-d", "judge-d", score=None),  # the official grading failed
        _row("r-b", "judge-b"),
        _row("r-a", "judge-a"),
    ]
    # judge-a comes first in the group's config order.
    assert teacher_current_rows(sel, rows, {}) == {"r-a": "judge-d"}


def test_teacher_rows_keep_the_official_failure_when_no_config_has_a_score():
    sel = build_method_selection([A, B, D], GROUPED)
    rows = [_row("r-a", "judge-a", score=None), _row("r-b", "judge-b", score=None)]
    assert teacher_current_rows(sel, rows, {"ann-1": "u-1"}) == {"r-a": None}
    # No row of any config of the group: nothing to show.
    assert teacher_current_rows(sel, [], {}) == {}


def test_teacher_rows_never_take_a_research_only_config():
    answer = dict(GROUPED, research_only=["judge-b"])
    sel = build_method_selection([A, B, D], answer)
    rows = [_row("r-b", "judge-b"), _row("r-d", "judge-d")]
    assert teacher_current_rows(sel, rows, {}) == {"r-d": "judge-a"}


def test_teacher_rows_decide_per_subject_and_use_the_default_for_generations():
    answer = dict(GROUPED, official_by_user={"u-2": {"score": "judge-b"}})
    sel = build_method_selection([A, B, D], answer)
    rows = [
        _row("g-a", "judge-a", generation="gen-1"),
        _row("g-b", "judge-b", generation="gen-1"),
        _row("g2-b", "judge-b", generation="gen-2"),
        _row("u2-a", "judge-a", annotation="ann-2"),
        _row("u2-b", "judge-b", annotation="ann-2"),
    ]
    assert teacher_current_rows(sel, rows, {"ann-2": "u-2"}) == {
        "g-a": None,
        "g2-b": "judge-a",
        "u2-b": None,
    }


def test_teacher_rows_accept_a_custom_score_test():
    sel = build_method_selection([A, B, D], GROUPED)
    rows = [_row("r-a", "judge-a", score=0.0), _row("r-b", "judge-b", score=0.7)]
    shown = teacher_current_rows(
        sel, rows, {}, has_score=lambda r: (r["metrics"].get("llm_judge_custom") or 0) > 0
    )
    assert shown == {"r-b": "judge-a"}


PER_REF = ["task.musterloesung", "task.bewertungsbogen"]


def _per_ref_configs(*config_ids):
    # A metric that grades once per reference field (two reference fields).
    return {
        cid: {"id": cid, "metric": "bleu", "prediction_fields": ["human:loesung"],
              "reference_fields": PER_REF}
        for cid in config_ids
    }


def test_teacher_rows_choose_the_config_per_reference_field():
    # judge-a (official) scored ref musterloesung and failed on
    # bewertungsbogen; judge-b scored both. Each reference field is its own
    # cell: musterloesung shows judge-a, bewertungsbogen judge-b standing in.
    sel = build_method_selection([A, B, D], GROUPED)
    configs = _per_ref_configs("judge-a", "judge-b", "judge-d")
    rows = [
        _row("a-m", "judge-a", ref="task.musterloesung"),
        _row("a-b", "judge-a", ref="task.bewertungsbogen", score=None),
        _row("b-m", "judge-b", ref="task.musterloesung"),
        _row("b-b", "judge-b", ref="task.bewertungsbogen"),
    ]
    assert teacher_current_rows(sel, rows, {}, configs) == {"a-m": None, "b-b": "judge-a"}


def test_teacher_rows_let_a_once_per_prediction_row_cover_every_reference_field():
    # judge-a grades once per prediction field (one reference field, so its
    # cell has reference part ""), judge-b per reference field.
    sel = build_method_selection([A, B, D], GROUPED)
    configs = _per_ref_configs("judge-b", "judge-d")
    configs["judge-a"] = {"id": "judge-a", "metric": "bleu",
                          "prediction_fields": ["human:loesung"],
                          "reference_fields": ["task.musterloesung"]}
    rows = [
        _row("a", "judge-a"),
        _row("b-m", "judge-b", ref="task.musterloesung"),
        _row("b-b", "judge-b", ref="task.bewertungsbogen"),
    ]
    # The official row with a score covers both reference fields.
    assert teacher_current_rows(sel, rows, {}, configs) == {"a": None}
    # When it failed, judge-b stands in on each reference field.
    rows[0] = _row("a", "judge-a", score=None)
    assert teacher_current_rows(sel, rows, {}, configs) == {
        "b-m": "judge-a", "b-b": "judge-a",
    }


def test_teacher_rows_with_history_follow_the_config_that_supplies_the_cell():
    from datetime import datetime, timezone

    def at(day):
        return datetime(2026, 11, day, tzinfo=timezone.utc)

    sel = build_method_selection([A, B, D], GROUPED)
    rows = [
        # ann-1: judge-a (official) only failed, judge-b graded twice.
        _row("a1-old", "judge-a", score=None, created_at=at(1)),
        _row("a1-new", "judge-a", score=None, created_at=at(2)),
        _row("b1-old", "judge-b", score=0.4, created_at=at(1)),
        _row("b1-new", "judge-b", score=0.6, created_at=at(2)),
        # ann-2: judge-a scored, so judge-b's rows stay research data.
        _row("a2-old", "judge-a", annotation="ann-2", score=0.3, created_at=at(1)),
        _row("a2-new", "judge-a", annotation="ann-2", score=0.9, created_at=at(2)),
        _row("b2", "judge-b", annotation="ann-2", created_at=at(2)),
    ]
    assert teacher_rows(sel, rows, {}) == {
        "b1-old": "judge-a",
        "b1-new": "judge-a",
        "a2-old": None,
        "a2-new": None,
    }
    # On current rows only it is teacher_current_rows.
    current = [r for r in rows if r["id"] in {"a1-new", "b1-new", "a2-new", "b2"}]
    assert teacher_rows(sel, current, {}) == teacher_current_rows(sel, current, {})


class TestGapFillingRowIds:
    """``gap_filling_row_ids`` (core 2.101): a plain batch row is a student's
    grade only where it fills a gap with an enabled official config the tier
    selection keeps for the answer's author. Two tier configs of one method group
    (``free`` official for ``alice``, ``paid`` for ``bob``) and a research
    config; the batch path grades all three."""

    T0 = datetime(2026, 12, 1, 9, tzinfo=timezone.utc)
    CONFIGS = [
        {"id": cid, "metric": "llm_judge_custom", "prediction_fields": ["human:loesung"],
         "reference_fields": ["task.musterloesung"]}
        for cid in ("free", "paid", "research")
    ]
    ANSWER = {
        "groups": {"tier": {"config_ids": ["free", "paid"]}},
        "official": {"tier": "free"},
        "official_by_user": {"bob": {"tier": "paid"}},
        "research_only": ["research"],
    }

    def _project(self):
        return SimpleNamespace(evaluation_config={"evaluation_configs": self.CONFIGS})

    def _row(self, rid, config, origin, *, ann="a1", user="alice", minutes=0, score=0.5):
        metrics = {"llm_judge_custom": {"value": score}} if score is not None else {
            "llm_judge_custom": {"value": None, "error": "failed"}}
        return {
            "id": rid, "task_id": "t1", "annotation_id": ann, "generation_id": None,
            "field_name": f"{config}|human:loesung|task.musterloesung",
            "evaluation_config_id": config, "metrics": metrics, "grading_origin": origin,
            "created_at": self.T0 + timedelta(minutes=minutes), "completed_by": user,
        }

    def _ids(self, rows, answer=ANSWER, run_ids=None):
        from evaluation_methods import gap_filling_row_ids

        if run_ids is None:
            run_ids = [r["id"] for r in rows if r["grading_origin"] == "batch"]
        return gap_filling_row_ids(None, self._project(), rows, run_ids, answer)

    def test_an_ungraded_answer_is_filled_only_by_the_authors_official_tier(self):
        rows = [
            self._row("free", "free", "batch", minutes=5),
            self._row("paid", "paid", "batch", minutes=5),
            self._row("research", "research", "batch", minutes=5),
            self._row("bob-free", "free", "batch", ann="a2", user="bob", minutes=5),
            self._row("bob-paid", "paid", "batch", ann="a2", user="bob", minutes=5),
        ]
        assert self._ids(rows) == {"free", "bob-paid"}

    def test_an_answer_graded_on_submit_by_one_tier_has_no_gap(self):
        rows = [
            self._row("submit", "free", "submit"),
            self._row("free", "free", "batch", minutes=5),
            self._row("paid", "paid", "batch", minutes=5),
            self._row("research", "research", "batch", minutes=5),
        ]
        assert self._ids(rows) == set()
        # The author's official tier changed to the one that did not grade
        # on submit: the group still has a result, so still no gap.
        answer = {**self.ANSWER, "official_by_user": {"alice": {"tier": "paid"}}}
        assert self._ids(rows, answer) == set()

    def test_a_failed_grading_on_submit_leaves_the_gap(self):
        rows = [
            self._row("submit", "free", "submit", score=None),
            self._row("free", "free", "batch", minutes=5),
            self._row("paid", "paid", "batch", minutes=5),
        ]
        assert self._ids(rows) == {"free"}

    def test_without_a_method_selection_every_config_is_its_own_method(self):
        rows = [
            self._row("free", "free", "batch", minutes=5),
            self._row("research", "research", "batch", minutes=5),
        ]
        assert self._ids(rows, None) == {"free", "research"}

    def test_an_earlier_gap_fill_keeps_the_gap_closed(self):
        rows = [
            self._row("fill", "free", "gap_fill"),
            self._row("free", "free", "batch", minutes=5),
        ]
        assert self._ids(rows) == set()

    def test_the_oldest_row_of_the_run_fills_the_gap(self):
        rows = [
            self._row("b", "free", "batch", minutes=5),
            self._row("a", "free", "batch", minutes=5),
            self._row("late", "free", "batch", minutes=9),
        ]
        assert self._ids(rows) == {"a"}

    def test_only_rows_of_the_run_fill_a_gap(self):
        rows = [
            self._row("older-run", "paid", "batch"),
            self._row("this-run", "free", "batch", minutes=5),
        ]
        assert self._ids(rows, run_ids=["this-run"]) == {"this-run"}

    def test_a_row_its_writer_holds_fills_no_gap(self):
        """A draft its own writer stored (an overlay judge that holds by
        itself) is not the platform's hold: nobody is offered to release it
        as a grade."""
        for review in ({"status": "draft", "reason": "own"}, {"status": "draft"}):
            row = self._row("held", "free", "batch", minutes=5)
            row["metrics"]["llm_judge_custom"]["details"] = {"review": review}
            assert self._ids([row]) == set()

    def test_rows_held_before_the_project_switched_to_immediate_fill_the_gap(self):
        """The rows were held while the project reviewed; it is immediate by
        the time the run finalizes. The platform's hold still disqualifies
        no row, so the teacher can release the gap-filling draft."""
        rows = [
            self._held(self._row("free", "free", "batch", minutes=5)),
            self._held(self._row("research", "research", "batch", minutes=5)),
        ]
        assert self._ids(rows) == {"free"}

    def _review_ids(self, rows, answer=ANSWER):
        from evaluation_methods import gap_filling_row_ids

        project = SimpleNamespace(
            evaluation_config={"evaluation_configs": self.CONFIGS}, grading_release_mode="review"
        )
        run_ids = [r["id"] for r in rows if r["grading_origin"] == "batch"]
        return gap_filling_row_ids(None, project, rows, run_ids, answer)

    @staticmethod
    def _held(row):
        row["metrics"]["llm_judge_custom"]["details"] = {"review": {"status": "draft", "reason": "held"}}
        return row

    def test_in_a_review_project_a_held_batch_row_fills_the_gap(self):
        """In a review project every row waits for the teacher: the
        project's hold does not keep a row from filling a gap, so the
        teacher's release can make it the grade. The tier, official-config,
        oldest-row and no-other-result checks still apply."""
        rows = [
            self._held(self._row("free", "free", "batch", minutes=5)),
            self._held(self._row("free-late", "free", "batch", minutes=9)),
            self._held(self._row("paid", "paid", "batch", minutes=5)),
            self._held(self._row("research", "research", "batch", minutes=5)),
            self._held(self._row("bob-paid", "paid", "batch", ann="a2", user="bob", minutes=5)),
        ]
        assert self._review_ids(rows) == {"free", "bob-paid"}

    def test_in_a_review_project_a_held_grading_on_submit_leaves_no_gap(self):
        rows = [
            self._held(self._row("submit", "free", "submit")),
            self._held(self._row("free", "free", "batch", minutes=5)),
        ]
        assert self._review_ids(rows) == set()

    def test_in_a_review_project_a_held_gap_fill_keeps_the_gap_closed(self):
        rows = [
            self._held(self._row("fill", "free", "gap_fill")),
            self._held(self._row("free", "free", "batch", minutes=5)),
        ]
        assert self._review_ids(rows) == set()

    def test_a_semantic_metric_the_grading_on_submit_never_runs_fills_a_gap(self):
        """``bertscore`` never runs on submit; a teacher's later run is how
        its score reaches the student, so its batch row fills the gap. The
        tier and official-config rules still apply to the judge configs."""
        semantic = {"id": "sem", "metric": "bertscore", "prediction_fields": ["human:loesung"],
                    "reference_fields": ["task.musterloesung"]}
        project = SimpleNamespace(evaluation_config={"evaluation_configs": [*self.CONFIGS, semantic]})
        rows = [
            {**self._row("sem", "sem", "batch", minutes=5),
             "metrics": {"bertscore": {"value": 0.7}}},
            self._row("free", "free", "batch", minutes=5),
            self._row("paid", "paid", "batch", minutes=5),
            self._row("research", "research", "batch", minutes=5),
        ]
        from evaluation_methods import gap_filling_row_ids

        assert gap_filling_row_ids(
            None, project, rows, [r["id"] for r in rows], self.ANSWER
        ) == {"sem", "free"}

    def test_configs_stored_under_the_legacy_key_fill_a_gap(self):
        """A project that stores its configs only under the legacy
        ``multi_field_evaluations`` key, which the grading on submit also
        reads, keeps the same gap rule."""
        project = SimpleNamespace(evaluation_config={"multi_field_evaluations": self.CONFIGS})
        rows = [
            self._row("free", "free", "batch", minutes=5),
            self._row("paid", "paid", "batch", minutes=5),
            self._row("research", "research", "batch", minutes=5),
            self._row("bob-free", "free", "batch", ann="a2", user="bob", minutes=5),
            self._row("bob-paid", "paid", "batch", ann="a2", user="bob", minutes=5),
        ]
        from evaluation_methods import gap_filling_row_ids

        assert gap_filling_row_ids(
            None, project, rows, [r["id"] for r in rows], self.ANSWER
        ) == {"free", "bob-paid"}
