"""Check the database schema against the models, once.

Two callers run it right after ``alembic upgrade head``:

- the API lifespan, when the API migrates on startup itself (Docker Compose,
  a container started without the Helm chart), and
- the Helm chart's migration Job (``python -m app.core.schema_check`` after
  ``alembic upgrade head``), which runs once per deploy before the new API
  pods start. Those pods then skip both steps (``RUN_STARTUP_MIGRATIONS=false``),
  so a rollout no longer reflects every table, column, foreign key and index
  once per uvicorn worker.

The check logs every finding. In ``SCHEMA_VALIDATION_MODE=strict`` (the
default) a schema error raises :class:`SchemaCheckFailed`: the API refuses to
start, and the Job fails, which stops the Helm upgrade before any pod of the
new release starts.
"""

from __future__ import annotations

import logging
import os
import sys

logger = logging.getLogger(__name__)


class SchemaCheckFailed(RuntimeError):
    """Strict mode found schema errors."""


def check_schema(mode: str | None = None) -> None:
    """Validate the schema, its column types and the migration history."""
    from app.core.schema_validator import ValidationMode, create_validator_from_env

    logger.info("Validating database schema...")
    validator = create_validator_from_env(mode)
    try:
        result = validator.validate()
        logger.info(result.get_summary())
        if not result.is_valid:
            for error in result.errors:
                logger.error(f"  {error}")
            for warning in result.warnings:
                logger.warning(f"  {warning}")
            if validator.mode == ValidationMode.STRICT:
                raise SchemaCheckFailed(
                    f"Schema validation failed with {len(result.errors)} errors. "
                    "Set SCHEMA_VALIDATION_MODE=lenient to start anyway."
                )

        type_result = validator.check_type_consistency()
        if not type_result.is_valid:
            logger.warning("Type consistency issues detected:")
            for error in type_result.errors:
                logger.error(f"  {error}")

        migration_result = validator.check_migration_history()
        if not migration_result.is_valid:
            logger.warning("Migration history issues detected:")
            for error in migration_result.errors:
                logger.error(f"  {error}")
    finally:
        # The validator's engine is only needed for this check; close its
        # pooled connection instead of keeping it for the process life.
        engine = getattr(validator, "engine", None)
        if engine is not None:
            engine.dispose()


def _put_shared_on_path() -> None:
    """The models live in /shared (services/shared in a checkout), which the
    API's main.py and alembic/env.py also put first on sys.path."""
    shared = "/shared"
    if not os.path.isdir(shared):
        shared = os.path.normpath(
            os.path.join(os.path.dirname(__file__), "..", "..", "..", "shared")
        )
    if shared not in sys.path:
        sys.path.insert(0, shared)


def main() -> int:
    logging.basicConfig(
        level=logging.INFO, format="%(levelname)s %(name)s: %(message)s"
    )
    _put_shared_on_path()
    try:
        check_schema()
    except SchemaCheckFailed as exc:
        logger.error(str(exc))
        return 1
    logger.info("Schema check finished")
    return 0


if __name__ == "__main__":
    sys.exit(main())
