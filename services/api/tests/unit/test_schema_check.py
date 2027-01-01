"""app/core/schema_check.py: the schema check after ``alembic upgrade head``.

The API lifespan (Docker Compose) and the Helm migration Job
(``python -m app.core.schema_check``) both run it. Strict mode stops on
schema errors (the API refuses to start, the Job exits non-zero and fails
the Helm upgrade); lenient mode logs them and goes on; the validator's engine
is disposed either way.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from app.core import schema_check
from app.core import schema_validator as sv


def _result(valid: bool) -> sv.ValidationResult:
    result = sv.ValidationResult(is_valid=True)
    if not valid:
        result.add_error(
            "projects", "missing_column", "Column 'icon' is missing from database"
        )
    return result


@pytest.fixture
def validator(monkeypatch):
    fake = MagicMock()
    fake.engine = MagicMock()
    fake.mode = sv.ValidationMode.STRICT
    fake.validate.return_value = _result(True)
    fake.check_type_consistency.return_value = _result(True)
    fake.check_migration_history.return_value = _result(True)
    modes = []

    def create(mode=None):
        modes.append(mode)
        return fake

    monkeypatch.setattr(sv, "create_validator_from_env", create)
    fake.modes = modes
    return fake


def test_valid_schema_runs_every_check_and_disposes(validator):
    schema_check.check_schema()

    validator.validate.assert_called_once()
    validator.check_type_consistency.assert_called_once()
    validator.check_migration_history.assert_called_once()
    validator.engine.dispose.assert_called_once()


def test_strict_mode_raises_on_schema_errors(validator):
    validator.validate.return_value = _result(False)

    with pytest.raises(schema_check.SchemaCheckFailed, match="1 errors"):
        schema_check.check_schema()

    assert isinstance(schema_check.SchemaCheckFailed("x"), RuntimeError)
    validator.check_type_consistency.assert_not_called()
    validator.engine.dispose.assert_called_once()


def test_lenient_mode_logs_and_goes_on(validator, caplog):
    validator.mode = sv.ValidationMode.LENIENT
    validator.validate.return_value = _result(False)

    schema_check.check_schema()

    assert "Column 'icon' is missing" in caplog.text
    validator.check_type_consistency.assert_called_once()
    validator.check_migration_history.assert_called_once()
    validator.engine.dispose.assert_called_once()


def test_mode_is_passed_through(validator):
    schema_check.check_schema("lenient")

    assert validator.modes == ["lenient"]


def test_cli_exit_code_follows_the_check(validator):
    assert schema_check.main() == 0

    validator.validate.return_value = _result(False)
    assert schema_check.main() == 1
