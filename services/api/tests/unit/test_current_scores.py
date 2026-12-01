"""The one current score per cell: (subject, evaluation config, prediction
field, and the reference field for a config that grades per reference field).

Covers ``services/shared/current_scores.py``: the cell key every view uses,
the newest-scored-row rule, the fallback for on-submit rows that carry a
model-side label, and the grade points reader.
"""

from datetime import datetime, timedelta, timezone

import pytest

import current_scores as cs

pytestmark = pytest.mark.unit

T0 = datetime(2026, 11, 21, 12, 0, tzinfo=timezone.utc)
CFG = "llm_judge_custom-abc"
PER_REF = "llm_judge_custom-per-ref"
REFS = ["task.musterloesung", "task.bewertungsbogen"]
CONFIGS = {
    # Reads both reference fields itself: its prompt names one of them.
    CFG: {
        "id": CFG, "metric": "llm_judge_custom",
        "prediction_fields": ["__all_model__", "human:loesung"],
        "reference_fields": REFS,
        "metric_parameters": {"custom_prompt_template": "{bewertungsbogen} {prediction}"},
    },
    # Sees one reference per call ({ground_truth}): one grading per reference.
    PER_REF: {
        "id": PER_REF, "metric": "llm_judge_custom",
        "prediction_fields": ["human:loesung"],
        "reference_fields": REFS,
        "metric_parameters": {"custom_prompt_template": "{ground_truth} {prediction}"},
    },
}


def _row(id, *, field_name, ann="a1", gen=None, cfg=CFG, minutes=0, score=0.5, task="t1"):
    metrics = {"llm_judge_custom": {"value": score}} if score is not None else {
        "llm_judge_custom": {"value": None, "error": "judge failed"}
    }
    return {
        "id": id,
        "task_id": task,
        "annotation_id": ann,
        "generation_id": gen,
        "evaluation_config_id": cfg,
        "field_name": field_name,
        "metrics": metrics,
        "created_at": T0 + timedelta(minutes=minutes),
    }


class TestCellKey:
    def test_on_submit_and_batch_rows_share_a_cell(self):
        on_submit = _row("r1", field_name="human:loesung")
        batch = _row("r2", field_name=f"{CFG}|human:loesung|task.musterloesung")
        assert cs.cell_key(on_submit, CONFIGS) == cs.cell_key(batch, CONFIGS) == (
            "annotation", "a1", CFG, "loesung", ""
        )

    def test_a_judge_reading_its_references_has_one_cell(self):
        a = _row("r1", field_name=f"{CFG}|human:loesung|task.musterloesung")
        b = _row("r2", field_name=f"{CFG}|human:loesung|task.bewertungsbogen")
        assert cs.cell_key(a, CONFIGS) == cs.cell_key(b, CONFIGS)

    def test_a_config_grading_per_reference_has_a_cell_per_reference(self):
        a = _row("r1", field_name=f"{PER_REF}|human:loesung|task.musterloesung", cfg=PER_REF)
        b = _row("r2", field_name=f"{PER_REF}|human:loesung|task.bewertungsbogen", cfg=PER_REF)
        assert cs.cell_key(a, CONFIGS) != cs.cell_key(b, CONFIGS)
        assert cs.cell_key(a, CONFIGS)[4] == "task.musterloesung"

    def test_an_on_submit_row_of_a_per_reference_config_meets_its_first_reference(self):
        on_submit = _row("r1", field_name="human:loesung", cfg=PER_REF)
        first = _row("r2", field_name=f"{PER_REF}|human:loesung|task.musterloesung", cfg=PER_REF)
        second = _row("r3", field_name=f"{PER_REF}|human:loesung|task.bewertungsbogen", cfg=PER_REF)
        assert cs.cell_key(on_submit, CONFIGS) == cs.cell_key(first, CONFIGS)
        assert cs.cell_key(on_submit, CONFIGS) != cs.cell_key(second, CONFIGS)

    def test_an_unknown_config_keeps_the_reference_part(self):
        a = _row("r1", field_name=f"{CFG}|human:loesung|task.musterloesung")
        b = _row("r2", field_name=f"{CFG}|human:loesung|task.bewertungsbogen")
        assert cs.cell_key(a) != cs.cell_key(b)
        assert cs.cell_key(a, {}) != cs.cell_key(b, {})

    def test_unprefixed_and_prefixed_fields_match(self):
        assert cs.cell_key(_row("r1", field_name="loesung")) == cs.cell_key(
            _row("r2", field_name="human:loesung")
        )

    def test_model_side_label_on_an_answer_resolves_through_the_config(self):
        mislabelled = _row("r1", field_name="__all_model__")
        batch = _row("r2", field_name=f"{CFG}|human:loesung|task.musterloesung")
        assert cs.cell_key(mislabelled, CONFIGS) == cs.cell_key(batch, CONFIGS)
        # Without the config the label cannot be resolved and stays its own cell.
        assert cs.cell_key(mislabelled) != cs.cell_key(batch)

    def test_model_side_label_on_a_generation_is_kept(self):
        row = _row("r1", field_name=f"{CFG}|__all_model__|task.x", ann=None, gen="g1")
        assert cs.cell_key(row, CONFIGS) == ("generation", "g1", CFG, "__all_model__", "")

    def test_config_from_the_field_name_when_the_column_is_empty(self):
        row = _row("r1", field_name="cfg-old|human:loesung|ref", cfg=None)
        assert cs.cell_key(row) == ("annotation", "a1", "cfg-old", "loesung", "ref")

    def test_distinct_configs_and_subjects_are_distinct_cells(self):
        assert cs.cell_key(_row("r1", field_name="loesung")) != cs.cell_key(
            _row("r2", field_name="loesung", cfg="other")
        )
        assert cs.cell_key(_row("r1", field_name="loesung")) != cs.cell_key(
            _row("r2", field_name="loesung", ann="a2")
        )

    def test_rows_without_a_subject_key_on_the_task(self):
        row = _row("r1", field_name="loesung", ann=None)
        assert cs.cell_subject(row) == ("task", "t1")


class TestPickCurrent:
    def test_newest_scored_row_wins_across_runs(self):
        """An on-submit row and a later forced re-run of the
        same config are one cell; the re-run is current, the first is history."""
        on_submit = _row("r1", field_name="human:loesung", minutes=0, score=0.75)
        rerun = _row("r2", field_name=f"{CFG}|human:loesung|task.musterloesung", minutes=20, score=0.82)
        assert cs.current_row_ids([on_submit, rerun], CONFIGS) == {"r2"}

    def test_per_reference_gradings_of_one_run_are_all_current(self):
        """Two gradings against different reference fields, written by one
        batch run at the same moment: neither replaces the other."""
        rows = [
            _row("r1", field_name="human:loesung", cfg=PER_REF, minutes=0, score=0.75),
            _row("r2", field_name=f"{PER_REF}|human:loesung|task.musterloesung", cfg=PER_REF,
                 minutes=20, score=0.9),
            _row("r3", field_name=f"{PER_REF}|human:loesung|task.bewertungsbogen", cfg=PER_REF,
                 minutes=20, score=0.4),
        ]
        assert cs.current_row_ids(rows, CONFIGS) == {"r2", "r3"}

    def test_a_failed_newer_row_does_not_replace_a_score(self):
        good = _row("r1", field_name="human:loesung", minutes=0, score=0.6)
        failed = _row("r2", field_name="human:loesung", minutes=5, score=None)
        assert cs.current_row_ids([good, failed]) == {"r1"}

    def test_a_newer_peer_feedback_row_never_replaces_a_grade(self):
        """A fellow participant's grading (feedback-only human method) lands
        in the cell of the staff grade it sits next to and stays history."""
        staff = {
            "id": "staff", "task_id": "t1", "annotation_id": "a1", "generation_id": None,
            "evaluation_config_id": None, "field_name": "loesung",
            "metrics": {"korrektur_feedback": {"value": 0.75}},
            "created_at": T0,
        }
        peer = {
            **staff, "id": "peer", "created_at": T0 + timedelta(hours=1),
            "metrics": {"korrektur_peer": {"value": None, "details": {"feedback_only": True}}},
        }
        assert cs.current_row_ids([staff, peer]) == {"staff"}
        assert cs.current_row_ids([peer, staff]) == {"staff"}
        # Alone in its cell it is the current row, still without a score.
        assert cs.current_row_ids([peer]) == {"peer"}
        assert cs.row_is_feedback_only(peer["metrics"])
        assert not cs.row_is_feedback_only(staff["metrics"])
        assert not cs.row_is_feedback_only(None)

    def test_only_failures_keep_the_newest_failure(self):
        a = _row("r1", field_name="human:loesung", minutes=0, score=None)
        b = _row("r2", field_name="human:loesung", minutes=5, score=None)
        assert cs.current_row_ids([a, b]) == {"r2"}

    def test_equal_timestamps_tie_break_on_id(self):
        a = _row("r1", field_name="human:loesung")
        b = _row("r2", field_name="human:loesung")
        assert cs.current_row_ids([b, a]) == {"r2"}
        assert cs.current_row_ids([a, b]) == {"r2"}

    def test_one_current_row_per_cell(self):
        rows = [
            _row("r1", field_name="human:loesung", minutes=0),
            _row("r2", field_name="human:loesung", minutes=1),
            _row("r3", field_name="human:loesung", ann="a2"),
            _row("r4", field_name="human:loesung", cfg="other"),
        ]
        assert cs.current_row_ids(rows) == {"r2", "r3", "r4"}

    def test_naive_timestamps_compare(self):
        a = _row("r1", field_name="human:loesung")
        a["created_at"] = datetime(2026, 1, 1)
        b = _row("r2", field_name="human:loesung")
        assert cs.current_row_ids([a, b]) == {"r2"}

    def test_works_on_objects(self):
        class Row:
            def __init__(self, **kw):
                self.__dict__.update(kw)

        rows = [Row(**_row("r1", field_name="loesung")), Row(**_row("r2", field_name="loesung", minutes=1))]
        assert cs.current_row_ids(rows) == {"r2"}

    def test_legacy_korrektur_blob_counts_as_scored(self):
        legacy = _row("r1", field_name="human:loesung", minutes=0)
        legacy["metrics"] = {"korrektur_falloesung": {"total_score": 51.5}}
        failed = _row("r2", field_name="human:loesung", minutes=5, score=None)
        assert cs.current_row_ids([legacy, failed]) == {"r1"}


class TestRowHasScore:
    @pytest.mark.parametrize(
        "metrics, expected",
        [
            ({"bleu": 0.4}, True),
            ({"m": {"value": 0.4}}, True),
            ({"m": {"value": None, "error": "x"}}, False),
            ({"m_response": {"score": 4}}, False),
            ({}, False),
            (None, False),
            ("not a dict", False),
        ],
    )
    def test_cases(self, metrics, expected):
        assert cs.row_has_score(metrics) is expected


class TestGradePoints:
    def test_top_level_key(self):
        assert cs.extract_grade_points({"llm_judge_custom": 0.8, "llm_judge_custom_grade_points": 14}) == 14

    def test_details(self):
        assert cs.extract_grade_points(
            {"llm_judge_falloesung": {"value": 0.7, "details": {"grade_points": 12}}}
        ) == 12

    def test_none(self):
        assert cs.extract_grade_points({"bleu": 0.3}) is None
        assert cs.extract_grade_points(None) is None


def test_configs_by_id_reads_the_stored_config():
    stored = {"evaluation_configs": [{"id": "a", "metric": "bleu"}, {"metric": "no-id"}, "junk"]}
    assert cs.configs_by_id(stored) == {"a": {"id": "a", "metric": "bleu"}}
    assert cs.configs_by_id(None) == {}


def test_split_field_name():
    assert cs.split_field_name("cfg|human:x|ref") == ("cfg", "human:x")
    assert cs.split_field_name("loesung") == ("", "loesung")
    assert cs.split_field_name(None) == ("", "")


def _review(row, status, reason="held"):
    """``row`` with its metric's review state set to ``status``."""
    blob = dict(row["metrics"]["llm_judge_custom"])
    blob["details"] = {"review": {"status": status, "reason": reason}}
    return {**row, "metrics": {"llm_judge_custom": blob}}


def _lite(row):
    """``row`` as a reader of the ``task_evaluation_metric_keys`` mirror sees
    it: the metrics without ``details`` and the mirror's two columns."""
    from metric_filters import row_review_status

    lite = {
        key: ({k: v for k, v in value.items() if k not in ("details", "method", "raw", "justification")}
              if isinstance(value, dict) else value)
        for key, value in row["metrics"].items()
    }
    return {
        **row,
        "metrics": lite,
        "review_status": row_review_status(row["metrics"]),
        "has_result": cs.row_has_score(row["metrics"]),
        "gap_fill_only": cs.gap_fill_only(row.get("grading_origin"), row["metrics"]),
    }


class TestReleaseState:
    """A grading that waits for a teacher's release is never the current
    grading of its cell (audit B5): the student keeps seeing the grading
    released before, and the teacher views show the draft next to it."""

    def test_a_newer_held_draft_never_replaces_the_released_grade(self):
        released = _review(_row("r1", field_name="human:loesung", minutes=0, score=0.8), "released")
        draft = _review(_row("r2", field_name="human:loesung", minutes=60, score=0.3), "draft")
        assert cs.current_row_ids([released, draft], CONFIGS) == {"r1"}
        (pick,) = cs.pick_cells([released, draft], CONFIGS).values()
        assert pick.current["id"] == "r1"
        assert pick.draft["id"] == "r2"
        assert cs.row_review_status(pick.draft) == "draft"
        assert cs.row_review_status(pick.current) == "released"

    def test_a_regrade_draft_waits_next_to_a_never_held_grade(self):
        first = _row("r1", field_name="human:loesung", minutes=0, score=0.8)
        regrade = _review(
            _row("r2", field_name=f"{CFG}|human:loesung|task.musterloesung", minutes=30, score=0.4),
            "draft", "regrade",
        )
        (pick,) = cs.pick_cells([first, regrade], CONFIGS).values()
        assert (pick.current["id"], pick.draft["id"]) == ("r1", "r2")
        assert cs.row_review_status(first) is None

    def test_a_cell_with_only_a_draft_has_no_current_grade(self):
        draft = _review(_row("r1", field_name="human:loesung", score=0.5), "draft")
        assert cs.pick_current([draft], CONFIGS) == {}
        assert [p.draft["id"] for p in cs.pick_cells([draft], CONFIGS).values()] == ["r1"]

    def test_a_released_draft_becomes_current(self):
        old = _review(_row("r1", field_name="human:loesung", minutes=0, score=0.8), "released")
        new = _review(_row("r2", field_name="human:loesung", minutes=60, score=0.3), "released")
        (pick,) = cs.pick_cells([old, new], CONFIGS).values()
        assert pick.current["id"] == "r2" and pick.draft is None

    def test_a_draft_older_than_the_current_grade_is_history(self):
        draft = _review(_row("r1", field_name="human:loesung", minutes=0, score=0.3), "draft")
        released = _row("r2", field_name="human:loesung", minutes=60, score=0.8)
        (pick,) = cs.pick_cells([draft, released], CONFIGS).values()
        assert pick.current["id"] == "r2" and pick.draft is None

    def test_a_held_draft_before_a_failed_retry_still_waits(self):
        draft = _review(_row("r1", field_name="human:loesung", minutes=0, score=0.5), "draft")
        failed = _row("r2", field_name="human:loesung", minutes=10, score=None)
        (pick,) = cs.pick_cells([draft, failed], CONFIGS).values()
        assert (pick.current["id"], pick.draft["id"]) == ("r2", "r1")

    def test_a_waiting_feedback_only_judge_result_is_a_draft(self):
        released = _row("r1", field_name="human:loesung", minutes=0, score=0.8)
        feedback = _row("r2", field_name="human:loesung", minutes=60, score=None)
        feedback["metrics"] = {
            "llm_judge_custom": {"value": None, "details": {"feedback_only": True}}
        }
        (pick,) = cs.pick_cells([released, feedback], CONFIGS).values()
        assert (pick.current["id"], pick.draft["id"]) == ("r1", "r2")

    def test_a_peer_feedback_row_is_never_a_draft(self):
        """Peer review is feedback with ``feedback_only`` details but not a
        grading held for a teacher: it keeps its own (lowest) rank."""
        peer = {
            "id": "peer", "task_id": "t1", "annotation_id": "a1", "generation_id": None,
            "evaluation_config_id": None, "field_name": "loesung", "created_at": T0,
            "metrics": {"korrektur_peer": {"value": None, "details": {"feedback_only": True}}},
        }
        assert cs.current_row_ids([peer]) == {"peer"}
        assert [p.draft for p in cs.pick_cells([peer]).values()] == [None]

    def test_the_mirror_columns_give_the_same_pick_as_the_full_metrics(self):
        rows = [
            _review(_row("r1", field_name="human:loesung", minutes=0, score=0.8), "released"),
            _review(_row("r2", field_name="human:loesung", minutes=60, score=0.3), "draft"),
            _row("r3", field_name="human:loesung", ann="a2", minutes=0, score=0.5),
            _review(_row("r4", field_name="human:loesung", ann="a3", minutes=0, score=0.2), "checked"),
        ]
        full = cs.pick_cells(rows, CONFIGS)
        lite = cs.pick_cells([_lite(r) for r in rows], CONFIGS)
        assert {k: (p.current and p.current["id"], p.draft and p.draft["id"]) for k, p in full.items()} == {
            k: (p.current and p.current["id"], p.draft and p.draft["id"]) for k, p in lite.items()
        }
        assert cs.row_review_status(_lite(rows[3])) == "checked"


class TestFeedbackOnlyResults:
    """A successful feedback-only judge result is a result: a newer failed
    retry does not replace it, whether the reader holds the full metrics or
    the mirror's lite metrics (audit B6)."""

    def _rows(self):
        feedback = _row("r1", field_name="human:loesung", minutes=0, score=None)
        feedback["metrics"] = {
            "llm_judge_custom": {
                "value": None,
                "details": {"feedback_only": True, "review": {"status": "released"}},
            }
        }
        failed = _row("r2", field_name="human:loesung", minutes=10, score=None)
        return [feedback, failed]

    def test_full_metrics_keep_the_feedback(self):
        assert cs.current_row_ids(self._rows(), CONFIGS) == {"r1"}

    def test_lite_metrics_with_the_mirror_columns_keep_the_feedback(self):
        assert cs.current_row_ids([_lite(r) for r in self._rows()], CONFIGS) == {"r1"}


def _origin(row, origin):
    return {**row, "grading_origin": origin}


def _teacher_released(row):
    blob = dict(row["metrics"]["llm_judge_custom"])
    blob["details"] = {"review": {"status": "released", "released_by": "teacher"}}
    return {**row, "metrics": {"llm_judge_custom": blob}}


class TestPlainBatchRowsOnlyFillGaps:
    """A plain batch run never replaces a student's grade (core 2.101): its
    answer row (``grading_origin`` ``batch``) ranks below every on-submit,
    re-grade, legacy or human row of its cell that carries a result, and is
    current only where none does."""

    BATCH_FIELD = f"{CFG}|human:loesung|task.musterloesung"

    def test_a_newer_batch_row_does_not_replace_the_grading_on_submit(self):
        submit = _origin(_row("s", field_name="human:loesung", minutes=0, score=0.8), "submit")
        batch = _origin(_row("b", field_name=self.BATCH_FIELD, minutes=60, score=0.3), "batch")
        assert cs.current_row_ids([submit, batch], CONFIGS) == {"s"}
        (pick,) = cs.pick_cells([submit, batch], CONFIGS).values()
        assert pick.draft is None
        assert cs.is_batch_result(batch, {"s"})
        assert not cs.is_batch_result(submit, {"s"})

    def test_nor_a_legacy_row_without_an_origin(self):
        legacy = _row("l", field_name="human:loesung", minutes=0, score=0.8)
        batch = _origin(_row("b", field_name=self.BATCH_FIELD, minutes=60, score=0.3), "batch")
        assert cs.current_row_ids([legacy, batch], CONFIGS) == {"l"}

    def test_a_regrade_replaces_the_grade(self):
        submit = _origin(_row("s", field_name="human:loesung", minutes=0, score=0.8), "submit")
        regrade = _origin(_row("r", field_name=self.BATCH_FIELD, minutes=60, score=0.3), "regrade")
        batch = _origin(_row("b", field_name=self.BATCH_FIELD, ann="a1", minutes=90, score=0.1), "batch")
        batch["id"] = "b"
        assert cs.current_row_ids([submit, regrade, batch], CONFIGS) == {"r"}

    def test_a_gap_fill_row_ranks_like_any_grading(self):
        fill = _origin(_row("g", field_name=self.BATCH_FIELD, minutes=0, score=0.3), "gap_fill")
        batch = _origin(_row("b", field_name=self.BATCH_FIELD, minutes=60, score=0.6), "batch")
        regrade = _origin(_row("r", field_name=self.BATCH_FIELD, minutes=90, score=0.9), "regrade")
        assert not cs.row_gap_fill_only(fill)
        assert cs.current_row_ids([fill, batch], CONFIGS) == {"g"}
        assert cs.current_row_ids([fill, batch, regrade], CONFIGS) == {"r"}
        assert not cs.is_batch_result(fill, {"r"})

    def test_a_batch_row_fills_a_cell_without_another_grade(self):
        batch = _origin(_row("b", field_name=self.BATCH_FIELD, minutes=60, score=0.3), "batch")
        assert cs.current_row_ids([batch], CONFIGS) == {"b"}
        assert not cs.is_batch_result(batch, {"b"})

    def test_a_failed_grading_on_submit_is_no_grade_so_a_batch_result_fills_it(self):
        failed = _origin(_row("s", field_name="human:loesung", minutes=0, score=None), "submit")
        batch = _origin(_row("b", field_name=self.BATCH_FIELD, minutes=60, score=0.3), "batch")
        assert cs.current_row_ids([failed, batch], CONFIGS) == {"b"}

    def test_a_failed_batch_row_never_replaces_a_failed_grading_on_submit(self):
        failed = _origin(_row("s", field_name="human:loesung", minutes=0, score=None), "submit")
        batch = _origin(_row("b", field_name=self.BATCH_FIELD, minutes=60, score=None), "batch")
        assert cs.current_row_ids([failed, batch], CONFIGS) == {"s"}

    def test_the_first_gap_fill_stays_the_grade(self):
        """A later batch or research row never replaces a gap-filled grade."""
        old = _origin(_row("b1", field_name=self.BATCH_FIELD, minutes=0, score=0.3), "batch")
        new = _origin(_row("b2", field_name=self.BATCH_FIELD, minutes=60, score=0.6), "batch")
        assert cs.current_row_ids([old, new], CONFIGS) == {"b1"}
        assert cs.current_row_ids([new, old], CONFIGS) == {"b1"}
        assert cs.is_batch_result(new, {"b1"})

    def test_two_rows_of_one_run_in_one_cell_take_the_smaller_id(self):
        a = _origin(_row("b-a", field_name=self.BATCH_FIELD, minutes=5, score=0.3), "batch")
        b = _origin(_row("b-b", field_name=self.BATCH_FIELD, minutes=5, score=0.9), "batch")
        assert cs.current_row_ids([b, a], CONFIGS) == {"b-a"}

    def test_a_failed_first_gap_fill_is_no_grade(self):
        failed = _origin(_row("b1", field_name=self.BATCH_FIELD, minutes=0, score=None), "batch")
        later = _origin(_row("b2", field_name=self.BATCH_FIELD, minutes=60, score=0.6), "batch")
        assert cs.current_row_ids([failed, later], CONFIGS) == {"b2"}

    def test_a_regrade_replaces_a_gap_filled_grade(self):
        fill = _origin(_row("b1", field_name=self.BATCH_FIELD, minutes=0, score=0.3), "batch")
        regrade = _origin(_row("r", field_name=self.BATCH_FIELD, minutes=60, score=0.6), "regrade")
        assert cs.current_row_ids([fill, regrade], CONFIGS) == {"r"}

    def test_a_feedback_batch_row_whose_release_was_taken_back_is_no_draft(self):
        """A feedback-only result without a review waits for its release; as
        a batch row over a graded answer it is a batch result, never the
        cell's waiting draft."""
        submit = _origin(_row("s", field_name="human:loesung", minutes=0, score=0.8), "submit")
        feedback = _origin(
            {**_row("b", field_name=self.BATCH_FIELD, minutes=60),
             "metrics": {"llm_judge_custom": {"value": None, "details": {"feedback_only": True}}}},
            "batch",
        )
        assert cs.row_awaits_release(feedback)
        (pick,) = cs.pick_cells([submit, feedback], CONFIGS).values()
        assert (pick.current["id"], pick.draft) == ("s", None)
        assert cs.is_batch_result(feedback, {"s"}, set())

    def test_a_batch_row_a_teacher_released_ranks_like_any_grading(self):
        submit = _origin(_row("s", field_name="human:loesung", minutes=0, score=0.8), "submit")
        released = _origin(
            _teacher_released(_row("b", field_name=self.BATCH_FIELD, minutes=60, score=0.3)), "batch"
        )
        assert not cs.row_gap_fill_only(released)
        assert cs.current_row_ids([submit, released], CONFIGS) == {"b"}

    def test_a_batch_row_the_judge_released_still_only_fills_gaps(self):
        submit = _origin(_row("s", field_name="human:loesung", minutes=0, score=0.8), "submit")
        batch = _origin(_row("b", field_name=self.BATCH_FIELD, minutes=60, score=0.3), "batch")
        blob = dict(batch["metrics"]["llm_judge_custom"])
        blob["details"] = {"review": {"status": "released", "released_by": "judge", "reason": "batch"}}
        batch = {**batch, "metrics": {"llm_judge_custom": blob}}
        assert cs.row_gap_fill_only(batch)
        assert cs.current_row_ids([submit, batch], CONFIGS) == {"s"}

    def test_a_teacher_release_in_a_flat_details_sibling_counts(self):
        flat = {"llm_judge_custom": 0.4, "llm_judge_custom_details": {
            "review": {"status": "released", "released_by": "teacher"}}}
        assert cs.released_by_teacher(flat)
        assert not cs.gap_fill_only("batch", flat)
        assert cs.gap_fill_only("batch", {"llm_judge_custom": 0.4})
        assert not cs.gap_fill_only("submit", {"llm_judge_custom": 0.4})
        assert not cs.gap_fill_only(None, {"llm_judge_custom": 0.4})

    def test_a_held_batch_row_in_a_review_project_is_a_batch_result_not_a_draft(self):
        released = _origin(
            _review(_row("s", field_name="human:loesung", minutes=0, score=0.8), "released"), "submit"
        )
        held = _origin(
            _review(_row("b", field_name=self.BATCH_FIELD, minutes=60, score=0.3), "draft"), "batch"
        )
        (pick,) = cs.pick_cells([released, held], CONFIGS).values()
        assert (pick.current["id"], pick.draft) == ("s", None)
        assert cs.is_batch_result(held, {"s"}, set())
        # Alone in its cell it is no grade either until a teacher releases it.
        assert cs.pick_cells([held], CONFIGS) == {
            cs.cell_key(held, CONFIGS): cs.CellPick(current=None, draft=None)
        }

    def test_a_regrade_draft_stays_the_waiting_draft(self):
        released = _origin(
            _review(_row("s", field_name="human:loesung", minutes=0, score=0.8), "released"), "submit"
        )
        draft = _origin(
            _review(_row("r", field_name=self.BATCH_FIELD, minutes=60, score=0.3), "draft", "regrade"),
            "regrade",
        )
        (pick,) = cs.pick_cells([released, draft], CONFIGS).values()
        assert (pick.current["id"], pick.draft["id"]) == ("s", "r")

    def test_the_mirror_columns_give_the_same_pick_as_the_full_metrics(self):
        rows = [
            _origin(_row("s", field_name="human:loesung", minutes=0, score=0.8), "submit"),
            _origin(_row("b", field_name=self.BATCH_FIELD, minutes=60, score=0.3), "batch"),
            _origin(_row("f", field_name="human:loesung", ann="a2", minutes=0, score=None), "submit"),
            _origin(_row("g", field_name=self.BATCH_FIELD, ann="a2", minutes=60, score=0.5), "batch"),
            _origin(_teacher_released(
                _row("t", field_name=self.BATCH_FIELD, ann="a3", minutes=60, score=0.5)), "batch"),
            _origin(_row("u", field_name="human:loesung", ann="a3", minutes=0, score=0.9), "submit"),
        ]
        full = cs.current_row_ids(rows, CONFIGS)
        lite_rows = [_lite(r) for r in rows]
        for r in lite_rows:
            r.pop("grading_origin")
        assert full == cs.current_row_ids(lite_rows, CONFIGS) == {"s", "g", "t"}

    def test_the_sql_order_ranks_a_gap_fill_row_after_the_result_test(self):
        from sqlalchemy import column

        order = cs.sql_current_rank_order(
            column("m"), column("c"), column("i"),
            review_col=column("r"), has_result_col=column("h"), gap_fill_col=column("g"),
        )
        rendered = [str(o) for o in order]
        assert rendered.index("h DESC") < next(
            i for i, o in enumerate(rendered) if "coalesce(g" in o
        ) < rendered.index("c DESC")
