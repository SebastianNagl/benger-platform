"""Batch iteration / memory-bounding helpers shared by the import and export
stream drivers.

Both drivers stream multi-GB row sets and rely on the same two-part memory
bound: pages of rows (export, :func:`iter_query_pages`) / ``ijson`` element
streaming (import) bound the buffer, and an explicit ``Session.expunge`` keeps the SQLAlchemy identity map
from growing for the life of the session. The helpers below are the exact loops
that were previously inlined / duplicated across the two modules. They are pure
move/extract — the flush/expunge cadence and ordering are unchanged.
"""
from typing import Any, Iterator

from sqlalchemy import and_, false, literal, or_, tuple_
from sqlalchemy.sql import operators
from sqlalchemy.sql.elements import UnaryExpression

import content_blobs
from models import Generation, TaskEvaluation
from project_models import Annotation, QuestionnaireResponse


def _keyset_order(query):
    """The ``(attribute key, column, descending)`` terms that order ``query``
    without ties: its own ORDER BY, then the primary key. Only plain ascending
    or descending columns of the queried entity can be continued after a row;
    any other ORDER BY raises ``ValueError``."""
    mapper = query.column_descriptions[0]["entity"].__mapper__
    (pk,) = mapper.primary_key
    terms = []
    for clause in query._order_by_clauses:
        descending = False
        if isinstance(clause, UnaryExpression):
            if clause.modifier is operators.desc_op:
                descending = True
            elif clause.modifier is not operators.asc_op:
                raise ValueError(f"cannot page by ORDER BY {clause}")
            clause = clause.element
        try:
            prop = mapper.get_property_by_column(clause)
        except Exception:
            raise ValueError(f"cannot page by ORDER BY {clause}") from None
        (column,) = prop.columns
        terms.append((prop.key, column, descending))
        if column is pk:
            return terms
    terms.append((mapper.get_property_by_column(pk).key, pk, False))
    return terms


def _after(terms, last):
    """The rows strictly after the values ``last`` in the order ``terms``.

    When every term is NOT NULL and ascending this is one row-value
    comparison ``(a, b, id) > (:a, :b, :id)``, which an index on the
    section's filter columns followed by the same terms bounds. Otherwise
    it is the expanded form, with PostgreSQL's NULL placement for a nullable
    column (last when ascending, first when descending) and a plain range
    comparison for a NOT NULL one."""
    if all(not column.nullable and not descending for _, column, descending in terms):
        if len(terms) == 1:
            return terms[0][1] > last[0]
        return tuple_(*(column for _, column, _ in terms)) > tuple_(
            *(literal(value, column.type) for (_, column, _), value in zip(terms, last))
        )
    branches = []
    equal = []
    for (_, column, descending), value in zip(terms, last):
        if value is None:
            later = column.isnot(None) if descending else None
            same = column.is_(None)
        else:
            later = column < value if descending else column > value
            if column.nullable and not descending:
                later = or_(later, column.is_(None))
            same = column == value
        if later is not None:
            branches.append(and_(*equal, later))
        equal.append(same)
    return or_(*branches) if branches else false()


def iter_query_pages(query, page_size: int) -> Iterator[Any]:
    """Yield the rows of the entity ``query`` in its order, one page of
    ``page_size`` rows at a time, with no cursor open between pages.

    A ``yield_per`` iteration keeps a server-side cursor, and with it the
    session's transaction, open for as long as the caller takes between rows.
    The project export uploads a part to object storage between rows, and no
    worker may wait on storage inside a transaction (``session_transactions``;
    the workers end a transaction idle for ``WORKER_IDLE_IN_TX_TIMEOUT_MS``).
    So each page is one short statement (keyset pagination): the query's own
    ORDER BY with the primary key as the last tie-breaker and the NULLs of a
    nullable column placed as PostgreSQL places them by default, the rows
    strictly after the last row of the previous page, ``LIMIT page_size``.
    Only one page is held at a time, and between two pages the caller may end
    the transaction. ``query`` selects one mapped entity with a single-column
    primary key and orders by plain columns of it.
    """
    terms = _keyset_order(query)
    order = []
    for _, column, descending in terms:
        term = column.desc() if descending else column.asc()
        if column.nullable:
            term = term.nulls_first() if descending else term.nulls_last()
        order.append(term)
    paged = query.order_by(None).order_by(*order)
    last = None
    while True:
        page_q = paged if last is None else paged.filter(_after(terms, last))
        rows = page_q.limit(page_size).all()
        if not rows:
            return
        last = tuple(getattr(rows[-1], key) for key, _, _ in terms)
        yield from rows
        if len(rows) < page_size:
            return


def drain_expunge(db, query, batch_size: int) -> Iterator[Any]:
    """Yield the rows of ``query`` page by page (:func:`iter_query_pages`),
    detaching each once consumed.

    The pages bound the rows read at once and hold no cursor between them;
    the per-row ``expunge`` bounds the identity map. Both halves are required:
    without the expunge every row stays strongly referenced by the identity
    map for the life of the Session, so peak RAM would scale with the whole
    row set rather than one page (the trap that OOMKilled the API pod on large
    exports). Extracted from the two identical ``_drain`` closures in
    ``export_stream.py``.
    """
    for row in iter_query_pages(query, batch_size):
        yield row
        if row in db:
            db.expunge(row)


def fetch_batch_children(db, batch_ids, eval_run_ids):
    """Fetch + group a task batch's child rows with batched ``IN()`` queries.

    Runs the 4 per-batch queries (annotations, questionnaire responses,
    generations, and — when ``eval_run_ids`` is non-empty — task_evaluations
    scoped to those runs) that the JSON/CSV and Label-Studio export batch
    builders both ran identically, and returns:

        (anns_all, qrs_all, gens_all, te_all,
         anns_by_task, qr_by_annotation, gens_by_task)

    The raw ``*_all`` lists are returned alongside the grouping dicts so the
    caller can ``expunge`` them after building its output (the memory bound this
    batching exists for). TaskEvaluation *indexing* is deliberately left to the
    caller: the JSON exporter splits task- vs generation-level via
    ``build_evaluation_indexes``, while the Label-Studio exporter groups all
    evals by task — so only the shared fetch + 3 common grouping dicts are
    extracted here. Behavior is identical to the previous inline preludes (same
    queries, same filters, same grouping).
    """
    anns_all = db.query(Annotation).filter(Annotation.task_id.in_(batch_ids)).all()
    # The annotation's nested ``questionnaire_response`` is its after_submit
    # answer (the #1208 field, kept for one release).
    qrs_all = db.query(QuestionnaireResponse).filter(
        QuestionnaireResponse.task_id.in_(batch_ids),
        QuestionnaireResponse.trigger == "after_submit",
        QuestionnaireResponse.annotation_id.isnot(None),
    ).all()
    # Exported whole: the texts are read with the rows (content_blobs).
    gens_all = (
        db.query(Generation)
        .options(*content_blobs.undefer_texts(Generation))
        .filter(Generation.task_id.in_(batch_ids))
        .all()
    )
    if eval_run_ids:
        te_all = db.query(TaskEvaluation).options(
            *content_blobs.undefer_texts(TaskEvaluation)
        ).filter(
            TaskEvaluation.task_id.in_(batch_ids),
            TaskEvaluation.evaluation_id.in_(eval_run_ids),
        ).all()
    else:
        te_all = []

    anns_by_task: dict = {}
    for a in anns_all:
        anns_by_task.setdefault(a.task_id, []).append(a)
    qr_by_annotation = {qr.annotation_id: qr for qr in qrs_all}
    gens_by_task: dict = {}
    for g in gens_all:
        gens_by_task.setdefault(g.task_id, []).append(g)

    return (
        anns_all, qrs_all, gens_all, te_all,
        anns_by_task, qr_by_annotation, gens_by_task,
    )


def stream_array_rows(db, iter_array_fn, spooled, path: str, batch: int) -> Iterator[Any]:
    """Yield each element of a top-level JSON array one at a time, flushing +
    expunging the session every ``batch`` rows.

    ``iter_array_fn(spooled, path)`` is the ijson element iterator (passed in so
    this helper stays free of any ijson import and matches whatever array reader
    the caller uses). Flushing *before* expunging is load-bearing: it guarantees
    rows still pending from an earlier entity loop are INSERTed (rather than
    silently dropped by ``expunge_all``) before a later loop's children
    FK-reference them. Cross-references travel via string id maps, never live ORM
    objects, so detaching the just-inserted rows is safe. Extracted from
    ``import_stream._stream_rows`` (behavior identical).
    """
    n = 0
    for row in iter_array_fn(spooled, path):
        yield row
        n += 1
        flush_every(db, n, batch)


def flush_every(db, count: int, batch: int) -> None:
    """Flush + expunge the whole session every ``batch`` items.

    Call once per successfully-processed item with the running ``count``. On
    each ``batch``-th item this flushes pending rows to the DB and detaches the
    identity map, bounding peak heap to O(batch) instead of O(file).

    Flushing *before* expunging is load-bearing: it INSERTs rows still pending
    from an earlier entity loop before a later loop's children FK-reference them
    (``expunge_all`` would otherwise silently drop the un-flushed rows).
    Cross-references travel via string id maps, never live ORM objects, so
    detaching the just-inserted rows is safe. This is the exact cadence
    previously inlined at the NDJSON and task-array insert loops in
    ``import_stream`` (and the per-row variant in ``stream_array_rows`` above).
    """
    if count % batch == 0:
        db.flush()
        db.expunge_all()
