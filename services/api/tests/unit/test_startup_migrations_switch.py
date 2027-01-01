"""RUN_STARTUP_MIGRATIONS decides whether the API lifespan migrates and checks.

Under Docker Compose every API process runs ``alembic upgrade head`` (one at a
time, under an advisory lock) and the schema check in its lifespan. The Helm
chart's migration Job does both once per deploy before the new pods start,
and the chart sets ``RUN_STARTUP_MIGRATIONS=false`` on the API pods, which
then skip both instead of repeating them in every uvicorn worker of every
replica (infra/helm/benger/test_helm_migrations.sh checks the chart side).

The real lifespan runs here with its database work replaced by recorders.
The seeds after the schema step (demo users, task and evaluation types, the
LLM catalog, the notification enum check) run in both modes.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

import main
from app.core import schema_check, startup_migrations
from app.core.config import Settings


@pytest.fixture
def calls(monkeypatch, tmp_path):
    """Records the lifespan's database steps instead of running them."""
    record: list[str] = []

    import auth_module
    import database
    from services import api_usage_writer
    from services.email import notification_service

    monkeypatch.setattr(main, "_STARTUP_INIT_FLAG", str(tmp_path / "startup-init"))
    monkeypatch.setattr(
        startup_migrations,
        "run_startup_migrations",
        lambda url, cfg: record.append("migrate"),
    )
    monkeypatch.setattr(
        schema_check, "check_schema", lambda: record.append("check_schema")
    )
    monkeypatch.setattr(database, "SessionLocal", MagicMock())
    monkeypatch.setattr(
        auth_module, "initialize_database", lambda db: record.append("demo_users")
    )
    monkeypatch.setattr(
        database,
        "initialize_task_types_and_evaluation_types",
        lambda db: record.append("evaluation_types"),
    )
    monkeypatch.setattr(
        main, "_seed_llm_models_if_changed", lambda db: record.append("llm_seed")
    )
    monkeypatch.setattr(
        notification_service,
        "check_notification_type_enum_drift",
        lambda db: record.append("enum_drift"),
    )
    monkeypatch.setattr(api_usage_writer, "start", AsyncMock())
    monkeypatch.setattr(api_usage_writer, "stop", AsyncMock())
    return record


def _settings(monkeypatch, **update) -> None:
    # Settings is pydantic's v1 BaseSettings when pydantic_settings is absent,
    # which names the method copy() instead of model_copy().
    copy = getattr(main.settings, "model_copy", None) or main.settings.copy
    patched = copy(update={"testing": False, "environment": "development", **update})
    monkeypatch.setattr(main, "settings", patched)


async def _run_lifespan() -> None:
    async with main.lifespan(main.app):
        pass


def test_startup_migrations_default_on(monkeypatch):
    monkeypatch.delenv("RUN_STARTUP_MIGRATIONS", raising=False)
    assert Settings().run_startup_migrations is True
    monkeypatch.setenv("RUN_STARTUP_MIGRATIONS", "false")
    assert Settings().run_startup_migrations is False


async def test_lifespan_migrates_and_checks_by_default(monkeypatch, calls):
    _settings(monkeypatch, run_startup_migrations=True)

    await _run_lifespan()

    assert calls[:2] == ["migrate", "check_schema"]
    assert {"demo_users", "evaluation_types", "llm_seed", "enum_drift"} <= set(calls)


async def test_lifespan_skips_migrations_and_check_when_the_job_ran_them(
    monkeypatch, calls
):
    _settings(monkeypatch, run_startup_migrations=False)

    await _run_lifespan()

    assert "migrate" not in calls
    assert "check_schema" not in calls
    # The database counts as available: the seeds still run.
    assert {"demo_users", "evaluation_types", "llm_seed", "enum_drift"} <= set(calls)


async def test_strict_schema_failure_still_stops_startup(monkeypatch, calls):
    _settings(monkeypatch, run_startup_migrations=True)

    def failing_check():
        raise schema_check.SchemaCheckFailed("Schema validation failed with 1 errors.")

    monkeypatch.setattr(schema_check, "check_schema", failing_check)

    with pytest.raises(RuntimeError, match="Schema validation failed"):
        await _run_lifespan()
