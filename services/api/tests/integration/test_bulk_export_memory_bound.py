"""Memory bound of POST /api/projects/{id}/tasks/bulk-export.

The export streams one task batch at a time. A batch used to be capped only by
task count (BATCH_SIZE = 50) and evaluation count, so a project with many long
generations per task pulled hundreds of MB into one batch, and the bulk export
of such a project OOMKilled both 3Gi API pods on 2026-12-13.
``iter_bounded_batches`` now caps a batch by its payload bytes as well.

Measured like test_import_memory_bound.py, with ``tracemalloc`` on a small
project and on one 8x bigger. Both stay under BATCH_SIZE tasks, so a batcher
that counts only tasks loads each project as one batch and its peak follows
the project's size; the payload budget is shrunk to fit test-sized data so the
bounded batcher splits both projects into the same small batches.
"""

import asyncio
import hashlib
import re
import tracemalloc
import uuid

import pytest

import export_stream
from models import Generation, ResponseGeneration
from project_models import Project, ProjectOrganization, Task
from routers.projects.tasks import bulk_export_tasks

_REASONING = "x" * 64_000
_ANSWER = "y" * 16_000
_GENS_PER_TASK = 4
# Each task carries ~320 KB of generation payload; two tasks fit the budget.
_TEST_BUDGET = 700_000

_SMALL_TASKS = 4
_LARGE_TASKS = 32  # 8x the small project, still under BATCH_SIZE
assert _LARGE_TASKS < export_stream.BATCH_SIZE


def _uid() -> str:
    return str(uuid.uuid4())


def _make_project(db, admin, org, title, n_tasks) -> str:
    project = Project(
        id=_uid(),
        title=title,
        created_by=admin.id,
        label_config='<View><Text name="text" value="$text"/></View>',
    )
    db.add(project)
    db.flush()
    db.add(ProjectOrganization(
        id=_uid(), project_id=project.id,
        organization_id=org.id, assigned_by=admin.id,
    ))
    db.flush()
    for i in range(n_tasks):
        task = Task(
            id=_uid(), project_id=project.id, inner_id=i + 1,
            data={"text": f"case {i}"}, created_by=admin.id,
        )
        db.add(task)
        db.flush()
        parent = ResponseGeneration(
            id=_uid(), task_id=task.id, project_id=project.id, model_id="m",
            status="completed", created_by=admin.id,
        )
        db.add(parent)
        db.flush()
        for run in range(_GENS_PER_TASK):
            db.add(Generation(
                id=_uid(), generation_id=parent.id, task_id=task.id,
                model_id="m", case_data=f"case {i}", response_content=_ANSWER,
                reasoning=_REASONING, status="completed", run_index=run,
            ))
        db.flush()
    project_id = project.id
    db.commit()
    return project_id


def _export(db, admin, project_id, fmt):
    """Run the endpoint and drain its stream into a hash (keeping the body
    would put the whole export on the heap being measured). Returns
    (sha256 of the body with the per-run timestamp blanked, body size)."""
    task_ids = [
        tid for (tid,) in db.query(Task.id).filter(Task.project_id == project_id)
    ]
    response = bulk_export_tasks(
        project_id, {"task_ids": task_ids, "format": fmt},
        current_user=admin, db=db,
    )

    async def _drain():
        digest, size = hashlib.sha256(), 0
        async for chunk in response.body_iterator:
            if isinstance(chunk, str):
                chunk = chunk.encode("utf-8")
            chunk = re.sub(rb'"exported_at": "[^"]*"', b'"exported_at": ""', chunk)
            digest.update(chunk)
            size += len(chunk)
        return digest.hexdigest(), size

    return asyncio.run(_drain())


def _traced_peak(fn):
    tracemalloc.start()
    try:
        result = fn()
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    return result, peak


@pytest.mark.integration
class TestBulkExportMemoryBound:
    @pytest.fixture
    def projects(self, test_db, test_users, test_org):
        admin = test_users[0]
        return {
            "warm": _make_project(test_db, admin, test_org, "Warm-up", 1),
            "small": _make_project(test_db, admin, test_org, "Small", _SMALL_TASKS),
            "large": _make_project(test_db, admin, test_org, "Large", _LARGE_TASKS),
        }

    @pytest.mark.parametrize("fmt", ["json", "csv"])
    def test_peak_heap_does_not_scale_with_generation_volume(
        self, test_db, test_users, projects, monkeypatch, fmt
    ):
        admin = test_users[0]
        monkeypatch.setattr(export_stream, "MAX_BATCH_PAYLOAD_BYTES", _TEST_BUDGET)
        # The first export pays one-time costs (imports, statement compilation).
        _export(test_db, admin, projects["warm"], fmt)

        (_, small_size), small_peak = _traced_peak(
            lambda: _export(test_db, admin, projects["small"], fmt)
        )
        (_, large_size), large_peak = _traced_peak(
            lambda: _export(test_db, admin, projects["large"], fmt)
        )
        payload = _LARGE_TASKS * _GENS_PER_TASK * (len(_REASONING) + len(_ANSWER))

        assert large_size > small_size
        assert large_peak < 2 * small_peak, (
            f"bulk-export ({fmt}) peak heap scales with the project: "
            f"{small_peak / 1e6:.1f} MB for {_SMALL_TASKS} tasks but "
            f"{large_peak / 1e6:.1f} MB for {_LARGE_TASKS} - a batch is no "
            "longer bounded by its payload"
        )
        assert large_peak < payload / 3, (
            f"bulk-export ({fmt}) peak heap {large_peak / 1e6:.1f} MB is not "
            f"small against the {payload / 1e6:.1f} MB of generation payload"
        )

    @pytest.mark.parametrize("fmt", ["json", "csv", "tsv"])
    def test_output_is_identical_whatever_the_batching(
        self, test_db, test_users, projects, monkeypatch, fmt
    ):
        admin = test_users[0]
        one_batch = _export(test_db, admin, projects["large"], fmt)
        # A budget below one task's payload puts every task in its own batch.
        monkeypatch.setattr(export_stream, "MAX_BATCH_PAYLOAD_BYTES", 1)
        per_task = _export(test_db, admin, projects["large"], fmt)
        assert per_task == one_batch

    def test_batches_respect_the_payload_budget(
        self, test_db, projects, monkeypatch
    ):
        monkeypatch.setattr(export_stream, "MAX_BATCH_PAYLOAD_BYTES", _TEST_BUDGET)
        task_q = export_stream._tasks_in_order(test_db, projects["large"])
        batches = [
            [t.inner_id for t in batch]
            for batch in export_stream.iter_bounded_batches(test_db, task_q, [])
        ]
        # ~320 KB per task: two tasks per batch, every task once, in order.
        assert [len(b) for b in batches] == [2] * (_LARGE_TASKS // 2)
        assert [i for b in batches for i in b] == list(range(1, _LARGE_TASKS + 1))

        # A task bigger than the whole budget still goes out, alone.
        monkeypatch.setattr(export_stream, "MAX_BATCH_PAYLOAD_BYTES", 1)
        task_q = export_stream._tasks_in_order(test_db, projects["small"])
        assert [
            len(batch)
            for batch in export_stream.iter_bounded_batches(test_db, task_q, [])
        ] == [1] * _SMALL_TASKS
