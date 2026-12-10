"""The test stack's worker states its fork count and consumes every queue
(``scripts/check_celery_queue_pools.py``, ``e2e_worker_errors``).

``infra/docker-compose.test.yml`` runs one worker for the Playwright E2E
specs. It used to run the image's CMD, which sets no ``--concurrency``, so
Celery started one fork per host CPU inside the 4G limit: 16 forks on a
developer machine, SIGKILLed one after another during the all-metrics
evaluation of the QA full-workflow spec. The compose file itself is checked
by the script in the Python Lint job, because this container cannot see
``infra/``; these tests pin the rule the script applies.
"""

import importlib.util
from pathlib import Path

QUEUES = {"interactive", "evaluation", "bulk"}


def _script():
    path = Path(__file__).resolve().parents[1] / "scripts" / "check_celery_queue_pools.py"
    spec = importlib.util.spec_from_file_location("check_celery_queue_pools", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _compose(command):
    worker = {"image": "workers"}
    if command is not None:
        worker["command"] = command
    return {"services": {"test-worker": worker}}


def test_a_worker_with_a_fork_count_and_every_queue_passes():
    command = ["celery", "-A", "tasks", "worker", "--concurrency=2", "-Q", "interactive,evaluation,bulk"]
    assert _script().e2e_worker_errors(_compose(command), QUEUES) == []


def test_the_image_cmd_sets_no_fork_count():
    errors = _script().e2e_worker_errors(_compose(None), QUEUES)
    assert len(errors) == 1
    assert "no command list" in errors[0]


def test_a_command_without_concurrency_is_rejected():
    command = ["celery", "-A", "tasks", "worker", "-Q", "interactive,evaluation,bulk"]
    errors = _script().e2e_worker_errors(_compose(command), QUEUES)
    assert len(errors) == 1
    assert "no --concurrency" in errors[0]


def test_a_queue_the_worker_does_not_consume_is_named():
    command = ["celery", "-A", "tasks", "worker", "--concurrency=2", "-Q", "interactive, evaluation"]
    errors = _script().e2e_worker_errors(_compose(command), QUEUES)
    assert len(errors) == 1
    assert "['bulk']" in errors[0]
