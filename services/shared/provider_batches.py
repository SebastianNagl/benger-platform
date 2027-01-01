"""Batch execution mode: runs whose OpenAI and Anthropic calls go through the
providers' Batch APIs at half the price.

An evaluation run or a generation run started with ``execution_mode``
``batch`` (opt-in; never a grading on submit, an exam grading or any other
grading a person waits for) sends its OpenAI and Anthropic calls through the
providers' Batch APIs instead of calling them one by one:

1. A cell (one graded answer) or a trial (one generated answer) runs as
   always, inside :func:`batch_scope`. When it reaches a provider call, the
   provider service hands the request to :func:`batch_call` instead of
   sending it. The first time, that records the request body as a
   ``pending`` :class:`models.ProviderBatchRequest` and raises
   :class:`BatchPending`; the cell skips the judge whose call is pending and
   finishes the rest (a trial ends there).
2. The beat sweep (:func:`sweep`, every two minutes) submits the pending
   requests of a provider, key and model as one batch job, polls the jobs and
   stores every answer (``succeeded``) or why there is none (``errored``,
   ``expired``, ``canceled``) on its request.
3. Once every call of a cell or trial has ended, the sweep sends it again.
   It runs the same code, and each provider call now finds its answer
   (:func:`batch_call` returns the stored response body, which the service
   reads like a live answer) or fails like a failed live call. A call the
   cell makes only now (a retry after an unparsable answer, a second turn) is
   the next round.

A call is identified within its run by the cell or trial (``scope_key``),
the judge it belongs to (``label``, :func:`call_label`), its request body,
and how often the same cell sent that body before in the same execution, so
repeated judges and retries with the same prompt stay separate calls.

Other providers keep calling in real time inside a batch run; each answer
records ``execution_mode`` (``batch`` or absent) in its metadata, and its
cost is priced at the Batch API discount (``provider_capabilities``).

``BatchPending`` derives from ``BaseException`` so the services' and the
judges' ``except Exception`` error handling (retries, error rows) lets it
pass to the cell, which is the one place that handles it.
"""

from __future__ import annotations

import contextlib
import contextvars
import hashlib
import io
import json
import logging
import tempfile
import time
import uuid
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from sqlalchemy.dialects.postgresql import insert as pg_insert

from session_transactions import end_transaction

logger = logging.getLogger(__name__)

REALTIME = "realtime"
BATCH = "batch"
EXECUTION_MODES = (REALTIME, BATCH)

#: Providers whose Batch API the platform uses.
BATCH_PROVIDERS = ("openai", "anthropic")

OPENAI_CHAT = "/v1/chat/completions"
OPENAI_RESPONSES = "/v1/responses"
ANTHROPIC_MESSAGES = "/v1/messages"

OPEN_STATUSES = ("pending", "submitted")
ENDED_STATUSES = ("succeeded", "errored", "expired", "canceled")

#: Requests one batch job may hold. Both APIs allow more (OpenAI 50,000 and
#: 200 MB, Anthropic 100,000 and 256 MB); a smaller job keeps one upload or
#: one results file small and ends sooner.
MAX_REQUESTS_PER_JOB = 2000
MAX_JOB_BYTES = 100 * 1024 * 1024
#: Estimated tokens one job may hold (input estimated as body bytes / 3,
#: which overcounts for English and German text, plus the request's output
#: limit). OpenAI counts every job's tokens against the organization's
#: enqueued-token limit per model and fails a job that exceeds it. A request
#: that already failed for capacity ``n`` times goes to a job of at most
#: ``MAX_JOB_TOKENS / 2**n`` tokens (:func:`_job_token_cap`), so each retry
#: submits smaller jobs.
MAX_JOB_TOKENS = 2_000_000

#: A job the provider failed for its capacity (OpenAI ``token_limit_exceeded``)
#: puts its requests back to pending; they are submitted again after
#: ``CAPACITY_BACKOFF`` times 2 to the number of earlier tries, at most
#: ``MAX_CAPACITY_RETRIES`` times, then fail. Anthropic reports a full queue
#: as HTTP 429 on submission, which the next sweep tries again.
CAPACITY_ERROR_CODES = ("token_limit_exceeded",)
MAX_CAPACITY_RETRIES = 5
CAPACITY_BACKOFF = timedelta(minutes=30)

#: How long the request rows of an ended run are kept after they ended.
RETENTION = timedelta(days=7)

#: A job's requests are claimed (``submitted`` with a ``submission_key`` and
#: no ``batch_id``) before the provider is called and recorded once it
#: accepted the job (:func:`submit_pending`). A claim still unrecorded after
#: :data:`SUBMISSION_GRACE` is looked up at the provider
#: (:func:`reconcile_claimed`). The OpenAI upload stops once
#: :data:`SUBMISSION_DEADLINE` (clearly shorter) has passed since the
#: submission began, and no creation call is made after it; the creation call
#: itself only gets the time left as its per-operation timeout, so one that
#: is still sending when the claim is looked up can create a job after all,
#: which :func:`_record_job` then cancels.
SUBMISSION_DEADLINE = timedelta(minutes=10)
SUBMISSION_GRACE = timedelta(minutes=15)
#: A claim whose job the provider shows neither clearly nor not at all after
#: this long fails its requests instead of waiting for ever.
SUBMISSION_GIVE_UP = timedelta(hours=24)
#: Clock skew allowed between the sweep and the provider's job timestamps.
SUBMISSION_CLOCK_SLACK = timedelta(minutes=2)
#: The OpenAI batch metadata key carrying the claim's ``submission_key``.
SUBMISSION_METADATA_KEY = "benger_submission_key"


class BatchPending(BaseException):
    """The provider call waits for its batch job; the cell defers it."""


class BatchItemFailed(Exception):
    """The batch job ended without an answer for this call (an error the
    provider returned, the job expired or was canceled). Not transient: the
    call fails like a failed live call."""


@dataclass
class BatchScope:
    """The cell or trial whose provider calls go to the Batch API."""

    run_kind: str
    run_id: str
    scope_key: str
    #: How the sweep sends the cell or trial again:
    #: ``{"task": <celery task name>, "kwargs": {...}}``.
    redispatch: Dict[str, Any]
    occurrences: Counter = field(default_factory=Counter)
    #: Labels whose call is pending in this execution.
    deferred: List[str] = field(default_factory=list)


_scope: contextvars.ContextVar[Optional[BatchScope]] = contextvars.ContextVar(
    "provider_batch_scope", default=None
)
_label: contextvars.ContextVar[str] = contextvars.ContextVar("provider_batch_label", default="")
_last_read: contextvars.ContextVar[Optional[Dict[str, Any]]] = contextvars.ContextVar(
    "provider_batch_last_read", default=None
)


@contextlib.contextmanager
def batch_scope(run_kind: str, run_id: str, scope_key: str, redispatch: Dict[str, Any]):
    """Run the body with its OpenAI and Anthropic calls on the Batch API."""
    scope = BatchScope(run_kind, str(run_id), scope_key, redispatch)
    token = _scope.set(scope)
    try:
        yield scope
    finally:
        _scope.reset(token)


@contextlib.contextmanager
def call_label(label: str):
    """Name the judge (or other unit) the calls of the body belong to, so a
    later execution can run only the deferred ones (the cell's
    ``retry_pairs``)."""
    token = _label.set(label)
    try:
        yield
    finally:
        _label.reset(token)


def active_scope() -> Optional[BatchScope]:
    return _scope.get()


def take_read_metadata() -> Dict[str, Any]:
    """Metadata of the last :func:`batch_call` that returned an answer in
    this context (``execution_mode``, ``provider_batch_id``), once; empty
    after a live call."""
    meta = _last_read.get()
    _last_read.set(None)
    return dict(meta) if meta else {}


def is_batch_mode(value: Any) -> bool:
    return value == BATCH


def execution_mode_of(metadata: Any) -> str:
    """The ``execution_mode`` a run's metadata records (a dict, or the JSON
    string the generation worker stores), ``realtime`` without one."""
    if isinstance(metadata, str):
        try:
            metadata = json.loads(metadata)
        except ValueError:
            return REALTIME
    mode = metadata.get("execution_mode") if isinstance(metadata, dict) else None
    return BATCH if mode == BATCH else REALTIME


def _digest(*parts: Any) -> str:
    raw = json.dumps(parts, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def credential_fingerprint(api_key: str) -> str:
    return hashlib.sha256((api_key or "").encode("utf-8")).hexdigest()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _session_factory():
    from database import SessionLocal

    return SessionLocal


# ---------------------------------------------------------------------------
# The call side
# ---------------------------------------------------------------------------


def batch_call(
    provider: str,
    endpoint: str,
    body: Dict[str, Any],
    api_key: str,
    session_factory: Optional[Callable[[], Any]] = None,
) -> Dict[str, Any]:
    """The provider's response body for ``body`` from the Batch API.

    Returns the stored answer (and notes ``execution_mode``/the job id for
    :func:`take_read_metadata`), raises :class:`BatchItemFailed` for a call
    that ended without one, and records the call and raises
    :class:`BatchPending` when there is no answer yet.
    """
    scope = active_scope()
    if scope is None:
        raise RuntimeError("batch_call outside a batch scope")
    from models import ProviderBatchRequest

    label = _label.get()
    request_hash = _digest(provider, endpoint, body)
    occurrence = scope.occurrences[(label, request_hash)]
    scope.occurrences[(label, request_hash)] += 1
    key = _digest(scope.run_kind, scope.run_id, scope.scope_key, label, request_hash, occurrence)

    db = (session_factory or _session_factory())()
    try:
        row = (
            db.query(ProviderBatchRequest)
            .filter(
                ProviderBatchRequest.call_key == key,
                ProviderBatchRequest.consumed_at.is_(None),
            )
            .order_by(ProviderBatchRequest.created_at.desc())
            .first()
        )
        if row is not None and row.status == "succeeded":
            if row.read_at is None and row.redispatched_at is None:
                row.read_at = _now()
                db.commit()
            _last_read.set({"execution_mode": BATCH, "provider_batch_id": row.batch_id})
            return row.result or {}
        if row is not None and row.status in ENDED_STATUSES:
            message = row.error or f"the batch job ended without an answer ({row.status})"
            row.consumed_at = _now()
            if row.read_at is None and row.redispatched_at is None:
                row.read_at = row.consumed_at
            db.commit()
            raise BatchItemFailed(f"{provider} batch: {message}")
        if row is None:
            from encryption_service import encryption_service

            db.add(
                ProviderBatchRequest(
                    call_key=key,
                    run_kind=scope.run_kind,
                    run_id=scope.run_id,
                    scope_key=scope.scope_key,
                    label=label,
                    provider=provider,
                    endpoint=endpoint,
                    model=str(body.get("model") or ""),
                    body=body,
                    credential=encryption_service.encrypt_api_key(api_key),
                    credential_fingerprint=credential_fingerprint(api_key),
                    redispatch=scope.redispatch,
                    status="pending",
                )
            )
            db.commit()
        scope.deferred.append(label)
        raise BatchPending(label)
    finally:
        db.close()


def anthropic_body(api_params: Dict[str, Any]) -> Dict[str, Any]:
    """The Message Batches ``params`` of a Messages call: the request with
    the fields the SDK sends through ``extra_body`` at the top level."""
    body = {k: v for k, v in api_params.items() if k != "extra_body"}
    body.update(api_params.get("extra_body") or {})
    return body


def openai_body(api_params: Dict[str, Any]) -> Dict[str, Any]:
    """The JSONL ``body`` of a Chat Completions or Responses call."""
    body = {k: v for k, v in api_params.items() if k not in ("stream", "stream_options", "extra_body")}
    body.update(api_params.get("extra_body") or {})
    return body


def has_open_requests(db, run_kind: str, run_id: str) -> bool:
    """Whether a call of the run still waits for its job, its replay, or the
    end of its replay (see :func:`settle_replay_group`)."""
    from models import ProviderBatchRequest as R
    from sqlalchemy import and_, or_

    return (
        db.query(R.id)
        .filter(
            R.run_kind == run_kind,
            R.run_id == str(run_id),
            R.settled_at.is_(None),
            or_(
                R.status.in_(OPEN_STATUSES),
                and_(R.read_at.is_(None), R.redispatched_at.is_(None)),
                R.redispatched_at.isnot(None),
            ),
        )
        .first()
        is not None
    )


def settle_replay_group(db, run_id: str, group: Optional[str]) -> int:
    """Mark the requests a replay chord read as done (its finalize runs after
    every replay cell). The answers stay: a cell that deferred another call
    reads them again in its next round; :func:`purge` drops them."""
    if not group:
        return 0
    from models import ProviderBatchRequest as R

    now = _now()
    count = (
        db.query(R)
        .filter(R.run_id == str(run_id), R.replay_group == group, R.settled_at.is_(None))
        .update(
            {R.settled_at: now, R.credential: None},
            synchronize_session=False,
        )
    )
    db.commit()
    return count


def run_summary(db, run_kind: str, run_id: str) -> Dict[str, int]:
    """Count of the run's batch calls per status."""
    from models import ProviderBatchRequest as R
    from sqlalchemy import func

    rows = (
        db.query(R.status, func.count(R.id))
        .filter(R.run_kind == run_kind, R.run_id == str(run_id))
        .group_by(R.status)
        .all()
    )
    return {status: count for status, count in rows}


# ---------------------------------------------------------------------------
# The sweep
# ---------------------------------------------------------------------------


def _client(provider: str, api_key: str):
    if provider == "anthropic":
        from ai_services.anthropic_service import anthropic_client

        return anthropic_client(api_key)
    from ai_services.openai_service import openai_client

    return openai_client(api_key)


def _decrypt(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    from encryption_service import encryption_service

    return encryption_service.decrypt_api_key(value)


def _run_accepts_work(db, run_kind: str, run_id: str) -> Optional[str]:
    """The run's status (None when it is gone)."""
    if run_kind == "evaluation":
        from models import EvaluationRun

        return db.query(EvaluationRun.status).filter(EvaluationRun.id == run_id).scalar()
    from models import ResponseGeneration

    return db.query(ResponseGeneration.status).filter(ResponseGeneration.id == run_id).scalar()


RUNNING = {"evaluation": ("pending", "running"), "generation": ("pending", "running")}
WAITING = {"evaluation": ("paused",), "generation": ("paused",)}


def _job_token_cap(capacity_retries: int) -> int:
    """The estimated tokens a job holding a request may have, halved for
    every capacity failure of the request."""
    return MAX_JOB_TOKENS >> min(int(capacity_retries or 0), 62)


def _jobs(items: List[Tuple[str, int, int, int]]) -> Iterable[List[str]]:
    """The ids of ``items`` (``(id, body size in bytes, estimated tokens,
    token cap)``) cut into jobs below the request and size limits and below
    the smallest token cap of the requests in the job; a request alone
    always makes a job."""
    job: List[str] = []
    size = tokens = 0
    cap = MAX_JOB_TOKENS
    for row_id, row_size, row_tokens, row_cap in items:
        if job and (
            len(job) >= MAX_REQUESTS_PER_JOB
            or size + row_size > MAX_JOB_BYTES
            or tokens + row_tokens > min(cap, row_cap)
        ):
            yield job
            job, size, tokens, cap = [], 0, 0, MAX_JOB_TOKENS
        job.append(row_id)
        size += row_size
        tokens += row_tokens
        cap = min(cap, row_cap)
    if job:
        yield job


def _is_terminal(exc: BaseException) -> bool:
    """Whether the provider refused for good (a rejected key, a missing
    permission, an invalid request, an unknown resource, an account out of
    credit): an HTTP 4xx other than 408, 409 and 429, or a 429 for an
    exhausted quota. A rate limit, a server error or a lost connection
    is tried again on the next sweep."""
    from ai_services.base_service import (
        RETRYABLE_HTTP_STATUSES,
        _http_status,
        _is_exhausted_quota,
    )

    status = _http_status(exc)
    if status is None or status >= 500:
        return False
    return status not in RETRYABLE_HTTP_STATUSES or _is_exhausted_quota(exc)


def _fail_requests(db, ids: Iterable[str], message: str) -> None:
    """End the requests ``ids`` without an answer: their cells fail like a
    failed live call."""
    from models import ProviderBatchRequest as R

    db.query(R).filter(R.id.in_(list(ids))).update(
        {
            R.status: "errored",
            R.error: message,
            R.completed_at: _now(),
            R.credential: None,
            R.body: None,
        },
        synchronize_session=False,
    )


def _answered(exc: BaseException) -> bool:
    """Whether the provider answered the call that raised ``exc`` (an HTTP
    error status), as opposed to no answer at all (a timeout, a dropped
    connection), after which a job may exist."""
    return getattr(exc, "status_code", None) is not None


class _DeadlinePassed(TimeoutError):
    """The submission passed :data:`SUBMISSION_DEADLINE` before the job's
    creation was requested."""


class _DeadlineReader(io.IOBase):
    """The JSONL file as the upload reads it, raising :class:`_DeadlinePassed`
    once ``deadline`` (``time.monotonic``) has passed, so the upload as a
    whole ends by then."""

    def __init__(self, file, deadline: float):
        self._file = file
        self._deadline = deadline

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def read(self, size: int = -1) -> bytes:
        if time.monotonic() >= self._deadline:
            raise _DeadlinePassed("the batch upload passed the submission deadline")
        return self._file.read(size)

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        return self._file.seek(offset, whence)

    def tell(self) -> int:
        return self._file.tell()


class _NotCreated(Exception):
    """The submission failed before the job's creation was requested, so the
    provider holds no job of it (the cause is ``__cause__``)."""


def _submit_job(
    db, provider: str, endpoint: str, api_key: str, ids: List[str], submission_key: str
) -> Tuple[str, Optional[str]]:
    """Submit the requests ``ids`` as one job; ``(batch id, input file id)``.

    Their bodies are read first (into the JSONL file for OpenAI, streamed),
    then the transaction that read ends: the upload of up to
    ``MAX_JOB_BYTES`` and the job's creation run with none open
    (``session_transactions``). An OpenAI job carries ``submission_key`` in
    its metadata, so :func:`reconcile_claimed` can find it. A failure before
    the creation call is raised as :class:`_NotCreated`.

    :data:`SUBMISSION_DEADLINE` runs from the start: the OpenAI upload reads
    its file through :class:`_DeadlineReader`, and a deadline passed before
    the creation call is a failure before it. The creation calls send their
    body in one request the SDK cannot interrupt: the time left is their
    timeout, which bounds each socket operation, not the whole request."""
    from models import ProviderBatchRequest as R

    deadline = time.monotonic() + SUBMISSION_DEADLINE.total_seconds()

    def _time_left() -> float:
        left = deadline - time.monotonic()
        if left <= 0:
            raise _DeadlinePassed("the batch submission passed its deadline")
        return left

    try:
        client = _client(provider, api_key)
        requests = (
            db.query(R.id, R.body).filter(R.id.in_(ids)).order_by(R.created_at).yield_per(100)
        )
        if provider == "anthropic":
            payload = [{"custom_id": row_id, "params": body} for row_id, body in requests]
            end_transaction(db)
        else:
            jsonl = tempfile.TemporaryFile()
            try:
                for row_id, body in requests:
                    line = {"custom_id": row_id, "method": "POST", "url": endpoint, "body": body}
                    jsonl.write(json.dumps(line, ensure_ascii=False).encode("utf-8") + b"\n")
                end_transaction(db)
                jsonl.seek(0)
                upload = client.files.create(
                    file=("benger-batch.jsonl", _DeadlineReader(jsonl, deadline)),
                    purpose="batch",
                    timeout=_time_left(),
                )
            finally:
                jsonl.close()
        timeout = _time_left()
    except Exception as exc:  # noqa: BLE001 - re-raised with the stage it failed in
        raise _NotCreated(str(exc)) from exc
    if provider == "anthropic":
        job = client.messages.batches.create(requests=payload, timeout=timeout)
        return job.id, None
    job = client.batches.create(
        input_file_id=upload.id,
        endpoint=endpoint,
        completion_window="24h",
        metadata={SUBMISSION_METADATA_KEY: submission_key},
        timeout=timeout,
    )
    return job.id, upload.id


def _claim(db, ids: List[str], submission_key: str) -> List[str]:
    """Claim the still ``pending`` requests among ``ids`` for one job and
    commit: ``submitted`` with ``submission_key`` and no ``batch_id``, so no
    other sweep submits them again while the provider is called. Returns the
    claimed ids."""
    from models import ProviderBatchRequest as R

    claimed = [
        row_id
        for (row_id,) in db.query(R.id)
        .filter(R.id.in_(ids), R.status == "pending")
        .with_for_update(skip_locked=True)
        .all()
    ]
    if claimed:
        db.query(R).filter(R.id.in_(claimed)).update(
            {R.status: "submitted", R.submission_key: submission_key, R.submitted_at: _now()},
            synchronize_session=False,
        )
    db.commit()
    return claimed


def _unclaim(db, submission_key: str) -> None:
    """Put the requests of a claim the provider holds no job of back to
    ``pending`` (committed), for the next submission."""
    from models import ProviderBatchRequest as R

    db.query(R).filter(
        R.submission_key == submission_key, R.status == "submitted", R.batch_id.is_(None)
    ).update(
        {R.status: "pending", R.submission_key: None, R.submitted_at: None},
        synchronize_session=False,
    )
    db.commit()


def _record_job(
    db,
    *,
    submission_key: str,
    batch_id: str,
    input_file_id: Optional[str],
    provider: str,
    endpoint: str,
    model: str,
    credential: Optional[str],
    fingerprint: str,
    api_key: str,
) -> int:
    """Record the job ``batch_id`` the provider accepted for the claim
    ``submission_key`` and mark its requests submitted to it, in one short
    transaction. Idempotent: a job recorded before, by this sweep or a
    concurrent one, is not added again.
    A job not recorded before whose claim holds no request any more (it was
    settled meanwhile, e.g. put back to pending and submitted again) is not
    recorded but canceled at the provider, so it is not paid for.
    Returns how many requests it marked."""
    from models import ProviderBatch, ProviderBatchRequest as R

    count = (
        db.query(R)
        .filter(R.submission_key == submission_key, R.status == "submitted", R.batch_id.is_(None))
        .count()
    )
    recorded_before = db.get(ProviderBatch, batch_id) is not None
    if not count and not recorded_before:
        end_transaction(db)
        logger.error(
            "%s batch %s was accepted for claim %s, which was settled meanwhile; canceling it",
            provider, batch_id, submission_key,
        )
        try:
            client = _client(provider, api_key)
            if provider == "anthropic":
                client.messages.batches.cancel(batch_id)
            else:
                client.batches.cancel(batch_id)
        except Exception:  # noqa: BLE001 - best effort, the job only costs what it answers
            logger.exception("%s batch %s could not be canceled", provider, batch_id)
        return 0
    if not recorded_before:
        db.execute(
            pg_insert(ProviderBatch)
            .values(
                id=batch_id,
                provider=provider,
                endpoint=endpoint,
                model=model,
                status="submitted",
                credential=credential,
                credential_fingerprint=fingerprint,
                request_count=count,
                input_file_id=input_file_id,
                submitted_at=_now(),
            )
            .on_conflict_do_nothing(index_elements=[ProviderBatch.id])
        )
    marked = (
        db.query(R)
        .filter(R.submission_key == submission_key, R.status == "submitted", R.batch_id.is_(None))
        .update({R.batch_id: batch_id, R.credential: None}, synchronize_session=False)
    )
    db.commit()
    return marked


def _fail_claim(db, submission_key: str, message: str) -> None:
    """End the unrecorded requests of the claim ``submission_key`` without
    an answer (committed)."""
    from models import ProviderBatchRequest as R

    db.query(R).filter(R.submission_key == submission_key, R.batch_id.is_(None)).update(
        {
            R.status: "errored",
            R.error: message,
            R.completed_at: _now(),
            R.credential: None,
            R.body: None,
        },
        synchronize_session=False,
    )
    db.commit()


#: What :func:`_find_job` answers when the provider shows more than one job
#: that may be the claim's.
_AMBIGUOUS = object()


def _find_job(client, provider: str, submission_key: str, count: int, claimed_at, known: set):
    """The claim's job at the provider: ``(batch id, input file id)``, None
    when the provider holds none, or :data:`_AMBIGUOUS`.

    OpenAI: the job whose metadata carries ``submission_key``, among the jobs
    created since the claim (the listing is newest first). Anthropic's jobs
    carry no metadata: the one job created between the claim and
    :data:`SUBMISSION_GRACE` later with exactly ``count`` requests that is
    not recorded yet (``known``)."""
    since = claimed_at - SUBMISSION_CLOCK_SLACK
    if provider == "anthropic":
        until = claimed_at + SUBMISSION_GRACE
        candidates = []
        for job in client.messages.batches.list(limit=100):
            created = job.created_at
            if created < since:
                break
            counts = job.request_counts
            total = sum(
                int(getattr(counts, name, 0) or 0)
                for name in ("processing", "succeeded", "errored", "canceled", "expired")
            )
            if created <= until and total == count and job.id not in known:
                candidates.append(job.id)
        if not candidates:
            return None
        return (candidates[0], None) if len(candidates) == 1 else _AMBIGUOUS
    for job in client.batches.list(limit=100):
        if datetime.fromtimestamp(job.created_at, tz=timezone.utc) < since:
            break
        if (getattr(job, "metadata", None) or {}).get(SUBMISSION_METADATA_KEY) == submission_key:
            return job.id, getattr(job, "input_file_id", None)
    return None


def reconcile_claimed(db) -> int:
    """Settle the claims still unrecorded after :data:`SUBMISSION_GRACE`: the
    sweep that claimed them died, or lost its connection, between calling
    the provider and recording the job, or the provider's answer to the
    creation did not arrive. Each claim is looked up at the provider
    (:func:`_find_job`, with no transaction open): a job found is recorded,
    so its requests are read like any other job's and never submitted a
    second time; a claim the provider holds no job of goes back to
    ``pending``; one the provider cannot tell apart, or a lookup the
    provider fails, stays claimed and fails after :data:`SUBMISSION_GIVE_UP`,
    and a lookup it refuses for good (:func:`_is_terminal`) fails the claim
    at once. One claim's failure does not stop the others. Returns how many
    requests it recorded as submitted."""
    from models import ProviderBatch, ProviderBatchRequest as R

    now = _now()
    claims: Dict[str, Dict[str, Any]] = {}
    for row in (
        db.query(
            R.id, R.submission_key, R.provider, R.endpoint, R.model,
            R.credential_fingerprint, R.credential, R.submitted_at,
        )
        .filter(
            R.status == "submitted",
            R.batch_id.is_(None),
            R.submission_key.isnot(None),
            R.submitted_at < now - SUBMISSION_GRACE,
        )
        .all()
    ):
        claim = claims.setdefault(
            row.submission_key,
            {
                "provider": row.provider, "endpoint": row.endpoint, "model": row.model,
                "fingerprint": row.credential_fingerprint, "credential": row.credential,
                "claimed_at": row.submitted_at, "count": 0,
            },
        )
        claim["count"] += 1
        claim["credential"] = claim["credential"] or row.credential
        claim["claimed_at"] = min(claim["claimed_at"], row.submitted_at)
    if not claims:
        db.commit()
        return 0
    known = {
        batch_id
        for (batch_id,) in db.query(ProviderBatch.id).filter(
            ProviderBatch.submitted_at >= min(c["claimed_at"] for c in claims.values())
            - SUBMISSION_CLOCK_SLACK
        )
    }
    end_transaction(db)

    recorded = 0
    for key, claim in claims.items():
        try:
            recorded += _reconcile_claim(db, key, claim, known, now)
        except Exception:  # noqa: BLE001 - the other claims still settle
            db.rollback()
            logger.exception("%s claim %s could not be reconciled", claim["provider"], key)
    return recorded


def _reconcile_claim(db, key: str, claim: Dict[str, Any], known: set, now) -> int:
    """Settle one claim for :func:`reconcile_claimed`. Returns how many
    requests it recorded as submitted."""
    api_key = _decrypt(claim["credential"])
    if not api_key:
        _fail_claim(db, key, "the stored API key could not be read")
        return 0
    given_up = claim["claimed_at"] < now - SUBMISSION_GIVE_UP
    try:
        found = _find_job(
            _client(claim["provider"], api_key),
            claim["provider"],
            key,
            claim["count"],
            claim["claimed_at"],
            known,
        )
    except Exception as exc:  # noqa: BLE001 - classified below
        if _is_terminal(exc) or given_up:
            logger.error(
                "%s claim %s could not be looked up; failing it: %s", claim["provider"], key, exc
            )
            _fail_claim(db, key, f"the batch job could not be looked up at the provider: {exc}")
        else:
            logger.warning("%s claim %s could not be looked up: %s", claim["provider"], key, exc)
        return 0
    if found is None:
        logger.warning("%s claim %s has no job at the provider; resubmitting", claim["provider"], key)
        _unclaim(db, key)
        return 0
    if found is _AMBIGUOUS:
        if given_up:
            _fail_claim(
                db, key, "could not tell which batch job the provider accepted for the request"
            )
        return 0
    batch_id, input_file_id = found
    known.add(batch_id)
    marked = _record_job(
        db,
        submission_key=key,
        batch_id=batch_id,
        input_file_id=input_file_id,
        provider=claim["provider"],
        endpoint=claim["endpoint"],
        model=claim["model"],
        credential=claim["credential"],
        fingerprint=claim["fingerprint"],
        api_key=api_key,
    )
    if marked:
        logger.info("Recorded %s batch %s of claim %s", claim["provider"], batch_id, key)
    return marked


def submit_pending(db) -> int:
    """Submit the pending requests of running runs, one job per provider,
    endpoint, key and model. Requests of ended runs are canceled; those of
    paused runs wait. A job the provider refuses for good (:func:`_is_terminal`)
    or whose key cannot be read fails its requests.

    Each job's requests are claimed in a committed transaction first
    (:func:`_claim`), the provider is called with no transaction open, and
    the accepted job is recorded in a short transaction afterwards
    (:func:`_record_job`). A failure before the creation call puts the claim
    back to pending; a lost record or a creation call without an answer
    leaves the claim to :func:`reconcile_claimed`, which runs first."""
    from models import ProviderBatchRequest as R
    from sqlalchemy import Integer, Text, cast, func, or_

    recorded = reconcile_claimed(db)
    pending = (
        db.query(
            R.id,
            R.run_kind,
            R.run_id,
            R.provider,
            R.endpoint,
            R.credential_fingerprint,
            R.model,
            R.credential,
            R.capacity_retries,
            func.coalesce(func.octet_length(cast(R.body, Text)), 0),
            func.coalesce(
                R.body["max_tokens"].astext.cast(Integer),
                R.body["max_completion_tokens"].astext.cast(Integer),
                R.body["max_output_tokens"].astext.cast(Integer),
                0,
            ),
        )
        .filter(R.status == "pending", or_(R.submit_after.is_(None), R.submit_after <= _now()))
        .order_by(R.created_at)
        .all()
    )
    groups: Dict[Tuple[str, str, str, str], List[Tuple[str, int, int, int]]] = defaultdict(list)
    credentials: Dict[Tuple[str, str, str, str], Optional[str]] = {}
    statuses: Dict[Tuple[str, str], Optional[str]] = {}
    now = _now()
    for (
        row_id, run_kind, run_id, provider, endpoint, fingerprint, model, credential, retries,
        size, output,
    ) in pending:
        run = (run_kind, run_id)
        if run not in statuses:
            statuses[run] = status = _run_accepts_work(db, *run)
            if status not in RUNNING[run_kind] and status not in WAITING[run_kind]:
                db.query(R).filter(
                    R.run_kind == run_kind, R.run_id == run_id, R.status == "pending"
                ).update(
                    {
                        R.status: "canceled",
                        R.error: f"the run ended ({status}) before the request was submitted",
                        R.completed_at: now,
                        R.credential: None,
                        R.consumed_at: now,
                        R.redispatched_at: now,
                        R.settled_at: now,
                    },
                    synchronize_session=False,
                )
        if statuses[run] not in RUNNING[run_kind]:
            continue
        group = (provider, endpoint, fingerprint, model)
        groups[group].append(
            (row_id, int(size), int(size) // 3 + int(output), _job_token_cap(retries))
        )
        credentials.setdefault(group, credential)
    db.commit()

    submitted = recorded
    for (provider, endpoint, fingerprint, model), items in groups.items():
        credential = credentials[(provider, endpoint, fingerprint, model)]
        api_key = _decrypt(credential)
        for ids in _jobs(items):
            if not api_key:
                _fail_requests(db, ids, "the stored API key could not be read")
                db.commit()
                continue
            # Claimed before the provider is called, recorded once it
            # accepted the job: a job whose recording is lost is found again
            # by reconcile_claimed instead of being submitted (and paid) twice.
            key = uuid.uuid4().hex
            claimed = _claim(db, ids, key)
            if not claimed:
                continue
            try:
                batch_id, input_file_id = _submit_job(
                    db, provider, endpoint, api_key, claimed, key
                )
            except Exception as exc:  # noqa: BLE001 - one job must not stop the sweep
                db.rollback()
                cause = exc.__cause__ if isinstance(exc, _NotCreated) else exc
                if _is_terminal(cause):
                    logger.warning("%s batch submission refused: %s", provider, cause)
                    _fail_requests(db, claimed, f"the provider refused the batch job: {cause}")
                    db.commit()
                elif isinstance(exc, _NotCreated) or _answered(cause):
                    # No creation call was made, or the provider answered it
                    # with an error: it holds no job of this claim.
                    logger.warning("%s batch submission failed: %s", provider, cause)
                    _unclaim(db, key)
                else:
                    # No answer to the creation call (a timeout, a dropped
                    # connection): the provider may have created the job.
                    # reconcile_claimed looks it up once the claim is
                    # SUBMISSION_GRACE old.
                    logger.warning(
                        "%s batch creation failed, claim %s is looked up later: %s",
                        provider, key, cause,
                    )
                continue
            try:
                marked = _record_job(
                    db,
                    submission_key=key,
                    batch_id=batch_id,
                    input_file_id=input_file_id,
                    provider=provider,
                    endpoint=endpoint,
                    model=model,
                    credential=credential,
                    fingerprint=fingerprint,
                    api_key=api_key,
                )
            except Exception:  # noqa: BLE001 - reconcile_claimed records it later
                db.rollback()
                logger.exception(
                    "%s batch %s was accepted but not recorded; claim %s is looked up later",
                    provider, batch_id, key,
                )
                continue
            submitted += marked
            if marked:
                logger.info("Submitted %d %s requests as batch %s", marked, provider, batch_id)
    return submitted


def _error_text(error: Any) -> str:
    if isinstance(error, dict):
        inner = error.get("error") if isinstance(error.get("error"), dict) else error
        return str(inner.get("message") or inner.get("type") or inner.get("code") or error)
    return str(error)


def _anthropic_results(client, batch) -> Tuple[bool, str, Dict[str, Tuple[str, Any, Optional[str]]]]:
    job = client.messages.batches.retrieve(batch.id)
    status = getattr(job, "processing_status", None) or ""
    if status != "ended":
        return False, status, {}
    results: Dict[str, Tuple[str, Any, Optional[str]]] = {}
    for entry in client.messages.batches.results(batch.id):
        outcome = entry.result
        kind = getattr(outcome, "type", None)
        if kind == "succeeded":
            results[entry.custom_id] = ("succeeded", outcome.message.model_dump(mode="json"), None)
        elif kind == "errored":
            error = getattr(outcome, "error", None)
            dumped = error.model_dump(mode="json") if hasattr(error, "model_dump") else error
            results[entry.custom_id] = ("errored", None, _error_text(dumped))
        else:
            results[entry.custom_id] = (
                "expired" if kind == "expired" else "canceled",
                None,
                f"the batch request was {kind}",
            )
    return True, status, results


def _file_lines(client, file_id: Optional[str]) -> List[Dict[str, Any]]:
    if not file_id:
        return []
    content = client.files.content(file_id)
    text = content.text if hasattr(content, "text") else content.read().decode("utf-8")
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def _openai_results(client, batch) -> Tuple[bool, str, Dict[str, Tuple[str, Any, Optional[str]]]]:
    job = client.batches.retrieve(batch.id)
    status = getattr(job, "status", None) or ""
    if status not in ("completed", "expired", "cancelled", "failed"):
        return False, status, {}
    results: Dict[str, Tuple[str, Any, Optional[str]]] = {}
    for line in _file_lines(client, getattr(job, "output_file_id", None)) + _file_lines(
        client, getattr(job, "error_file_id", None)
    ):
        custom_id = line.get("custom_id")
        response = line.get("response") or {}
        if response.get("status_code") == 200 and isinstance(response.get("body"), dict):
            results[custom_id] = ("succeeded", response["body"], None)
            continue
        error = line.get("error") or (response.get("body") or {}).get("error") or response
        kind = "expired" if (isinstance(error, dict) and error.get("code") == "batch_expired") else "errored"
        results[custom_id] = (kind, None, _error_text(error))
    if status == "failed":
        errors = getattr(job, "errors", None)
        data = getattr(errors, "data", None) or []
        reason = "; ".join(str(getattr(e, "message", e)) for e in data) or "the batch job failed"
        capacity = any(getattr(e, "code", None) in CAPACITY_ERROR_CODES for e in data)
        results.setdefault("__job__", ("capacity" if capacity else "errored", None, reason))
    return True, status, results


def poll_submitted(db) -> int:
    """Read the answers of the jobs that have ended; returns how many
    requests got one. A job the provider refuses to show for good
    (:func:`_is_terminal`) or whose key cannot be read ends without
    answers."""
    from models import ProviderBatch, ProviderBatchRequest as R

    ended = 0
    for batch in db.query(ProviderBatch).filter(ProviderBatch.status == "submitted").all():
        api_key = _decrypt(batch.credential)
        if not api_key:
            done, provider_status = True, "unreadable"
            results = {"__job__": ("errored", None, "the stored API key could not be read")}
        else:
            # The read of the job and the download of its answers run with
            # no transaction open (session_transactions); ``batch`` stays
            # loaded across this commit.
            end_transaction(db)
            try:
                client = _client(batch.provider, api_key)
                reader = _anthropic_results if batch.provider == "anthropic" else _openai_results
                done, provider_status, results = reader(client, batch)
            except Exception as exc:  # noqa: BLE001 - retried on the next sweep
                if not _is_terminal(exc):
                    logger.warning("%s batch %s could not be read: %s", batch.provider, batch.id, exc)
                    continue
                logger.warning("%s batch %s was refused: %s", batch.provider, batch.id, exc)
                done, provider_status = True, "refused"
                results = {"__job__": ("errored", None, f"the provider refused the batch job: {exc}")}
        batch.provider_status = provider_status
        batch.checked_at = _now()
        if not done:
            db.commit()
            continue
        now = _now()
        job_error = results.pop("__job__", None)
        for row in db.query(R).filter(R.batch_id == batch.id, R.status == "submitted").all():
            status, result, error = results.get(row.id) or job_error or (
                "canceled" if provider_status in ("cancelled", "canceled") else "expired",
                None,
                f"the batch job ended ({provider_status}) without an answer for the request",
            )
            if status == "capacity":
                if row.capacity_retries < MAX_CAPACITY_RETRIES:
                    row.status = "pending"
                    row.batch_id = row.submitted_at = None
                    row.credential = batch.credential
                    row.error = error
                    row.submit_after = now + CAPACITY_BACKOFF * (2 ** row.capacity_retries)
                    row.capacity_retries += 1
                    continue
                status = "errored"
            row.status = status
            row.result = result
            row.error = error
            row.completed_at = now
            row.body = None
            ended += 1
        batch.status = "ended"
        batch.ended_at = now
        batch.credential = None
        db.commit()
        logger.info("%s batch %s ended (%s)", batch.provider, batch.id, provider_status)
    return ended


def _retry_pairs(labels: Iterable[str]) -> List[List[str]]:
    pairs = []
    for label in sorted(set(labels)):
        if "|" in label:
            judge_run_id, field_key = label.split("|", 1)
            pairs.append([judge_run_id, field_key])
    return pairs


def redispatch_ended(db, send_task: Callable[..., Any]) -> int:
    """Send again every cell or trial whose calls have all ended, so it reads
    its answers. Returns how many were sent.

    ``send_task(kind, run_id, items, group)`` sends them: for an evaluation
    run the replay cells as one chord with the finalize callback, for a
    generation one trial each. A run that ended is settled without a replay;
    a paused one waits (its resume reads the answers).
    """
    from models import ProviderBatchRequest as R

    ended = (
        db.query(R)
        .filter(
            R.status.in_(ENDED_STATUSES),
            R.redispatched_at.is_(None),
            R.read_at.is_(None),
            R.settled_at.is_(None),
        )
        .all()
    )
    by_scope: Dict[Tuple[str, str, str], List[Any]] = defaultdict(list)
    for row in ended:
        by_scope[(row.run_kind, row.run_id, row.scope_key)].append(row)

    sent = 0
    by_run: Dict[Tuple[str, str], List[Tuple[Dict[str, Any], List[Any]]]] = defaultdict(list)
    now = _now()
    for (run_kind, run_id, scope_key), rows in by_scope.items():
        still_open = (
            db.query(R.id)
            .filter(
                R.run_kind == run_kind,
                R.run_id == run_id,
                R.scope_key == scope_key,
                R.status.in_(OPEN_STATUSES),
            )
            .first()
        )
        if still_open is not None:
            continue
        status = _run_accepts_work(db, run_kind, run_id)
        if status in WAITING[run_kind]:
            continue
        if status not in RUNNING[run_kind]:
            for row in rows:
                row.redispatched_at = row.settled_at = row.consumed_at = now
                row.body = row.result = row.credential = None
            continue
        redispatch = dict(rows[-1].redispatch or {})
        kwargs = dict(redispatch.get("kwargs") or {})
        if run_kind == "evaluation":
            kwargs["retry_pairs"] = _retry_pairs(r.label for r in rows) or kwargs.get("retry_pairs")
            kwargs["batch_round"] = int(kwargs.get("batch_round") or 0) + 1
        redispatch["kwargs"] = kwargs
        by_run[(run_kind, run_id)].append((redispatch, rows))
    db.commit()

    for (run_kind, run_id), items in by_run.items():
        group = uuid.uuid4().hex
        # Marked before the send: a replay cell may read its answers (and the
        # replay's finalize settle them) before this sweep would commit.
        now = _now()
        for _, rows in items:
            for row in rows:
                row.redispatched_at = now
                row.replay_group = group
                if run_kind == "generation":
                    # A trial has no finalize: it is done once sent again.
                    row.settled_at = now
        db.commit()
        try:
            send_task(run_kind, run_id, [redispatch for redispatch, _ in items], group)
        except Exception as exc:  # noqa: BLE001 - retried on the next sweep
            logger.warning("replay of %s %s could not be sent: %s", run_kind, run_id, exc)
            for _, rows in items:
                for row in rows:
                    row.redispatched_at = row.replay_group = row.settled_at = None
            db.commit()
            continue
        sent += len(items)
    return sent


def purge(db, now: Optional[datetime] = None) -> int:
    """Delete the request rows of ended runs that ended (were answered,
    failed, canceled or settled) more than :data:`RETENTION` ago, and the
    ended jobs no row refers to any more. A running or paused run keeps all
    of its rows."""
    from models import ProviderBatch, ProviderBatchRequest as R
    from sqlalchemy import exists, func

    cutoff = (now or _now()) - RETENTION
    ended_before = func.coalesce(R.settled_at, R.completed_at) < cutoff
    count = 0
    for run_kind, run_id in db.query(R.run_kind, R.run_id).filter(ended_before).distinct().all():
        status = _run_accepts_work(db, run_kind, run_id)
        if status in RUNNING[run_kind] or status in WAITING[run_kind]:
            continue
        count += (
            db.query(R)
            .filter(R.run_kind == run_kind, R.run_id == run_id, ended_before)
            .delete(synchronize_session=False)
        )
    db.query(ProviderBatch).filter(
        ProviderBatch.status == "ended",
        ProviderBatch.ended_at < cutoff,
        ~exists().where(R.batch_id == ProviderBatch.id),
    ).delete(synchronize_session=False)
    db.commit()
    return count


def sweep(db, send_task: Callable[..., Any]) -> Dict[str, int]:
    """One beat tick: read ended jobs, send their cells again, submit what
    is pending, drop old rows."""
    return {
        "ended": poll_submitted(db),
        "redispatched": redispatch_ended(db, send_task),
        "submitted": submit_pending(db),
        "purged": purge(db),
    }
