"""Deploy-critical regression guard: ``import tasks`` must stay light.

The beat scheduler and the API import the Celery app (``from tasks import app``)
but never compute neural metrics. The beat pod is sized as a tiny scheduler
(300m CPU / 384Mi) that holds exactly that one import, and every worker pool
imports it at startup (its probes used to re-import it on every run).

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
container's memory limit leaves room for
(``beat.resources.limits.memory`` in ``infra/helm/benger/values.yaml``).
"""

import os
import subprocess
import sys

HEAVY = ("torch", "spacy", "transformers", "sentence_transformers", "bert_score")

# The model provider SDKs. They load on first use (shared/ai_services) or when
# a model-calling worker pool preloads them before forking
# (worker_celery.PreloadAIServices); beat and the Celery CLI never need them.
PROVIDER_SDKS = ("openai", "anthropic", "google.genai", "cohere", "mistralai")

# The beat container is limited to 384Mi in infra/helm/benger/values.yaml
# (beat.resources.limits.memory) and holds one import of the app. A fresh
# `import tasks` peaked at ~192-200 MiB on 2026-12-13 with the provider SDKs
# loaded eagerly, at 380 MiB with torch pulled in, and at ~95-105 MiB on
# 2026-12-15 once the SDKs loaded lazily.
BEAT_APP_IMPORT_BUDGET_MIB = 160

# Modules a fresh `import tasks` adds to sys.modules: ~4,100 on 2026-12-15
# with the provider SDKs loaded eagerly; ~850 without the extended overlay and
# ~1,070 with it once they loaded lazily.
TASKS_IMPORT_MODULE_BUDGET = 1300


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


def test_import_tasks_does_not_load_the_model_provider_sdks():
    code = (
        "import tasks, sys; "
        f"loaded=[m for m in {PROVIDER_SDKS!r} if m in sys.modules]; "
        "print('LOADED=' + ','.join(loaded)); "
        "sys.exit(1 if loaded else 0)"
    )
    result = _fresh_import(code)
    assert result.returncode == 0, (
        "`import tasks` loaded a model provider SDK, which costs beat, every "
        "`celery call` and every pool that never calls a model about 3.5 CPU-seconds "
        "and 100 MiB. Import provider services inside the function that calls the "
        "model, or through the lazy names of ai_services / tasks.\n"
        f"stdout: {result.stdout}\nstderr: {result.stderr[-2000:]}"
    )


def test_worker_celery_imports_alone_without_shared_on_the_path():
    """Operator commands (`celery -A worker_celery inspect active`, the compose
    scheduler's `celery -A worker_celery call ...`) load only the Celery app.
    The image's PYTHONPATH is /app alone, so worker_celery must find /shared
    itself, and it must not pull in tasks.py or the provider SDKs."""
    workers_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    code = (
        "import sys; import worker_celery; "
        f"loaded=[m for m in ('tasks',) + {PROVIDER_SDKS!r} if m in sys.modules]; "
        "print('LOADED=' + ','.join(loaded)); "
        "sys.exit(1 if loaded else 0)"
    )
    env = dict(os.environ, PYTHONPATH=workers_dir)
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        env=env,
        cwd=workers_dir,
        timeout=120,
        check=False,
    )
    assert (
        result.returncode == 0
    ), f"stdout: {result.stdout}\nstderr: {result.stderr[-2000:]}"


def _worker_loads_provider_sdks(queues, environment="development", block_openai=False):
    """Build (do not start) a worker for ``queues`` in a fresh interpreter and
    report whether its main process loaded the provider SDKs."""
    code = (
        "import sys\n"
        + ("sys.modules['openai'] = None\n" if block_openai else "")
        + "from tasks import app\n"
        f"app.WorkController(queues={list(queues)!r}, pool_cls='solo')\n"
        "print('ANTHROPIC=%s' % ('anthropic' in sys.modules))\n"
    )
    env = dict(
        os.environ,
        PYTHONPATH=os.pathsep.join(p for p in sys.path if p),
        ENVIRONMENT=environment,
    )
    return subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
        check=False,
    )


def test_model_calling_worker_preloads_the_provider_sdks_before_forking():
    result = _worker_loads_provider_sdks(["generation", "evaluation"])
    assert result.returncode == 0, result.stderr[-2000:]
    assert "ANTHROPIC=True" in result.stdout


def test_model_free_worker_skips_the_provider_sdks():
    result = _worker_loads_provider_sdks(["emails"])
    assert result.returncode == 0, result.stderr[-2000:]
    assert "ANTHROPIC=False" in result.stdout


def test_production_worker_refuses_to_start_when_a_provider_sdk_is_broken():
    result = _worker_loads_provider_sdks(
        ["interactive"], environment="production", block_openai=True
    )
    assert result.returncode != 0
    assert "refusing to start" in result.stderr


def test_import_tasks_module_count_stays_within_budget():
    """Every process that imports the app pays for each module it pulls in:
    beat and every worker pool at startup, and any probe or operator command
    pointed at ``-A tasks`` (a probe that did so cost about 5 CPU-seconds per
    run). The count is a stable proxy for that work, unlike CPU time, which
    varies with the machine. Lower the budget when the import gets lighter."""
    budget = TASKS_IMPORT_MODULE_BUDGET
    code = (
        "import sys; before = set(sys.modules); import tasks; "
        "print('ADDED=%d' % len(set(sys.modules) - before))"
    )
    result = _fresh_import(code)
    assert (
        result.returncode == 0
    ), f"stdout: {result.stdout}\nstderr: {result.stderr[-2000:]}"
    added = int(result.stdout.rsplit("ADDED=", 1)[1].split()[0])
    assert added <= budget, (
        f"`import tasks` now loads {added} modules, above the budget of {budget}. Keep the "
        "new import lazy (inside the function or task that needs it), or raise "
        "TASKS_IMPORT_MODULE_BUDGET if the module really has to load with the app."
    )


def test_import_tasks_stays_within_the_beat_memory_budget():
    """Beat holds one import of the app in its 384Mi limit (~100 MiB peak RSS
    on 2026-12-15). A module that makes the import much heavier leaves beat
    too little room and gets it OOM-killed."""
    budget = BEAT_APP_IMPORT_BUDGET_MIB
    # VmHWM is the peak RSS of this interpreter's own address space. Not
    # ru_maxrss: Linux carries the forking parent's peak across fork+exec, so
    # it would report the pytest process's RSS instead of the import's.
    code = (
        "import tasks; "
        "hwm = next(l for l in open('/proc/self/status') if l.startswith('VmHWM:')); "
        "print('PEAK_MIB=%d' % (int(hwm.split()[1]) // 1024))"
    )
    result = _fresh_import(code)
    assert (
        result.returncode == 0
    ), f"stdout: {result.stdout}\nstderr: {result.stderr[-2000:]}"
    peak = int(result.stdout.rsplit("PEAK_MIB=", 1)[1].split()[0])
    assert peak <= budget, (
        f"`import tasks` peaked at {peak} MiB RSS, above the {budget} MiB the beat container "
        "is sized for (beat.resources.limits.memory in infra/helm/benger/values.yaml). "
        "Keep the new import lazy (inside the task body), or raise this budget together with "
        "that limit."
    )
