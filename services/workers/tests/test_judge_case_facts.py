"""The LLM judge finds the case facts under the field the project uses.

ZJS Fälle tasks keep the facts under ``Aufgabe`` (keys Aufgabe,
Musterlösung, Titel, Bereich, Autoren, Fundstelle, lexam_course,
ip_cleared). The Falllösung judge read only ``sachverhalt`` and the shared
context builder only ``text`` | ``input`` | ``sachverhalt``, so 24,501 ZJS
Fälle judge prompts said "(Kein Sachverhalt angegeben)". The facts now come
from the config's ``metric_parameters.facts_field``, else the field the
generation prompt fills in, else ``sachverhalt`` | ``aufgabe`` | ``text`` |
``input`` (shared/case_facts.py). Benchathon (key ``sachverhalt``) keeps its
prompts.
"""

import os
import sys
import types
from unittest.mock import MagicMock, patch

import pytest

workers_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if workers_root not in sys.path:
    sys.path.insert(0, workers_root)

import tasks as tasks_module  # noqa: E402
from evaluation import cell_evaluator  # noqa: E402

ZJS_FACTS = "A verkauft B ein Fahrrad, das ihm nicht gehört. Wie ist die Rechtslage?"
ZJS_TASK = {
    "Aufgabe": ZJS_FACTS,
    "Musterlösung": "B hat gutgläubig Eigentum erworben (§ 932 BGB).",
    "Titel": "Fahrradfall",
    "Bereich": "Zivilrecht",
    "Autoren": "Muster",
    "Fundstelle": "ZJS 2020, 1",
    "lexam_course": "Civil Law",
    "ip_cleared": "yes",
}
BENCHATHON_TASK = {
    "bereich": "Strafrecht",
    "sachverhalt": "T nimmt das Rad des O mit.",
    "musterlösung": "Strafbarkeit nach § 242 StGB.",
}
# The ZJS Fälle prompt structure (publications/LEXam_DE/configs): the course
# next to the facts.
ZJS_STRUCTURE = {
    "instruction_prompt": {
        "template": "You are an expert in {{course_name}}.\n\nQuestion:\n{{question}}",
        "fields": {"course_name": "$lexam_course", "question": "$Aufgabe"},
    }
}
BENCHATHON_STRUCTURE = {
    "instruction_prompt": {
        "template": "You are an expert in {{course_name}}.\n\nQuestion:\n{{question}}",
        "fields": {"course_name": "$bereich", "question": "$sachverhalt"},
    }
}


# ---------------------------------------------------------------------------
# Shared context builder (every llm_judge_* lane)
# ---------------------------------------------------------------------------


# The rows go through the grading writer; these fake sessions take them
# as ORM adds (conftest.orm_grading_writes).
pytestmark = pytest.mark.usefixtures("orm_grading_writes")


def test_context_finds_the_zjs_facts_under_aufgabe():
    from evaluation.cell_evaluator import _build_judge_context

    context = _build_judge_context(ZJS_TASK)

    assert context == ZJS_FACTS
    assert "Musterlösung" not in context and "§ 932" not in context


def test_context_takes_the_field_the_generation_prompt_reads():
    from evaluation.cell_evaluator import _build_judge_context

    task = {"fall": "Der lange Fall mit allen Tatsachen.", "Bereich": "Zivilrecht"}
    assert (
        _build_judge_context(task, prompt_paths=["Bereich", "fall"])
        == "Der lange Fall mit allen Tatsachen."
    )


def test_context_prefers_the_configured_facts_field():
    from evaluation.cell_evaluator import _build_judge_context

    task = {"sachverhalt": "Kurz.", "Langtext": "Der ausführliche Sachverhalt."}
    assert _build_judge_context(task, facts_field="langtext") == "Der ausführliche Sachverhalt."


def test_benchathon_context_is_unchanged():
    from evaluation.cell_evaluator import _build_judge_context

    expected = BENCHATHON_TASK["sachverhalt"]
    assert _build_judge_context(BENCHATHON_TASK) == expected
    assert (
        _build_judge_context(BENCHATHON_TASK, prompt_paths=["bereich", "sachverhalt"])
        == expected
    )


# ---------------------------------------------------------------------------
# Prompt paths the default reads
# ---------------------------------------------------------------------------


def test_prompt_facts_paths_of_one_structure_or_all():
    generation_config = {
        "prompt_structures": {
            "zjs": ZJS_STRUCTURE,
            "other": {"instruction_prompt": "Sachverhalt:\n$fall\n\nLösung: $musterloesung"},
        }
    }
    from case_facts import prompt_facts_paths as paths

    assert paths(generation_config, "zjs") == ["lexam_course", "Aufgabe"]
    # Unknown or missing key: every structure; sensitive paths never count.
    assert paths(generation_config, None) == ["lexam_course", "Aufgabe", "fall"]
    assert paths(generation_config, "gone") == ["lexam_course", "Aufgabe", "fall"]
    assert paths(None, None) == []
    assert paths({"prompt_structures": ["legacy"]}, None) == []


# ---------------------------------------------------------------------------
# Bulk cells: the Falllösung judge receives the facts
# ---------------------------------------------------------------------------


class _Query:
    def __init__(self, result):
        self._result = result

    def filter(self, *args, **kwargs):
        return self

    def with_for_update(self, *args, **kwargs):
        return self

    def first(self):
        return self._result

    def scalar(self):
        return self._result


class _Session:
    def __init__(self, rows):
        self.rows = rows
        self.expire_on_commit = True

    def query(self, entity):
        return _Query(self.rows.get(getattr(entity, "__name__", None)))

    def add(self, row):
        self.added = row

    def commit(self):
        pass

    def rollback(self):
        pass

    def close(self):
        pass


class _Judge:
    score_scale = "0-1"
    ai_service = object()
    judge_model = "judge-model"
    temperature = 0.0
    max_tokens = 1000
    thinking_budget = None
    reasoning_effort = None

    def is_multidim_mode(self):
        return False


def _falloesung_config(metric_parameters=None):
    return {
        "id": "c1",
        "metric": "llm_judge_falloesung",
        "prediction_fields": ["__all_model__"],
        "reference_fields": ["Musterlösung"],
        "metric_parameters": metric_parameters or {},
    }


# Counts the cells handed to tasks._record_gradings_without_facts.
RECORDED_WITHOUT_FACTS = []
# The rows the last _run wrote.
UPSERTED = []


def _run(cell, rows, config, inline_judge=None):
    """Run one bulk cell with a fake Falllösung hook (or ``inline_judge``);
    returns the kwargs the hook (or inline_judge_row) received."""
    calls = []
    RECORDED_WITHOUT_FACTS.clear()
    UPSERTED.clear()

    def _upsert(session, rows):
        UPSERTED.extend(rows)
        return len(rows), len(rows), 0, len(rows)

    def _hook(**kwargs):
        calls.append(kwargs)
        return {"score": 0.5}

    def _inline_row(judge, **kwargs):
        calls.append(kwargs)
        return {**kwargs["row"], "metrics": {}, "passed": True}

    db = _Session(rows)
    judge = _Judge()
    judge_runs = {
        "c1": [
            {
                "evaluator": judge,
                "judge_run_id": "jr-c1",
                "judge_model_id": "judge-model",
                "run_index": 0,
            }
        ]
    }
    with patch.object(tasks_module, "SessionLocal", return_value=db), \
            patch.object(tasks_module, "_record_cell_attempt", return_value=1), \
            patch.object(
                tasks_module,
                "_reconstruct_judge_evaluators_for_cell",
                return_value=(judge_runs, {"c1": judge}),
            ), \
            patch.object(tasks_module, "_build_sample_evaluator_for_cell", return_value=MagicMock()), \
            patch.object(
                tasks_module,
                "_bulk_upsert_task_evaluations",
                side_effect=_upsert,
            ), \
            patch.object(tasks_module, "_bump_evaluation_counters"), \
            patch.object(tasks_module, "_publish_progress"), \
            patch.object(cell_evaluator, "resolve_inline_judge", return_value=inline_judge), \
            patch.object(cell_evaluator, "inline_judge_row", side_effect=_inline_row), \
            patch.object(
                tasks_module,
                "_record_gradings_without_facts",
                side_effect=lambda session, eid, n: RECORDED_WITHOUT_FACTS.append(n),
            ), \
            patch.object(cell_evaluator, "inactive_inline_judge_owner", return_value=None), \
            patch(
                "extension_registry.require_worker_attr",
                return_value=lambda: _hook,
            ):
        common = dict(
            evaluation_id="eval-1",
            task_id="t1",
            project_id="p1",
            configs_for_cell=[config],
            judge_run_ids_by_config={},
            default_judge_run_id="jr-default",
            organization_id=None,
            triggered_by_user_id="u1",
        )
        if cell == "generation":
            result = cell_evaluator.evaluate_generation_cell_impl(
                None, generation_id="g1", **common
            )
        else:
            result = cell_evaluator.evaluate_annotation_cell_impl(
                None, annotation_id="a1", **common
            )
    assert result["status"] == "ok", result
    assert len(calls) == 1, calls
    return calls[0]


def _rows(task_data, generation_config=None, structure_key=None):
    return {
        "Generation": types.SimpleNamespace(
            id="g1",
            response_content="Die Antwort des Modells.",
            parsed_annotation=None,
            model_id="m1",
            parse_status="success",
            structure_key=structure_key,
        ),
        "Annotation": types.SimpleNamespace(
            id="a1",
            result=[
                {
                    "from_name": "loesung",
                    "to_name": "text",
                    "type": "textarea",
                    "value": {"text": ["Die Lösung der Kandidatin."]},
                }
            ],
            completed_by="u2",
            was_cancelled=False,
        ),
        "Task": types.SimpleNamespace(id="t1", data=task_data),
        "Project": types.SimpleNamespace(
            id="p1", generation_config=generation_config, evaluation_config=None
        ),
    }


@pytest.mark.parametrize("cell", ["generation", "annotation"])
def test_falloesung_judge_gets_the_zjs_facts(cell):
    config = _falloesung_config()
    if cell == "annotation":
        config["prediction_fields"] = ["human:loesung"]
    kwargs = _run(cell, _rows(ZJS_TASK), config)

    assert kwargs["sachverhalt"] == ZJS_FACTS
    assert kwargs["musterloesung"] == ZJS_TASK["Musterlösung"]


@pytest.mark.parametrize("cell", ["generation", "annotation"])
def test_a_graded_row_keeps_the_full_answer_and_reference(cell):
    """The row stores the whole answer and Musterlösung the score was
    computed on, not a 1,000 character copy (which looked cut off next to
    the score on the evaluation result page)."""
    answer = "Gutachten. " + "Der Verweis war rechtmäßig. " * 200
    muster = "Musterlösung. " + "X ist strafbar gemäß § 223 StGB. " * 600
    rows = _rows({**ZJS_TASK, "Musterlösung": muster})
    rows["Generation"].response_content = answer
    rows["Annotation"].result[0]["value"]["text"] = [answer]
    config = _falloesung_config()
    if cell == "annotation":
        config["prediction_fields"] = ["human:loesung"]
    _run(cell, rows, config)

    (row,) = UPSERTED
    assert len(answer) > 1000 and len(muster) > 1000
    assert row["prediction"] == answer
    assert row["ground_truth"] == muster


def test_falloesung_judge_reads_the_field_of_the_generation_prompt():
    task = {"fall": "Der Fall mit allen Tatsachen.", "lexam_course": "Civil Law", "loesung": "L"}
    structure = {
        "instruction_prompt": {
            "template": "{{course}}\n{{fall}}",
            "fields": {"course": "$lexam_course", "fall": "$fall"},
        }
    }
    config = _falloesung_config()
    config["reference_fields"] = ["loesung"]
    kwargs = _run(
        "generation",
        _rows(task, {"prompt_structures": {"s1": structure}}, structure_key="s1"),
        config,
    )

    assert kwargs["sachverhalt"] == "Der Fall mit allen Tatsachen."


def test_falloesung_judge_reads_the_configured_facts_field():
    task = {**ZJS_TASK, "Angabe": "Die vollständige Angabe."}
    kwargs = _run("generation", _rows(task), _falloesung_config({"facts_field": "Angabe"}))

    assert kwargs["sachverhalt"] == "Die vollständige Angabe."


def test_benchathon_falloesung_prompt_is_unchanged():
    config = _falloesung_config()
    config["reference_fields"] = ["musterlösung"]
    kwargs = _run(
        "generation",
        _rows(BENCHATHON_TASK, {"prompt_structures": {"lexam": BENCHATHON_STRUCTURE}}, "lexam"),
        config,
    )

    assert kwargs["sachverhalt"] == BENCHATHON_TASK["sachverhalt"]


# ---------------------------------------------------------------------------
# Grading on submit (immediate lanes)
# ---------------------------------------------------------------------------


def test_immediate_falloesung_gets_the_zjs_facts():
    from evaluation import orchestration

    captured = {}

    def _compute(**kwargs):
        captured.update(kwargs)
        return {"status": "completed"}

    job = {
        "metric_type": "llm_judge_falloesung",
        "metric_params": {},
        "field_name": "loesung",
        "prediction_value": "Die Lösung.",
        "reference_value": "",
        "judge_run_id": "jr-1",
        "evaluation_config_id": "c1",
        "record_id": "r1",
    }
    with patch("extension_registry.require_worker_attr", return_value=lambda: _compute), \
            patch.object(orchestration, "_hold_written_row"), \
            patch.object(orchestration, "_with_judge_max_tokens", side_effect=lambda d, m, p: p):
        orchestration._persist_config_job(
            _Session(_rows(ZJS_TASK)),
            job=job,
            dispatch_eval_id="e1",
            project_id="p1",
            task_id="t1",
            annotation_id="a1",
            organization_id=None,
            user_id="u1",
            task_data=ZJS_TASK,
        )

    assert captured["task_data"]["sachverhalt"] == ZJS_FACTS
    assert captured["task_data"]["Musterlösung"] == ZJS_TASK["Musterlösung"]


def test_immediate_falloesung_keeps_benchathon_task_data():
    from evaluation import orchestration

    db = _Session(_rows(BENCHATHON_TASK))
    config = _falloesung_config()
    data = orchestration._with_case_facts(db, "p1", BENCHATHON_TASK, config, "run-1")
    assert data == BENCHATHON_TASK
    assert orchestration._with_case_facts(db, "p1", {"other": ""}, config, "run-1") == {
        "other": ""
    }


def test_immediate_single_criterion_judge_gets_the_case_context():
    """The per-criterion grading on submit sent an empty context; it now
    sends the bulk cells' context and the task data."""
    judge = MagicMock()
    judge.ai_service = MagicMock()
    judge.is_multidim_mode.return_value = False
    judge.score_scale = "0-1"
    judge.criteria = ["correctness"]
    judge._evaluate_single_criterion.return_value = {"score": 0.7}

    with patch(
        "ml_evaluation.llm_judge_evaluator.create_llm_judge_for_user", return_value=judge
    ), patch.object(tasks_module, "_get_provider_from_model", return_value="openai"):
        result = tasks_module._evaluate_llm_judge_single(
            db=_Session(_rows(ZJS_TASK)),
            record_id="r1",
            immediate_eval_id="i1",
            project_id="p1",
            task_id="t1",
            annotation_id="a1",
            user_id="u1",
            field_name="loesung",
            metric_type="llm_judge_correctness",
            prediction="Die Lösung.",
            reference="ref",
            metric_params={"judge_model": "gpt-4o"},
            organization_id=None,
        )

    assert result["status"] == "completed", result
    _, kwargs = judge._evaluate_single_criterion.call_args
    assert kwargs["context"] == ZJS_FACTS
    assert kwargs["task_data"] == ZJS_TASK


# ---------------------------------------------------------------------------
# Gradings without facts are counted on the run
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("cell", ["generation", "annotation"])
def test_a_blind_grading_is_counted_on_the_run(cell):
    """The task has a facts-like field no rule finds (no prompt names it, no
    facts field is set): the judge grades without facts, and the run says so."""
    config = _falloesung_config()
    config["reference_fields"] = ["loesung"]
    if cell == "annotation":
        config["prediction_fields"] = ["human:loesung"]
    kwargs = _run(cell, _rows({"Fall": "Der Fall.", "loesung": "L"}), config)

    assert kwargs["sachverhalt"] == ""
    assert RECORDED_WITHOUT_FACTS == [1]


@pytest.mark.parametrize(
    "task, structure",
    [(ZJS_TASK, ZJS_STRUCTURE), (ZJS_TASK, None), (BENCHATHON_TASK, BENCHATHON_STRUCTURE)],
)
def test_gradings_with_facts_are_not_counted(task, structure):
    config = _falloesung_config()
    config["reference_fields"] = ["Musterlösung", "musterlösung"]
    generation_config = {"prompt_structures": {"s": structure}} if structure else None
    kwargs = _run("generation", _rows(task, generation_config, "s"), config)

    assert kwargs["sachverhalt"]
    assert RECORDED_WITHOUT_FACTS == []


def test_the_configured_facts_field_ends_the_count():
    config = _falloesung_config({"facts_field": "Fall"})
    config["reference_fields"] = ["loesung"]
    kwargs = _run("generation", _rows({"Fall": "Der Fall.", "loesung": "L"}), config)

    assert kwargs["sachverhalt"] == "Der Fall."
    assert RECORDED_WITHOUT_FACTS == []


def test_inline_judges_receive_the_facts_under_sachverhalt():
    """Extension judges (feedback, Bewertungsbogen) read task_data
    ["sachverhalt"] themselves: they get the resolved ZJS facts there."""
    config = _falloesung_config()
    config["metric"] = "llm_judge_feedback"
    kwargs = _run("generation", _rows(ZJS_TASK), config, inline_judge=object())

    assert kwargs["task_data"]["sachverhalt"] == ZJS_FACTS
    assert kwargs["task_data"]["Aufgabe"] == ZJS_FACTS


def test_immediate_blind_grading_is_counted_on_the_run():
    from evaluation import orchestration

    recorded = []
    with patch.object(
        tasks_module,
        "_record_gradings_without_facts",
        side_effect=lambda session, eid, n: recorded.append((eid, n)),
    ):
        data = orchestration._with_case_facts(
            _Session(_rows({})), "p1", {"Fall": "F"}, _falloesung_config(), "run-1"
        )
        assert data == {"Fall": "F"}
        assert recorded == [("run-1", 1)]
        orchestration._with_case_facts(
            _Session(_rows({})), "p1", ZJS_TASK, _falloesung_config(), "run-1"
        )
        assert recorded == [("run-1", 1)]
