"""Deploy-critical regression guard: ``import tasks`` must stay light.

The beat scheduler and the API import the Celery app (``from tasks import app``)
but never compute neural metrics. The beat pod is sized as a tiny scheduler
(300m CPU / 384Mi) that holds exactly that one import, and the worker pools'
probes re-import it inside their pods.

If importing ``tasks`` eagerly drags in the neural ML stack (torch, spacy,
transformers, sentence-transformers, bert_score — ~7s + ~500Mi), the probes
time out, pods never go Ready, ``helm --wait`` never completes, and EVERY
deploy times out and rolls back.

This regressed once during the Tier-2 worker decomposition (``from tasks import
app`` went 1.7s/no-ML -> 7.2s/torch via an eager ``ml_evaluation`` import). The
heavy libs are now imported lazily (inside the backends under
``ml_evaluation/backends/``); they load only when a neural metric is actually
computed.

These tests run ``import tasks`` in a FRESH interpreter (so imports from other
tests in this process can't mask the regression): none of the heavy libs may be
pulled in, and the import's peak RSS must stay within the budget the beat
container's memory limit is checked against
(``scripts/check_celery_queue_pools.py``, ``BEAT_APP_IMPORT_BUDGET_MIB``).
"""

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

HEAVY = ("torch", "spacy", "transformers", "sentence_transformers", "bert_score")


def _fresh_import(code: str) -> subprocess.CompletedProcess:
    # Mirror this process's import path so `import tasks` resolves identically.
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(p for p in sys.path if p))
    return subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
        check=False,
    )


def test_import_tasks_does_not_eagerly_load_neural_ml():
    code = (
        "import tasks, sys; "
        f"heavy=[m for m in {HEAVY!r} if m in sys.modules]; "
        "print('HEAVY=' + ','.join(heavy)); "
        "sys.exit(1 if heavy else 0)"
    )
    result = _fresh_import(code)
    assert result.returncode == 0, (
        "`import tasks` eagerly loaded the neural ML stack — this breaks the worker "
        "probes, the beat's memory and every deploy. Keep ml_evaluation's heavy imports lazy.\n"
        f"stdout: {result.stdout}\nstderr: {result.stderr[-2000:]}"
    )


def _beat_import_budget_mib() -> int:
    path = Path(__file__).resolve().parents[1] / "scripts" / "check_celery_queue_pools.py"
    spec = importlib.util.spec_from_file_location("check_celery_queue_pools", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.BEAT_APP_IMPORT_BUDGET_MIB


def test_import_tasks_stays_within_the_beat_memory_budget():
    """Beat holds one import of the app in its 384Mi limit (~200 MiB peak RSS
    on 2026-12-13, with both overlays). A module that makes the import much
    heavier leaves beat too little room and gets it OOM-killed."""
    budget = _beat_import_budget_mib()
    code = (
        "import resource, tasks; "
        "print('PEAK_MIB=%d' % (resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024))"
    )
    result = _fresh_import(code)
    assert result.returncode == 0, f"stdout: {result.stdout}\nstderr: {result.stderr[-2000:]}"
    peak = int(result.stdout.rsplit("PEAK_MIB=", 1)[1].split()[0])
    assert peak <= budget, (
        f"`import tasks` peaked at {peak} MiB RSS, above the {budget} MiB the beat container "
        "is sized for (BEAT_APP_IMPORT_BUDGET_MIB in scripts/check_celery_queue_pools.py). "
        "Keep the new import lazy (inside the task body), or raise the budget together with "
        "beat.resources.limits.memory in infra/helm/benger/values.yaml."
    )
