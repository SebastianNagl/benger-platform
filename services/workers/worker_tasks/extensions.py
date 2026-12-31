"""Registration of the extension packages' Celery tasks onto the app, with the routing check.

Split out of ``services/workers/tasks.py``; behaviour unchanged. The task names, queues
and decorator arguments are the original ones. Names that live in ``tasks`` (the database
session, the logger, helpers other modules also call) are read through the ``tasks`` module
at call time, so patching ``tasks.<name>`` keeps working.
"""

import celery_queues as _celery_queues
import extension_registry as _extension_registry
import tasks


def _app_task_names(celery_app) -> set:
    """Names of the tasks on ``celery_app``, bound or still pending.

    Before the app is finalized ``@app.task`` leaves a proxy in
    ``app._pending`` instead of a task in ``app._tasks``; its name is read
    from the decorator's arguments so the app is not finalized early.
    """
    names = set(celery_app._tasks)
    for proxy in list(celery_app._pending):
        if proxy.__evaluated__():
            continue
        fun = object.__getattribute__(proxy, "_Proxy__args")[0]
        kwargs = object.__getattribute__(proxy, "_Proxy__kwargs")
        names.add(kwargs.get("name") or celery_app.gen_task_name(fun.__name__, fun.__module__))
    return names


def _finalize_time_task_names() -> set:
    """Names any app gains when it is finalized: Celery's built-in tasks and
    every shared task connected so far, read from a throwaway app."""
    from celery import Celery

    probe = Celery("extension-task-probe", set_as_current=False)
    probe.finalize()
    return set(probe._tasks)


def _check_extension_tasks_routed(package: str, task_names) -> None:
    """Every task ``package`` registers must be routed by its get_task_queues().

    An unrouted task would fall back to the default queue with that queue's
    time limits. A required package refuses to start; an optional one logs.
    """
    unrouted = sorted(
        name for name in task_names if _celery_queues.task_owner(name) != package
    )
    if not unrouted:
        return
    _celery_queues.note_unrouted_extension_tasks(package, unrouted)
    message = (
        f"Extension package {package} registers Celery tasks its get_task_queues() "
        f"does not route: {unrouted}"
    )
    if _extension_registry.is_required(package):
        raise RuntimeError(
            f"{message}. {_extension_registry.requirement_source(package)} is set: "
            "refusing to start."
        )
    tasks.logger.error("%s; they fall back to %r.", message, _celery_queues.DEFAULT_QUEUE)


def _register_extension_tasks() -> None:
    """Load the extension packages and register their tasks onto ``app``."""
    for ext in _extension_registry.load_all():
        ext_workers = _extension_registry.worker_module(ext.name, strict=True)
        register_tasks = getattr(ext_workers, "register_tasks", None)
        if register_tasks is None:
            continue
        before = _app_task_names(tasks.app) | _finalize_time_task_names()
        with _extension_registry.owner(ext.name):
            register_tasks(tasks.app)
        _check_extension_tasks_routed(ext.name, _app_task_names(tasks.app) - before)
        tasks.logger.info("Worker: %s Celery tasks registered", ext.name)
        # NOTE: register_metric_handlers is wired through
        # ml_evaluation/__init__.py at module-import time (Phase 1) so
        # the registry is already populated by the time the worker
        # starts dispatching. We do NOT re-register here; that would
        # replace the handler with itself and emit a noisy warning.
    # The packages' get_task_queues() names joined the routing table during
    # load_all(); rebuild the annotations so a package task that sets no time
    # limit of its own gets its queue's limits (its own limits always win).
    tasks.apply_task_annotations()
