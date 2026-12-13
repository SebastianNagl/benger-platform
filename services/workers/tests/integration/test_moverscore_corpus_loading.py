"""The run's MoverScore corpus is read in chunks, and stays the same corpus.

``prepare_run_corpora`` used to load every generation of the project as a
whole ORM row (prompt, reasoning, request record and all) at once, which ran
a worker out of memory on ZJS Fälle. It now reads only the columns the corpus
needs, a chunk at a time. Order and content of the corpus decide the IDF and
its ``idf_version``, so they must not change.
"""

import pytest
from evaluation import moverscore_corpus
from evaluation.moverscore_corpus import (
    collect_corpora,
    corpus_plan,
    prepare_run_corpora,
)
from models import Generation
from project_models import Annotation, Task

pytestmark = [pytest.mark.integration, pytest.mark.database]

CONFIGS = [
    {
        "id": "mover",
        "metric": "moverscore",
        "prediction_fields": ["model:answer", "human:answer"],
        "reference_fields": ["task.solution"],
        "metric_parameters": {},
        "enabled": True,
    }
]


def result(text):
    return [{"from_name": "answer", "type": "textarea", "value": {"text": [text]}}]


def whole_row_corpora(db, plan):
    """The corpus as the earlier whole-row loader collected it."""
    data = {t.id: t.data for t in db.query(Task).filter(Task.id.in_(plan.task_ids))}
    refs = {}
    for annotation in db.query(Annotation).filter(
        Annotation.task_id.in_(plan.task_ids), Annotation.was_cancelled.is_(False)
    ):
        refs.setdefault(annotation.task_id, annotation.result or [])
    generations = {
        g.id: g
        for g in db.query(Generation).filter(
            Generation.id.in_([g for _t, g, _d in plan.gen_cells])
        )
    }
    annotations = {
        a.id: a
        for a in db.query(Annotation).filter(
            Annotation.id.in_([a for _t, a, _d in plan.ann_cells])
        )
    }
    subjects = [("model", t, generations[g]) for t, g, _d in plan.gen_cells]
    subjects += [("human", t, annotations[a]) for t, a, _d in plan.ann_cells]
    return collect_corpora(CONFIGS, subjects, data, refs)


def test_chunked_columns_collect_the_same_corpus_in_the_same_order(
    db_conn, monkeypatch, make_user, make_llm_model, make_project, make_task,
    make_generation, make_annotation,
):
    user = make_user()
    project = make_project(created_by=user.id)
    models = [make_llm_model(provider="OpenAI") for _ in range(3)]
    for index in range(5):
        task = make_task(
            project.id, {"solution": f"Musterlösung {index}: Anspruch gemäß § 433 BGB."},
            created_by=user.id,
        )
        for number, model in enumerate(models):
            _rg, generation = make_generation(
                project.id, task.id, model.id, user.id,
                response_content=f"Rohtext {index}-{number}",
            )
            generation.parsed_annotation = result(f"Antwort {index}-{number} 😀 请求权")
            generation.reasoning = "Überlegung " * 2000
        make_annotation(project.id, task.id, user.id, result(f"Studentin {index}"))
    db_conn.commit()

    plan = corpus_plan(db_conn, project.id, CONFIGS)
    assert len(plan.gen_cells) == 15 and len(plan.ann_cells) == 5
    expected = whole_row_corpora(db_conn, plan)

    monkeypatch.setattr(moverscore_corpus, "SUBJECT_CHUNK", 2)
    monkeypatch.setattr(moverscore_corpus, "freeze_corpora", lambda corpora, _c: corpora)
    actual = prepare_run_corpora(db_conn, plan, CONFIGS)

    assert actual == expected
    (corpus,) = actual.values()
    assert len(corpus["hypotheses"]) == 20 and len(corpus["references"]) == 5
