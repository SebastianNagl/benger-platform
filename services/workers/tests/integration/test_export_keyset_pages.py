"""The export reads each section in keyset pages (``iter_query_pages``).

Oracle: the same query run unpaged in one statement by PostgreSQL. Paging
must give exactly its rows in exactly its order, ties and NULLs included,
while no statement returns more than one page of rows (so the reader never
holds a whole section's keys or rows at once). A wrong implementation this
rejects: one that selects every key up front, or one that reorders tied or
NULL rows at a page boundary.
"""
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import event

from stream_io.batch_utils import iter_query_pages


def _uid():
    return str(uuid.uuid4())


@pytest.fixture()
def tasks_with_ties_and_nulls(db_conn, make_project):
    from project_models import Task

    project = make_project(title=f"Keyset {_uid()[:8]}")
    same_time = datetime(2026, 1, 1, tzinfo=timezone.utc)
    rows = []
    # inner_id 1..4 repeated, some with one shared created_at, and a nullable
    # column that is NULL on every third task.
    for n in range(23):
        rows.append(Task(
            id=_uid(),
            project_id=project.id,
            data={"n": n},
            inner_id=n % 4,
            created_at=same_time if n % 2 else same_time + timedelta(seconds=n),
            title=None if n % 3 == 0 else f"t{n % 5}",
        ))
    db_conn.add_all(rows)
    db_conn.commit()
    return project


def _fetched_row_counts(db_conn):
    counts = []

    def _after(conn, cursor, statement, params, context, executemany):
        if statement.lstrip().upper().startswith("SELECT"):
            counts.append(cursor.rowcount)

    engine = db_conn.get_bind()
    event.listen(engine, "after_cursor_execute", _after)
    return counts, lambda: event.remove(engine, "after_cursor_execute", _after)


@pytest.mark.parametrize("order", ["export", "nullable_asc", "nullable_desc", "none"])
def test_pages_give_the_unpaged_rows_in_the_unpaged_order(
    db_conn, tasks_with_ties_and_nulls, order,
):
    from project_models import Task

    query = db_conn.query(Task).filter(Task.project_id == tasks_with_ties_and_nulls.id)
    query = {
        "export": query.order_by(Task.inner_id.asc(), Task.created_at.asc(), Task.id.asc()),
        "nullable_asc": query.order_by(Task.title, Task.inner_id.desc()),
        "nullable_desc": query.order_by(Task.title.desc(), Task.created_at),
        "none": query,
    }[order]
    expected = [t.id for t in query.order_by(Task.id).all()]
    db_conn.expunge_all()

    counts, stop = _fetched_row_counts(db_conn)
    try:
        paged = [t.id for t in iter_query_pages(query, 5)]
    finally:
        stop()

    assert paged == expected
    assert len(counts) == 5
    assert max(counts) <= 5


def test_a_transaction_ended_between_pages_does_not_break_the_next_page(
    db_conn, tasks_with_ties_and_nulls,
):
    from project_models import Task

    query = db_conn.query(Task).filter(
        Task.project_id == tasks_with_ties_and_nulls.id
    ).order_by(Task.title.desc(), Task.inner_id)
    expected = [t.id for t in query.order_by(Task.id).all()]

    paged = []
    for task in iter_query_pages(query, 4):
        paged.append(task.id)
        db_conn.expunge(task)
        db_conn.commit()

    assert paged == expected


def test_an_order_it_cannot_continue_is_refused(db_conn, tasks_with_ties_and_nulls):
    from sqlalchemy import func

    from project_models import Task

    query = db_conn.query(Task).filter(
        Task.project_id == tasks_with_ties_and_nulls.id
    ).order_by(func.lower(Task.title))

    with pytest.raises(ValueError):
        next(iter_query_pages(query, 5))
