"""A reference `task.musterloesung` finds a `musterlösung` column in the worker.

The config wizard ticks the same column (`foldFieldKey`), so what the screen
shows as the reference is what the judge reads.
"""

from types import SimpleNamespace

from evaluation.cell_evaluator import _first_task_reference


def test_first_task_reference_reads_umlaut_column():
    task = SimpleNamespace(data={"musterlösung": "Lösung"})
    assert _first_task_reference(task, ["task.musterloesung"]) == "Lösung"


def test_first_task_reference_prefers_exact_column_and_skips_missing():
    task = SimpleNamespace(data={"musterloesung": "a", "musterlösung": "b"})
    assert _first_task_reference(task, ["task.gone", "task.musterloesung"]) == "a"
