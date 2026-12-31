"""Analysis Celery tasks: analysis runs, frame hashes and code validation.

Split out of ``services/workers/tasks.py``; behaviour unchanged. The task names, queues
and decorator arguments are the original ones. Names that live in ``tasks`` (the database
session, the logger, helpers other modules also call) are read through the ``tasks`` module
at call time, so patching ``tasks.<name>`` keeps working.
"""

from typing import Any, Dict

import tasks
from worker_celery import app


# One analysis run of a variant experiment (services/shared/analysis): the
# frame of the run's spec over the project's generations, every estimand,
# the estimates. Minutes and CPU-bound, so its own `analysis` queue. The body
# is idempotent for a redelivered message (a finished run is left alone, a
# run a dead worker left `running` is recomputed), and the numeric stack is
# imported inside it, so `import tasks` stays light.
@app.task(
    name="tasks.run_analysis",
    bind=True,
    acks_late=True,
    max_retries=0,
)
def run_analysis(self, run_id: str) -> Dict[str, Any]:
    try:
        from analysis_jobs.service import run_analysis_impl

        return run_analysis_impl(run_id, session_factory=tasks.SessionLocal)
    except Exception as exc:
        from analysis_jobs.service import fail_escaped_run

        return fail_escaped_run(run_id, exc, session_factory=tasks.SessionLocal)


# The frame hash of an analysis spec without the analysis
# (analysis_jobs.frame_hash): the same frame read as tasks.run_analysis, only
# its content hash is kept. Same queue and idempotence as the run.
@app.task(
    name="tasks.hash_analysis_frame",
    bind=True,
    acks_late=True,
    max_retries=0,
)
def hash_analysis_frame(self, check_id: str) -> Dict[str, Any]:
    try:
        from analysis_jobs.frame_hash import hash_frame_impl

        return hash_frame_impl(check_id, session_factory=tasks.SessionLocal)
    except Exception as exc:
        from analysis_jobs.frame_hash import fail_escaped_hash

        return fail_escaped_hash(check_id, exc, session_factory=tasks.SessionLocal)


# A code validation (analysis_jobs.coding): the automatic codes of a coding
# project's tasks against its human codes. Idempotent like run_analysis.
@app.task(
    name="tasks.run_code_validation",
    bind=True,
    acks_late=True,
    max_retries=0,
)
def run_code_validation(self, validation_id: str) -> Dict[str, Any]:
    try:
        from analysis_jobs.coding import run_code_validation_impl

        return run_code_validation_impl(validation_id, session_factory=tasks.SessionLocal)
    except Exception as exc:
        from analysis_jobs.coding import fail_escaped_validation

        return fail_escaped_validation(validation_id, exc, session_factory=tasks.SessionLocal)
