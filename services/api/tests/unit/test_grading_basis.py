"""The pure rules of shared/grading_basis.py: fingerprints, stamps, verdicts."""

import copy

import pytest

import grading_basis as gb
from grading_basis import (
    FINGERPRINT_KEY,
    HELD_REASON,
    REASON_SCHEME,
    REASON_SHEET,
    metric_details,
    holds_first_grading,
    outdated_reason,
    register_grading_basis,
    scheme_fingerprint,
    scheme_keys_for,
    stamp_grading_basis,
    stamp_rows,
    unregister_grading_basis,
)


def _judge(**params):
    return {"id": "c1", "metric": "llm_judge_custom", "metric_parameters": params}


@pytest.fixture()
def registered():
    names = []

    def _register(metric, **kwargs):
        register_grading_basis(metric, **kwargs)
        names.append(metric)

    yield _register
    for name in names:
        unregister_grading_basis(name)


class TestSchemeFingerprint:
    def test_stable_and_blind_to_judge_settings(self):
        base = _judge(custom_criteria={"a": 1}, judge_model="gpt-4o", temperature=0)
        other_judge = _judge(custom_criteria={"a": 1}, judge_model="claude", seed=7, runs_per_judge=3)
        assert scheme_fingerprint(base) == scheme_fingerprint(other_judge)
        assert len(scheme_fingerprint(base)) == 32

    def test_changes_with_the_scheme(self):
        assert scheme_fingerprint(_judge(custom_criteria={"a": 1})) != scheme_fingerprint(
            _judge(custom_criteria={"a": 2})
        )
        assert scheme_fingerprint(_judge(custom_prompt_template="x")) != scheme_fingerprint(
            _judge(custom_prompt_template="y")
        )

    def test_unset_empty_and_default_values_are_the_same_scheme(self):
        plain = scheme_fingerprint(_judge())
        assert scheme_fingerprint(_judge(score_scale="1-5")) == plain
        assert scheme_fingerprint(_judge(custom_criteria=None, dimensions=[])) == plain
        assert scheme_fingerprint(_judge(use_task_rubric=False)) == plain
        assert scheme_fingerprint(_judge(score_scale="0-1")) != plain

    def test_metrics_without_a_scheme_have_no_fingerprint(self):
        assert scheme_keys_for("bleu") is None
        assert scheme_fingerprint({"id": "c", "metric": "bleu", "metric_parameters": {"x": 1}}) is None
        assert scheme_fingerprint({"id": "c", "metric": "korrektur_custom"}) is None
        assert scheme_fingerprint(None) is None

    def test_a_registered_metric_uses_its_own_keys(self, registered):
        registered("korrektur_custom", scheme_keys=("bareme",))
        registered("llm_judge_custom", scheme_keys=("bareme",))
        human = {"id": "h", "metric": "korrektur_custom", "metric_parameters": {"bareme": [1]}}
        assert scheme_fingerprint(human) is not None
        # The registration replaces the platform's judge keys.
        assert scheme_fingerprint(_judge(custom_criteria={"a": 1})) == scheme_fingerprint(_judge())

    def test_a_package_that_is_off_tracks_nothing(self, registered, monkeypatch):
        registered("llm_judge_custom", scheme_keys=("bareme",))
        monkeypatch.setitem(
            gb._SPECS, "llm_judge_custom",
            gb.GradingBasisSpec(scheme_keys=("bareme",), owner="some_overlay"),
        )
        monkeypatch.setattr(gb, "_owner_active", lambda owner: False)
        assert scheme_keys_for("llm_judge_custom") is None
        assert scheme_fingerprint(_judge()) is None


class TestStamp:
    def test_unified_blob_gets_the_fingerprint_in_its_details(self):
        config = _judge(custom_criteria={"a": 1})
        metrics = {"llm_judge_custom": {"value": 0.7, "details": {"rubric_id": "r1"}}}
        before = copy.deepcopy(metrics)

        out = stamp_grading_basis(metrics, config)

        assert metrics == before  # the input is never changed
        details = out["llm_judge_custom"]["details"]
        assert details == {"rubric_id": "r1", FINGERPRINT_KEY: scheme_fingerprint(config)}
        assert "review" not in details

    def test_flat_row_gets_a_details_sibling(self):
        config = _judge()
        out = stamp_grading_basis({"llm_judge_custom": 0.5, "raw_score": 0.5}, config)
        assert out["llm_judge_custom"] == 0.5
        assert out["llm_judge_custom_details"] == {FINGERPRINT_KEY: scheme_fingerprint(config)}
        assert metric_details(out, "llm_judge_custom")[FINGERPRINT_KEY]

    def test_regrade_writes_a_draft_in_a_review_project_except_on_a_failed_result(self):
        config = _judge(auto_release=False)
        good = stamp_grading_basis({"llm_judge_custom": {"value": 0.5}}, config, regrade=True)
        assert good["llm_judge_custom"]["details"]["review"] == {"status": "draft", "reason": "regrade"}
        failed = stamp_grading_basis(
            {"llm_judge_custom": {"value": None, "error": "boom"}}, config, regrade=True
        )
        assert "review" not in failed["llm_judge_custom"]["details"]
        flat_failed = stamp_grading_basis({"llm_judge_custom": None}, config, regrade=True)
        assert "review" not in flat_failed["llm_judge_custom_details"]

    def test_regrade_in_an_immediate_project_replaces_the_grade_at_once(self):
        """No draft: the re-grade row is released by the judge at write time
        and becomes the current grading (current_scores), for a resolved
        config and for one that does not hold by itself, in a metric blob and
        in a flat row's details sibling. A failed result stays unreviewed."""
        released = {"status": "released", "released_by": "judge", "reason": "regrade"}
        for config in (_judge(auto_release=True), _judge()):
            out = stamp_grading_basis({"llm_judge_custom": {"value": 0.5}}, config, regrade=True)
            assert out["llm_judge_custom"]["details"]["review"] == released
            flat = stamp_grading_basis({"llm_judge_custom": 0.5}, config, regrade=True)
            assert flat["llm_judge_custom_details"]["review"] == released
            failed = stamp_grading_basis(
                {"llm_judge_custom": {"value": None, "error": "boom"}}, config, regrade=True
            )
            assert "review" not in failed["llm_judge_custom"]["details"]

    def test_immediate_regrade_releases_a_feedback_row_its_writer_left_unreviewed(self):
        """A feedback-only row without a review waits for a teacher
        (metric_filters); in an immediate project the re-grade releases it."""
        from metric_filters import row_awaits_release

        config = {"id": "f", "metric": "llm_judge_feedback",
                  "metric_parameters": {"auto_release": True}}
        metrics = {"llm_judge_feedback": {"value": None, "details": {"feedback_only": True}}}
        assert row_awaits_release(metrics)
        out = stamp_grading_basis(metrics, config, regrade=True)
        assert out["llm_judge_feedback"]["details"]["review"]["status"] == "released"
        assert not row_awaits_release(out)
        # The grading on submit of a config that does not hold is never
        # stamped: a feedback-only row its writer left unreviewed keeps waiting.
        on_submit = stamp_grading_basis(metrics, config, on_submit=True)
        assert "review" not in on_submit["llm_judge_feedback"]["details"]
        assert row_awaits_release(on_submit)

    def test_a_human_method_regrade_gets_no_review(self):
        human = {"id": "h", "metric": "korrektur_custom", "metric_parameters": {}}
        metrics = {"korrektur_custom": {"value": 0.5}}
        assert stamp_grading_basis(metrics, human, regrade=True) is metrics

    def test_regrade_replaces_a_release_the_judge_wrote(self):
        config = {"id": "f", "metric": "llm_judge_feedback", "metric_parameters": {}}
        metrics = {"llm_judge_feedback": {"value": None, "details": {
            "feedback_only": True, "review": {"status": "released", "released_by": "judge"}}}}
        out = stamp_grading_basis(metrics, config, regrade=True)
        assert out["llm_judge_feedback"]["details"]["review"] == {"status": "draft", "reason": "regrade"}
        # In an immediate project the re-grade is released by the judge.
        released = {**config, "metric_parameters": {"auto_release": True}}
        out = stamp_grading_basis(metrics, released, regrade=True)
        assert out["llm_judge_feedback"]["details"]["review"] == {
            "status": "released", "released_by": "judge", "reason": "regrade"
        }

    def test_nothing_to_stamp_returns_the_same_object(self):
        metrics = {"bleu": {"value": 0.4}}
        assert stamp_grading_basis(metrics, {"id": "b", "metric": "bleu"}) is metrics
        empty = {}
        assert stamp_grading_basis(empty, _judge()) is empty

    def test_only_answer_rows_become_drafts(self):
        config = _judge(auto_release=False)
        rows = [
            {"evaluation_config_id": "c1", "annotation_id": "a", "metrics": {"llm_judge_custom": {"value": 1.0}}},
            {"evaluation_config_id": "c1", "generation_id": "g", "metrics": {"llm_judge_custom": {"value": 1.0}}},
            {"evaluation_config_id": "other", "annotation_id": "a", "metrics": {"llm_judge_custom": {"value": 1.0}}},
        ]
        stamp_rows(rows, [config], regrade=True)
        answer, model, unknown = (r["metrics"]["llm_judge_custom"] for r in rows)
        assert answer["details"]["review"]["status"] == "draft"
        assert "review" not in model["details"] and model["details"][FINGERPRINT_KEY]
        assert "details" not in unknown

    def test_every_answer_row_records_its_origin(self):
        """``grading_origin`` (core 2.101): ``regrade`` in a re-grade run,
        else ``batch``; a model generation's row gets none, an answer row of
        an unknown config does."""
        for regrade, origin in ((True, "regrade"), (False, "batch")):
            rows = [
                {"evaluation_config_id": "c1", "annotation_id": "a", "metrics": {"llm_judge_custom": {"value": 1.0}}},
                {"evaluation_config_id": "c1", "generation_id": "g", "metrics": {"llm_judge_custom": {"value": 1.0}}},
                {"evaluation_config_id": "other", "annotation_id": "a", "metrics": {}},
            ]
            stamp_rows(rows, [_judge()], regrade=regrade)
            assert [r.get("grading_origin") for r in rows] == [origin, None, origin]

    def test_a_plain_batch_row_follows_the_release_mode(self):
        """Immediate: released by the judge (reason ``batch``) at write time;
        the run takes it back when the row does not become the student's
        grade (current_scores decides that, tasks._settle_batch_rows).
        Review: a held draft. A failed result and a model generation's row
        get no review, and a review the writer stored stands."""
        released = {"status": "released", "released_by": "judge", "reason": "batch"}
        held = {"status": "draft", "reason": "held"}
        for mode, review in (("immediate", released), ("review", held)):
            (config,) = gb.apply_release_mode([_judge()], mode)
            rows = [
                {"evaluation_config_id": "c1", "annotation_id": "a", "metrics": {"llm_judge_custom": {"value": 0.4}}},
                {"evaluation_config_id": "c1", "annotation_id": "b", "metrics": {"llm_judge_custom": None}},
                {"evaluation_config_id": "c1", "generation_id": "g", "metrics": {"llm_judge_custom": {"value": 0.4}}},
                {"evaluation_config_id": "c1", "annotation_id": "c", "metrics": {"llm_judge_custom": {
                    "value": 0.4, "details": {"review": {"status": "draft", "reason": "own"}}}}},
            ]
            stamp_rows(rows, [config])
            assert metric_details(rows[0]["metrics"], "llm_judge_custom")["review"] == review
            assert "review" not in (metric_details(rows[1]["metrics"], "llm_judge_custom") or {})
            assert "review" not in rows[2]["metrics"]["llm_judge_custom"]["details"]
            assert rows[3]["metrics"]["llm_judge_custom"]["details"]["review"]["reason"] == "own"

    def test_withdrawing_the_batch_release_leaves_every_other_review(self):
        """Only ``{"status": "released", "released_by": "judge", "reason":
        "batch"}`` is taken back, in a blob and in a flat details sibling; a
        re-grade's release, a teacher's release and a held draft stay."""
        from metric_filters import row_awaits_release

        batch = {"status": "released", "released_by": "judge", "reason": "batch"}
        metrics = {
            "llm_judge_feedback": {"value": None, "details": {"feedback_only": True, "review": batch}},
            "llm_judge_custom": 0.4,
            "llm_judge_custom_details": {"review": batch, "scheme_fingerprint": "x"},
        }
        before = copy.deepcopy(metrics)
        out = gb.withdraw_batch_release(metrics)
        assert metrics == before
        assert out["llm_judge_feedback"]["details"] == {"feedback_only": True}
        assert out["llm_judge_custom_details"] == {"scheme_fingerprint": "x"}
        assert row_awaits_release(out)
        for review in (
            {"status": "released", "released_by": "judge", "reason": "regrade"},
            {"status": "released", "released_by": "teacher", "reason": "batch"},
            {"status": "draft", "reason": "held"},
        ):
            kept = {"llm_judge_custom": {"value": 0.4, "details": {"review": review}}}
            assert gb.withdraw_batch_release(kept) is kept
        assert gb.withdraw_batch_release(None) is None

    def test_the_grading_on_submit_is_never_stamped_released(self):
        (config,) = gb.apply_release_mode([_judge()], "immediate")
        out = stamp_grading_basis({"llm_judge_custom": {"value": 0.4}}, config, on_submit=True)
        assert "review" not in out["llm_judge_custom"]["details"]


class TestReleaseValue:
    """``register_release_value`` (core 2.103): a metric whose writer keeps
    ``value`` at None until release gets it from the registered function
    when the platform releases the row itself (a re-grade or a plain batch
    row of an immediate project), and loses it when a batch run's finalize
    takes that release back. A dummy function stands in for an overlay's."""

    METRIC = "llm_judge_feedback"

    @pytest.fixture()
    def valued(self):
        seen = []

        def _value(metrics):
            seen.append(copy.deepcopy(metrics))
            details = metrics[self.METRIC]["details"]
            if details.get("review", {}).get("status") != "released":
                return None
            return details["note"] / 20

        gb.register_release_value(self.METRIC, _value)
        yield seen
        gb.unregister_release_value(self.METRIC)

    def _config(self, mode):
        (config,) = gb.apply_release_mode(
            [{"id": "c1", "metric": self.METRIC, "metric_parameters": {}}], mode
        )
        return config

    def _metrics(self):
        return {self.METRIC: {"value": None, "details": {"feedback_only": True, "note": 14}}}

    def test_a_release_the_platform_stamps_carries_the_value(self, valued):
        config = self._config("immediate")
        for kwargs, reason in (({"regrade": True}, "regrade"), ({"on_submit": True, "batch": True}, "batch")):
            metrics = self._metrics()
            before = copy.deepcopy(metrics)
            out = stamp_grading_basis(metrics, config, **kwargs)
            assert metrics == before
            blob = out[self.METRIC]
            assert blob["details"]["review"]["reason"] == reason
            assert blob["value"] == pytest.approx(0.7)
            # The function saw the row with its release stamped.
            assert valued[-1][self.METRIC]["details"]["review"]["status"] == "released"

    def test_a_draft_or_a_grading_on_submit_keeps_its_value(self, valued):
        """No platform release, no call: a review project's draft, the
        grading on submit (released by the overlay's own writer) and a
        review the writer stored."""
        review = self._config("review")
        immediate = self._config("immediate")
        for config, kwargs in (
            (review, {"regrade": True}),
            (review, {"on_submit": True, "batch": True}),
            (immediate, {"on_submit": True}),
        ):
            assert stamp_grading_basis(self._metrics(), config, **kwargs)[self.METRIC]["value"] is None
        own = self._metrics()
        own[self.METRIC]["details"]["review"] = {"status": "draft", "reason": "own"}
        assert stamp_grading_basis(own, immediate, on_submit=True, batch=True)[self.METRIC]["value"] is None
        assert valued == []

    def test_a_withdrawn_batch_release_takes_the_value_back(self, valued):
        out = stamp_grading_basis(self._metrics(), self._config("immediate"), on_submit=True, batch=True)
        assert out[self.METRIC]["value"] == pytest.approx(0.7)
        withdrawn = gb.withdraw_batch_release(out)
        assert withdrawn[self.METRIC]["value"] is None
        assert "review" not in withdrawn[self.METRIC]["details"]
        assert out[self.METRIC]["value"] == pytest.approx(0.7)

    def test_a_value_the_writer_stored_is_kept_on_withdraw(self):
        """The function answered no number, so the stamp did not store one:
        the withdrawn release leaves the writer's value."""
        gb.register_release_value(self.METRIC, lambda m: None)
        try:
            metrics = {self.METRIC: {"value": 0.3, "details": {}}}
            out = stamp_grading_basis(metrics, self._config("immediate"), on_submit=True, batch=True)
            assert out[self.METRIC]["value"] == 0.3
            withdrawn = gb.withdraw_batch_release(out)
        finally:
            gb.unregister_release_value(self.METRIC)
        assert withdrawn[self.METRIC]["value"] == 0.3
        assert "review" not in withdrawn[self.METRIC]["details"]

    def test_a_value_the_function_failed_to_produce_is_kept_on_withdraw(self):
        for fn in (lambda m: 1 / 0, lambda m: "0.7"):
            gb.register_release_value(self.METRIC, fn)
            try:
                metrics = {self.METRIC: {"value": 0.3, "details": {}}}
                out = stamp_grading_basis(metrics, self._config("immediate"), on_submit=True, batch=True)
                assert out[self.METRIC]["value"] == 0.3
                withdrawn = gb.withdraw_batch_release(out)
            finally:
                gb.unregister_release_value(self.METRIC)
            assert withdrawn[self.METRIC]["value"] == 0.3
            assert "review" not in withdrawn[self.METRIC]["details"]

    def test_a_platform_value_is_taken_back_after_its_owner_left(self, monkeypatch, valued):
        """The withdraw reads only the stamp's record: the value goes back to
        None after the function was unregistered or its package switched
        off."""
        config = self._config("immediate")
        out = stamp_grading_basis(self._metrics(), config, on_submit=True, batch=True)
        assert out[self.METRIC]["value"] == pytest.approx(0.7)
        gb.unregister_release_value(self.METRIC)
        withdrawn = gb.withdraw_batch_release(out)
        assert withdrawn[self.METRIC]["value"] is None
        assert "review" not in withdrawn[self.METRIC]["details"]

        gb.register_release_value(self.METRIC, lambda m: 0.7)
        out = stamp_grading_basis(self._metrics(), config, on_submit=True, batch=True)
        monkeypatch.setattr(gb, "_owner_active", lambda owner: False)
        withdrawn = gb.withdraw_batch_release(out)
        assert withdrawn[self.METRIC]["value"] is None
        assert "review" not in withdrawn[self.METRIC]["details"]

    def test_without_a_function_the_value_is_the_writers(self):
        """An unregistered metric keeps the value its writer stored, also
        when its batch release is withdrawn."""
        config = self._config("immediate")
        metrics = {self.METRIC: {"value": 0.3, "details": {}}}
        out = stamp_grading_basis(metrics, config, on_submit=True, batch=True)
        assert out[self.METRIC]["value"] == 0.3
        assert gb.withdraw_batch_release(out)[self.METRIC]["value"] == 0.3

    def test_a_failing_or_odd_function_leaves_the_value(self):
        config = self._config("immediate")
        for fn in (lambda m: 1 / 0, lambda m: "0.7", lambda m: True):
            gb.register_release_value(self.METRIC, fn)
            try:
                metrics = {self.METRIC: {"value": None, "details": {}}}
                out = stamp_grading_basis(metrics, config, regrade=True)
                assert out[self.METRIC]["value"] is None
                assert out[self.METRIC]["details"]["review"]["status"] == "released"
            finally:
                gb.unregister_release_value(self.METRIC)

    def test_a_function_of_a_package_that_is_off_is_not_called(self, monkeypatch, valued):
        monkeypatch.setattr(gb, "_owner_active", lambda owner: False)
        out = stamp_grading_basis(self._metrics(), self._config("immediate"), regrade=True)
        assert out[self.METRIC]["value"] is None
        assert valued == []


class TestHeldOnSubmit:
    """A config with ``auto_release: false`` holds its grading on submit
    (core 2.92); every other config releases it as before."""

    def test_only_an_explicit_false_holds(self):
        assert holds_first_grading(_judge(auto_release=False))
        assert not holds_first_grading(_judge())
        assert not holds_first_grading(_judge(auto_release=True))
        # Not a boolean false: the key means nothing then, as before.
        assert not holds_first_grading(_judge(auto_release=0))
        assert not holds_first_grading(_judge(auto_release="false"))
        assert not holds_first_grading({"id": "c", "metric": "llm_judge_custom"})
        assert not holds_first_grading(None)

    def test_the_feedback_judge_holds_unless_told_to_release(self):
        """The feedback judge held its rows by itself before the key
        existed: it holds unless ``auto_release`` is exactly True."""
        feedback = {"id": "f", "metric": "llm_judge_feedback"}
        assert holds_first_grading(feedback)
        assert holds_first_grading({**feedback, "metric_parameters": {}})
        assert holds_first_grading({**feedback, "metric_parameters": {"auto_release": False}})
        assert holds_first_grading({**feedback, "metric_parameters": {"auto_release": "true"}})
        assert not holds_first_grading({**feedback, "metric_parameters": {"auto_release": True}})

    def test_any_method_can_hold_but_a_human_one_never(self):
        assert holds_first_grading(
            {"id": "b", "metric": "bleu", "metric_parameters": {"auto_release": False}}
        )
        assert not holds_first_grading(
            {"id": "k", "metric": "korrektur_custom", "metric_parameters": {"auto_release": False}}
        )

    def test_a_held_grading_on_submit_is_a_draft(self):
        config = _judge(auto_release=False)
        metrics = {"llm_judge_custom": {"value": 0.8, "details": {"rubric_id": "r1"}}}
        before = copy.deepcopy(metrics)

        out = stamp_grading_basis(metrics, config, on_submit=True)

        assert metrics == before
        details = out["llm_judge_custom"]["details"]
        assert details["review"] == {"status": "draft", "reason": HELD_REASON}
        assert details[FINGERPRINT_KEY] == scheme_fingerprint(config)
        assert details["rubric_id"] == "r1"
        # The score stays as the judge gave it; readers skip the draft.
        assert out["llm_judge_custom"]["value"] == 0.8

    def test_a_flat_row_and_a_method_without_a_scheme_are_held_too(self):
        flat = stamp_grading_basis(
            {"llm_judge_custom": 0.5, "raw_score": 0.5}, _judge(auto_release=False), on_submit=True
        )
        assert flat["llm_judge_custom_details"]["review"]["reason"] == HELD_REASON
        bleu = {"id": "b", "metric": "bleu", "metric_parameters": {"auto_release": False}}
        out = stamp_grading_basis({"bleu": {"value": 0.4}}, bleu, on_submit=True)
        assert out["bleu"]["details"] == {"review": {"status": "draft", "reason": HELD_REASON}}

    def test_without_the_key_nothing_changes(self):
        config = _judge()
        metrics = {"llm_judge_custom": {"value": 0.8}}
        assert stamp_grading_basis(metrics, config, on_submit=True) == stamp_grading_basis(
            metrics, config
        )
        bleu = {"bleu": {"value": 0.4}}
        assert stamp_grading_basis(bleu, {"id": "b", "metric": "bleu"}, on_submit=True) is bleu
        released = stamp_grading_basis(metrics, _judge(auto_release=True), on_submit=True)
        assert "review" not in released["llm_judge_custom"]["details"]

    def test_only_the_grading_on_submit_is_held(self):
        out = stamp_grading_basis({"llm_judge_custom": {"value": 0.8}}, _judge(auto_release=False))
        assert "review" not in out["llm_judge_custom"]["details"]

    def test_a_failed_result_is_not_held(self):
        config = _judge(auto_release=False)
        failed = stamp_grading_basis(
            {"llm_judge_custom": {"value": None, "error": "boom"}}, config, on_submit=True
        )
        assert "review" not in failed["llm_judge_custom"]["details"]
        flat_failed = stamp_grading_basis({"llm_judge_custom": None}, config, on_submit=True)
        assert "review" not in flat_failed["llm_judge_custom_details"]

    def test_a_review_the_writer_stored_is_kept(self):
        config = {
            "id": "f",
            "metric": "llm_judge_feedback",
            "metric_parameters": {"auto_release": False},
        }
        own_draft = {"status": "draft", "note": "the writer's"}
        metrics = {"llm_judge_feedback": {"value": None, "details": {"review": own_draft}}}
        out = stamp_grading_basis(metrics, config, on_submit=True)
        assert out["llm_judge_feedback"]["details"]["review"] == own_draft
        flat = stamp_grading_basis(
            {"llm_judge_custom": 0.5, "llm_judge_custom_details": {"review": {"status": "released"}}},
            _judge(auto_release=False),
            on_submit=True,
        )
        assert flat["llm_judge_custom_details"]["review"] == {"status": "released"}

    def test_a_held_draft_awaits_release(self):
        from metric_filters import metric_awaits_release, row_awaits_release

        held = stamp_grading_basis(
            {"llm_judge_custom": {"value": 0.8}}, _judge(auto_release=False), on_submit=True
        )
        assert row_awaits_release(held)
        assert metric_awaits_release(held, "llm_judge_custom")
        released = stamp_grading_basis({"llm_judge_custom": {"value": 0.8}}, _judge(), on_submit=True)
        assert not row_awaits_release(released)

    def test_a_held_draft_counts_as_graded_for_the_sweep(self):
        """The hourly sweep must not grade a held draft again: it keeps the
        judge's value, so it is a graded row waiting for its release."""
        from immediate_eval_dispatch import row_has_real_score_for

        held = stamp_grading_basis(
            {"llm_judge_custom": {"value": 0.8}}, _judge(auto_release=False), on_submit=True
        )
        assert row_has_real_score_for(held, {"llm_judge_custom"})
        flat = stamp_grading_basis(
            {"llm_judge_custom": 0.5}, _judge(auto_release=False), on_submit=True
        )
        assert row_has_real_score_for(flat, {"llm_judge_custom"})


class TestReleaseMode:
    """One release mode per project (core 2.100): stored on the project, else
    implied by its configs, and written into every config the worker hands
    on."""

    FEEDBACK = {"id": "f", "metric": "llm_judge_feedback", "metric_parameters": {}}
    PLAIN = {"id": "p", "metric": "llm_judge_custom", "metric_parameters": {}}
    HELD = {"id": "h", "metric": "llm_judge_custom", "metric_parameters": {"auto_release": False}}
    HUMAN = {"id": "k", "metric": "korrektur_falloesung", "metric_parameters": {}}

    def test_configs_imply_review_when_any_holds(self):
        assert gb.release_mode_from_configs([self.PLAIN, self.HELD]) == gb.RELEASE_REVIEW
        assert gb.release_mode_from_configs({"evaluation_configs": [self.HELD]}) == "review"
        assert gb.release_mode_from_configs([self.PLAIN]) == gb.RELEASE_IMMEDIATE
        assert gb.release_mode_from_configs([self.HUMAN]) == "immediate"
        assert gb.release_mode_from_configs(None) == "immediate"
        assert gb.release_mode_from_configs({"evaluation_configs": "junk"}) == "immediate"

    def test_a_feedback_config_without_the_key_implies_review(self):
        """Projects whose feedback config predates ``auto_release`` hold its
        results today and keep doing so."""
        assert gb.release_mode_from_configs([self.FEEDBACK]) == "review"
        released = {**self.FEEDBACK, "metric_parameters": {"auto_release": True}}
        assert gb.release_mode_from_configs([released, self.PLAIN]) == "immediate"

    def test_a_disabled_config_does_not_count(self):
        assert gb.release_mode_from_configs([{**self.HELD, "enabled": False}]) == "immediate"

    def test_the_stored_mode_wins(self):
        project = {"grading_release_mode": "immediate", "evaluation_config": {"evaluation_configs": [self.HELD]}}
        assert gb.project_release_mode(project) == "immediate"
        project["grading_release_mode"] = None
        assert gb.project_release_mode(project) == "review"

        class Row:
            grading_release_mode = "review"
            evaluation_config = {"evaluation_configs": [self.PLAIN]}

        assert gb.project_release_mode(Row()) == "review"

    def test_apply_writes_the_mode_into_every_automatic_config(self):
        configs = [self.PLAIN, self.HELD, self.FEEDBACK, self.HUMAN, "junk"]
        before = copy.deepcopy(configs)

        review = gb.apply_release_mode(configs, "review")
        immediate = gb.apply_release_mode(configs, "immediate")

        assert configs == before
        assert [holds_first_grading(c) for c in review[:3]] == [True, True, True]
        assert [holds_first_grading(c) for c in immediate[:3]] == [False, False, False]
        assert review[3] is self.HUMAN and review[4] == "junk"
        with pytest.raises(ValueError):
            gb.apply_release_mode(configs, "later")

    def test_review_holds_both_and_immediate_releases_only_regrades(self):
        (review,) = gb.apply_release_mode([self.PLAIN], "review")
        (immediate,) = gb.apply_release_mode([self.HELD], "immediate")
        metrics = {"llm_judge_custom": {"value": 0.6}}
        for kwargs, reason in (({"on_submit": True}, HELD_REASON), ({"regrade": True}, "regrade")):
            held = stamp_grading_basis(metrics, review, **kwargs)
            assert held["llm_judge_custom"]["details"]["review"] == {"status": "draft", "reason": reason}
            released = stamp_grading_basis(metrics, immediate, **kwargs)
            review_after = released["llm_judge_custom"]["details"].get("review")
            if kwargs.get("regrade"):
                assert review_after == {
                    "status": "released", "released_by": "judge", "reason": "regrade"
                }
            else:
                assert review_after is None


class TestOutdatedReason:
    def test_another_sheet_now(self):
        stored = {"rubric_id": "old", FINGERPRINT_KEY: "fp"}
        assert outdated_reason(stored, _judge(), current_rubric_id="new", current_fingerprint="fp") == REASON_SHEET
        assert outdated_reason(stored, _judge(), current_rubric_id="old", current_fingerprint="fp") is None
        # No usable sheet now: nothing to re-grade along.
        assert outdated_reason(stored, _judge(), current_rubric_id=None, current_fingerprint="fp") is None

    def test_another_scheme_now(self):
        stored = {FINGERPRINT_KEY: "old"}
        assert outdated_reason(stored, _judge(), current_rubric_id=None, current_fingerprint="new") == REASON_SCHEME
        assert outdated_reason(stored, _judge(), current_rubric_id=None, current_fingerprint="old") is None
        # A metric that is not tracked now cannot be compared.
        assert outdated_reason(stored, _judge(), current_rubric_id=None, current_fingerprint=None) is None

    def test_rows_without_a_fingerprint_ask_the_owning_package(self, registered):
        config = {"id": "f", "metric": "llm_judge_feedback", "metric_parameters": {"bareme": [2]}}
        assert outdated_reason({}, config, current_rubric_id=None, current_fingerprint="x") is None

        seen = []

        def legacy(stored, cfg):
            seen.append(stored)
            return stored["bareme"] != cfg["metric_parameters"]["bareme"]

        registered("llm_judge_feedback", scheme_keys=("bareme",), legacy_keys=("bareme",),
                   legacy_outdated=legacy)
        stale = {"bareme": [1], "noise": "x"}
        assert outdated_reason(stale, config, current_rubric_id=None, current_fingerprint="x") == REASON_SCHEME
        assert seen == [{"bareme": [1]}]  # only the declared keys reach it
        assert outdated_reason({"bareme": [2]}, config, current_rubric_id=None, current_fingerprint="x") is None

    def test_a_failing_legacy_check_counts_as_current(self, registered):
        def broken(stored, cfg):
            raise RuntimeError("boom")

        registered("llm_judge_feedback", scheme_keys=(), legacy_outdated=broken)
        config = {"id": "f", "metric": "llm_judge_feedback"}
        assert outdated_reason({}, config, current_rubric_id=None, current_fingerprint="x") is None


def test_peer_feedback_is_never_tracked():
    from human_graded_metrics import PEER_REVIEW_METRIC

    assert gb.config_is_tracked({"id": "p", "metric": PEER_REVIEW_METRIC}) is False
    assert gb.config_is_tracked({"id": "h", "metric": "korrektur_custom"}) is True
    assert gb.config_is_tracked({"id": "j", "metric": "llm_judge_custom"}) is True
    assert gb.config_is_tracked({"id": "b", "metric": "bleu"}) is False
