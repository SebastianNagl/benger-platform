"""Generation Celery tasks: synthetic data, LLM responses and the per-cell generation response.

Split out of ``services/workers/tasks.py``; behaviour unchanged. The task names, queues
and decorator arguments are the original ones. Names that live in ``tasks`` (the database
session, the logger, helpers other modules also call) are read through the ``tasks`` module
at call time, so patching ``tasks.<name>`` keeps working.
"""

from typing import Any, Dict, List

import tasks
from worker_celery import app


@app.task(name="tasks.generate_synthetic_data")
def generate_synthetic_data(task_id: str, num_samples: int = 10) -> Dict[str, Any]:
    """Generate synthetic data for a task."""
    try:
        # This would normally use a real LLM to generate data
        synthetic_data = []

        for i in range(num_samples):
            synthetic_data.append(
                {
                    "text": f"Generated legal text sample {i + 1} for task {task_id}",
                    "label": "contract" if i % 2 == 0 else "agreement",
                }
            )

        tasks.logger.info(f"Generated {num_samples} synthetic samples for task {task_id}")
        return {
            "status": "success",
            "task_id": task_id,
            "generated_count": num_samples,
            "data": synthetic_data,
        }

    except Exception as e:
        tasks.logger.error(f"Error generating synthetic data: {str(e)}")
        return {"status": "error", "task_id": task_id, "message": str(e)}


# Evaluation processing happens via run_evaluation().


# Additional functions for performance tests
def generate_classification_samples(num_samples: int = 100) -> List[Dict[str, Any]]:
    """Generate classification samples for performance testing."""
    import random

    samples = []
    categories = ["contract", "agreement", "legal_opinion", "judgment", "statute"]

    for i in range(num_samples):
        samples.append(
            {
                "id": i,
                "text": f"Legal document sample {i + 1} with some complex legal language and terminology.",
                "category": random.choice(categories),
                "confidence": random.uniform(0.6, 0.95),
            }
        )

    return samples


@app.task(name="tasks.generate_llm_responses")
def generate_llm_responses(
    generation_id: str,
    config_data: dict,
    model_id: str,
    user_id: str,
    structure_key: str = None,
    organization_id: str = None,
    run_index: int = 0,
) -> Dict[str, Any]:
    return tasks.generate_llm_responses_impl(
        generation_id,
        config_data,
        model_id,
        user_id,
        structure_key,
        organization_id,
        run_index,
    )


# Label Studio tasks removed - using native annotation system

# NOTE: Label Studio sync function removed - using native annotation system


# Acks late and requeues on worker loss, like the evaluation cells: a pod
# OOM-killed or evicted mid-call would otherwise drop the trial silently and
# leave its ResponseGeneration `running` forever. Redelivery is safe because
# generate_response_impl skips a generation that is already completed,
# stopped, cancelled or paused. The `generation` queue's hard time limit
# (2100s, shared/celery_queues.py) stays well below the Redis broker
# visibility_timeout (7200s, worker_celery.py), so a slow but healthy call is
# never redelivered while it is still running.
#
# A trial for a custom (BYOM) model first takes one of the model's request
# slots (generation/endpoint_slots.py, llm_models.max_concurrent_requests).
# With all taken it goes back to the queue for a few seconds rather than
# sending its request into the provider's queue, where the wait would count
# toward this task's time limit. The retry keeps the task id, so stop and
# supersede still revoke it, and does not count against any retry budget.
@app.task(
    name="tasks.generate_response",
    bind=True,
    max_retries=None,
    acks_late=True,
    reject_on_worker_lost=True,
)
def generate_response(
    self,
    generation_id: str,
    project_id: str,
    task_id: str,
    model_id: str,
    structure_key: str = None,
    force_rerun: bool = False,
    organization_id: str = None,
    run_index: int = 0,
    execution_mode: str = "realtime",
) -> Dict[str, Any]:
    """One trial of a generation job. ``execution_mode`` ``batch``: its
    OpenAI and Anthropic calls go through the providers' Batch APIs
    (``provider_batches``); the trial ends at the first call that waits for
    its batch job and the sweep sends it again once that call has
    answered."""
    import celery_queues
    import provider_batches
    from generation import endpoint_slots

    try:
        slot = endpoint_slots.acquire_for_job(
            model_id,
            self.request.id,
            redis_client_factory=tasks._get_progress_redis,
            session_factory=tasks.SessionLocal,
            # Outlives the hard limit, so a killed job's slot frees by expiry.
            lease_seconds=celery_queues.time_limits_for("tasks.generate_response")[1] + 60,
        )
    except endpoint_slots.EndpointBusy as busy:
        tasks.logger.debug(f"⏳ {busy}")
        raise self.retry(countdown=busy.retry_in)
    def _generate():
        return tasks.generate_response_impl(
            generation_id,
            project_id,
            task_id,
            model_id,
            structure_key,
            force_rerun,
            organization_id,
            run_index,
        )

    try:
        if not provider_batches.is_batch_mode(execution_mode):
            return _generate()
        redispatch = {
            "task": "tasks.generate_response",
            "args": [
                generation_id, project_id, task_id, model_id, structure_key,
                force_rerun, organization_id, run_index,
            ],
            "kwargs": {"execution_mode": execution_mode},
        }
        try:
            with provider_batches.batch_scope(
                "generation", generation_id, f"trial:{run_index}", redispatch
            ):
                return _generate()
        except provider_batches.BatchPending:
            return {
                "status": "batch_pending",
                "generation_id": generation_id,
                "model_id": model_id,
                "run_index": run_index,
            }
    finally:
        if slot is not None:
            slot.release()
