"""The test database is recreated when it lacks a column a model declares.

The per-worker test databases outlive a run, and ``create_all`` never adds a
column to a table that exists. ``_create_tables`` recreates the database when
``_missing_columns`` finds such a gap; these tests pin what it reports.
"""

from database import Base
from sqlalchemy import Column, Integer, MetaData, String, Table
from tests.fixtures.database import _missing_columns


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
