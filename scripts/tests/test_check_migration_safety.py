"""Tests for scripts/check_migration_safety.py, the expand/contract guard."""

from __future__ import annotations

import importlib.util
import sys
import textwrap
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "check_migration_safety.py"
_spec = importlib.util.spec_from_file_location("check_migration_safety", SCRIPT)
safety = importlib.util.module_from_spec(_spec)
# dataclasses resolve their module through sys.modules.
sys.modules["check_migration_safety"] = safety
_spec.loader.exec_module(safety)

FIRST = safety.FIRST_CHECKED_REVISION


def _revision(tmp_path: Path, body: str, number: int = FIRST, name: str = "change") -> Path:
    path = tmp_path / f"{number}_{name}.py"
    header = '"""A revision."""\n\nimport sqlalchemy as sa\nfrom alembic import op\n\n'
    path.write_text(header + textwrap.dedent(body))
    return path


def _rules(tmp_path: Path) -> list[str]:
    findings, _accepted = safety.check(tmp_path)
    return sorted(f.rule for f in findings)


@pytest.mark.parametrize(
    "body, rule",
    [
        ('def upgrade():\n    op.drop_column("tasks", "legacy")\n', "drop_column"),
        (
            'def upgrade():\n    with op.batch_alter_table("tasks") as b:\n        b.drop_column("legacy")\n',
            "drop_column",
        ),
        ('def upgrade():\n    op.execute("ALTER TABLE tasks DROP COLUMN legacy")\n', "drop_column"),
        ('def upgrade():\n    op.drop_table("old_reports")\n', "drop_table"),
        ('def upgrade():\n    op.execute("DROP TABLE IF EXISTS old_reports")\n', "drop_table"),
        (
            'def upgrade():\n    op.alter_column("tasks", "title", nullable=False)\n',
            "not_null",
        ),
        (
            'def upgrade():\n    op.execute("ALTER TABLE tasks ALTER COLUMN title SET NOT NULL")\n',
            "not_null",
        ),
        ('def upgrade():\n    op.rename_table("tasks", "items")\n', "rename"),
        (
            'def upgrade():\n    op.alter_column("tasks", "title", new_column_name="name")\n',
            "rename",
        ),
        ('def upgrade():\n    op.execute("ALTER TABLE tasks RENAME COLUMN title TO name")\n', "rename"),
        ('def upgrade():\n    op.execute("ALTER TABLE tasks RENAME TO items")\n', "rename"),
        ('def upgrade():\n    op.create_index("ix_tasks_title", "tasks", ["title"])\n', "index"),
        (
            'def upgrade():\n    op.execute("CREATE INDEX IF NOT EXISTS ix_t ON tasks (title)")\n',
            "index",
        ),
        (
            'def upgrade():\n    op.execute("CREATE UNIQUE INDEX ix_t ON public.tasks (title)")\n',
            "index",
        ),
        # Table and SQL behind module constants and helper functions.
        (
            (
                'TABLE = "tasks"\n\ndef _add():\n    op.create_index("ix", TABLE, ["title"])\n\n'
                "def upgrade():\n    _add()\n"
            ),
            "index",
        ),
        (
            '_SQL = "ALTER TABLE tasks DROP COLUMN legacy"\n\ndef upgrade():\n    op.execute(_SQL)\n',
            "drop_column",
        ),
        (
            'def upgrade():\n    name = "tasks"\n    op.execute(f"ALTER TABLE {name} DROP COLUMN legacy")\n',
            "drop_column",
        ),
    ],
)
def test_flags_steps_the_running_release_cannot_survive(tmp_path, body, rule):
    _revision(tmp_path, body)
    assert _rules(tmp_path) == [rule]


@pytest.mark.parametrize(
    "body",
    [
        # Expand steps.
        'def upgrade():\n    op.add_column("tasks", sa.Column("note", sa.Text(), nullable=True))\n',
        'def upgrade():\n    op.alter_column("tasks", "title", nullable=True)\n',
        # Concurrent index builds.
        (
            "concurrently = True\n\ndef upgrade():\n    with op.get_context().autocommit_block():\n"
            '        op.create_index("ix", "tasks", ["title"], postgresql_concurrently=True)\n'
        ),
        (
            "concurrently = True\n\ndef upgrade():\n    with op.get_context().autocommit_block():\n"
            '        op.execute("CREATE INDEX CONCURRENTLY IF NOT EXISTS ix ON tasks (title)")\n'
        ),
        # A table this revision creates: its indexes and a drop of it are fine.
        (
            'def upgrade():\n    op.create_table("reports", sa.Column("id", sa.Integer()))\n'
            '    op.create_index("ix_reports_id", "reports", ["id"])\n'
        ),
        (
            'TABLE = "reports"\n\ndef upgrade():\n    op.create_table(TABLE, sa.Column("id", sa.Integer()))\n'
            '    op.create_index("ix", TABLE, ["id"])\n'
        ),
        (
            'def upgrade():\n    op.execute("CREATE TABLE IF NOT EXISTS tmp_ids (id int)")\n'
            '    op.execute("CREATE INDEX ix_tmp ON tmp_ids (id)")\n'
            '    op.execute("DROP TABLE tmp_ids")\n'
        ),
        # downgrade() undoes the expand step; it is never run by a deploy.
        (
            'def upgrade():\n    op.add_column("tasks", sa.Column("note", sa.Text()))\n\n'
            'def downgrade():\n    op.drop_column("tasks", "note")\n'
        ),
        (
            '_DROP = "ALTER TABLE tasks DROP COLUMN note"\n\n'
            "def upgrade():\n    pass\n\ndef downgrade():\n    op.execute(_DROP)\n"
        ),
        # Prose in docstrings is not SQL.
        'def upgrade():\n    """Next release can DROP COLUMN legacy and SET NOT NULL."""\n',
    ],
)
def test_leaves_safe_revisions_alone(tmp_path, body):
    _revision(tmp_path, body)
    assert _rules(tmp_path) == []


def test_contract_phase_marker_accepts_the_revision(tmp_path):
    _revision(
        tmp_path,
        'contract_phase = "release 2026-12-20 stopped reading tasks.legacy"\n\n'
        'def upgrade():\n    op.drop_column("tasks", "legacy")\n',
    )
    findings, accepted = safety.check(tmp_path)
    assert findings == []
    assert [(p.name, marker) for p, marker, _ in accepted] == [
        (f"{FIRST}_change.py", "release 2026-12-20 stopped reading tasks.legacy")
    ]


@pytest.mark.parametrize("marker", ['""', '"   "', "True", "None"])
def test_marker_must_name_a_reason(tmp_path, marker):
    _revision(
        tmp_path,
        f'contract_phase = {marker}\n\ndef upgrade():\n    op.drop_column("tasks", "legacy")\n',
    )
    assert _rules(tmp_path) == ["drop_column"]


def test_revisions_before_the_first_checked_number_are_history(tmp_path):
    _revision(tmp_path, 'def upgrade():\n    op.drop_column("tasks", "legacy")\n', number=FIRST - 1)
    assert _rules(tmp_path) == []


def test_main_exits_1_and_names_file_line_and_rule(tmp_path, capsys):
    _revision(tmp_path, 'def upgrade():\n    op.drop_table("old_reports")\n')
    assert safety.main(["check", str(tmp_path)]) == 1
    out = capsys.readouterr().out
    assert f"{FIRST}_change.py:7: drop_table" in out
    assert "contract_phase" in out


_AUTOCOMMIT = 'def upgrade():\n    with op.get_context().autocommit_block():\n        op.execute("UPDATE tasks SET n = 0")\n'


@pytest.mark.parametrize(
    "body",
    [
        _AUTOCOMMIT,
        (
            'def upgrade():\n    op.create_index("ix", "tasks", ["title"], postgresql_concurrently=True)\n'
        ),
        'def upgrade():\n    op.execute("CREATE INDEX CONCURRENTLY ix ON tasks (title)")\n',
        # SQL behind a module constant and a helper function.
        (
            '_SQL = "DROP INDEX CONCURRENTLY IF EXISTS ix"\n\n'
            "def _drop(bind):\n    bind.execute(_SQL)\n\n"
            "def upgrade():\n    _drop(op.get_bind())\n"
        ),
        # A false or truthy non-True flag is no flag (utils/migration_timeouts.py).
        "concurrently = False\n\n" + _AUTOCOMMIT,
        'concurrently = "yes"\n\n' + _AUTOCOMMIT,
    ],
)
def test_autocommit_work_needs_the_concurrently_flag(tmp_path, body):
    _revision(tmp_path, body)
    assert "concurrently_flag" in _rules(tmp_path)


@pytest.mark.parametrize(
    "body",
    [
        "concurrently = True\n\n" + _AUTOCOMMIT,
        'concurrently = True\n\ndef upgrade():\n    op.execute("CREATE INDEX CONCURRENTLY ix ON tasks (title)")\n',
        # Prose and comments are not autocommit work.
        'def upgrade():\n    """Later: CREATE INDEX CONCURRENTLY in an autocommit_block."""\n',
        "# autocommit_block() and CONCURRENTLY come later.\ndef upgrade():\n    pass\n",
        # downgrade() is not run by a deploy.
        (
            "def upgrade():\n    pass\n\n"
            'def downgrade():\n    op.execute("DROP INDEX CONCURRENTLY ix")\n'
        ),
    ],
)
def test_flagged_or_transactional_revisions_pass_the_flag_rule(tmp_path, body):
    _revision(tmp_path, body)
    assert "concurrently_flag" not in _rules(tmp_path)


def test_the_flag_rule_covers_history_and_ignores_the_contract_marker(tmp_path):
    _revision(tmp_path, _AUTOCOMMIT, number=FIRST - 100, name="old")
    _revision(tmp_path, 'contract_phase = "release 2026-12-20 is done"\n\n' + _AUTOCOMMIT)
    findings, _accepted = safety.check(tmp_path)
    assert sorted((f.path.name, f.rule, f.line) for f in findings) == [
        (f"{FIRST - 100}_old.py", "concurrently_flag", 7),
        (f"{FIRST}_change.py", "concurrently_flag", 9),
    ]


def test_the_repository_revisions_pass(capsys):
    assert safety.main(["check"]) == 0
