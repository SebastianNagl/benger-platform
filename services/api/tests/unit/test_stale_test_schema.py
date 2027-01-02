"""The test database is recreated when it lacks a column a model declares.

The per-worker test databases outlive a run, and ``create_all`` never adds a
column to a table that exists. ``_create_tables`` recreates the database when
``_missing_columns`` finds such a gap; these tests pin what it reports, and
that ``_recreate_database`` only ever drops a test database.
"""

from unittest.mock import MagicMock, patch

import pytest
from database import Base
from sqlalchemy import Column, Integer, MetaData, String, Table, create_engine
from tests.fixtures.database import _missing_columns, _recreate_database


def test_a_current_schema_misses_no_column(test_db):
    assert _missing_columns(test_db.connection(), Base.metadata) == []


def test_a_column_the_table_lacks_is_reported(test_db):
    metadata = MetaData()
    Table(
        "users",
        metadata,
        Column("id", String, primary_key=True),
        Column("column_added_after_the_database_was_built", Integer),
    )
    assert _missing_columns(test_db.connection(), metadata) == [
        "users.column_added_after_the_database_was_built"
    ]


def test_a_table_the_database_lacks_is_left_to_create_all(test_db):
    metadata = MetaData()
    Table(
        "table_added_after_the_database_was_built",
        metadata,
        Column("id", Integer, primary_key=True),
    )
    assert _missing_columns(test_db.connection(), metadata) == []


def _admin_connection():
    """A stand-in for the admin connection ``_recreate_database`` opens on
    the ``postgres`` database, recording the statements it runs."""
    conn = MagicMock()
    cursor = conn.cursor.return_value.__enter__.return_value
    return conn, cursor


def test_a_stale_test_database_is_dropped_and_created_again(test_db):
    quoting = test_db.connection().connection.dbapi_connection
    engine = create_engine("postgresql://u:p@db.invalid:5432/test_benger_gw3")
    conn, cursor = _admin_connection()
    with patch("psycopg2.connect", return_value=conn) as connect:
        _recreate_database(engine, ["users.new_column"])

    assert connect.call_args.kwargs["dbname"] == "postgres"
    statements = [call.args[0].as_string(quoting) for call in cursor.execute.call_args_list]
    assert statements == [
        'DROP DATABASE IF EXISTS "test_benger_gw3" WITH (FORCE)',
        'CREATE DATABASE "test_benger_gw3"',
    ]


def test_a_database_not_named_test_is_never_dropped():
    """A bare ``pytest`` in the dev API container points DATABASE_URL at the
    dev database ``benger``. A model column its migration has not added yet
    must end the session with that column, not drop the developer's data."""
    engine = create_engine("postgresql://u:p@db.invalid:5432/benger")
    with patch("psycopg2.connect") as connect:
        with pytest.raises(pytest.exit.Exception) as exc:
            _recreate_database(engine, ["users.new_column"])

    connect.assert_not_called()
    assert "'benger'" in str(exc.value)
    assert "users.new_column" in str(exc.value)
