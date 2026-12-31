"""
Database configuration and session management
"""

import asyncio
import logging
import os
from contextlib import contextmanager
from contextvars import ContextVar, Token
from typing import AsyncGenerator, Dict, Generator


from dotenv import load_dotenv  # noqa: E402
from sqlalchemy import create_engine, event  # noqa: E402
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import (  # noqa: E402
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.ext.declarative import DeclarativeMeta, declarative_base  # noqa: E402
from sqlalchemy.orm import Session, sessionmaker  # noqa: E402


logger = logging.getLogger(__name__)
load_dotenv()

# Database URL from environment variable
# Support both DATABASE_URL and DATABASE_URI for compatibility
DATABASE_URL = os.getenv("DATABASE_URL") or os.getenv("DATABASE_URI")
if not DATABASE_URL:
    # Build from individual PostgreSQL environment variables
    pg_user = os.getenv("POSTGRES_USER", "postgres")
    pg_password = os.getenv("POSTGRES_PASSWORD", "changeme")
    pg_host = os.getenv("POSTGRES_HOST", "db")
    pg_port = os.getenv("POSTGRES_PORT", "5432")
    pg_db = os.getenv("POSTGRES_DB", "postgres")
    DATABASE_URL = f"postgresql://{pg_user}:{pg_password}@{pg_host}:{pg_port}/{pg_db}"

# Create engine with connection pool configuration
# Configure pool based on environment for E2E test performance
is_e2e_test = os.getenv("ENVIRONMENT") == "test"
# Under pytest, a request driven by the sync Starlette TestClient runs in a
# fresh event loop per request (anyio portal). A pooled asyncpg connection
# bound to a previous loop then raises "attached to a different loop" /
# "Event loop is closed" when an async-lane endpoint is hit through that sync
# client. NullPool opens a fresh connection per checkout (on the current loop),
# eliminating that whole flake class. Test-only — production keeps its pool.
is_testing = os.getenv("TESTING", "").lower() in ("1", "true", "yes")


def pool_env(name: str, default: int) -> int:
    """A non-negative pool size from the environment, else ``default``."""
    try:
        return max(int(os.getenv(name, default)), 0)
    except (TypeError, ValueError):
        logger.warning("Ignoring %s=%r: not an integer", name, os.getenv(name))
        return default


# Connection budget per uvicorn PROCESS (every --workers process has its own
# two pools). Postgres refuses connections past max_connections (200 in the
# chart, 3 of them reserved for superusers), and during a rollout three api
# pods (2 + maxSurge 1) run next to the surging worker pods. With 2 processes
# per pod and these defaults the api holds at most 3 x 2 x (10 + 6) = 96;
# the workers keep 2 idle connections per fork (about 24 forks during a
# rollout, 48) plus the fast pool's grading bursts (WORKER_DB_POOL_SIZE in
# services/workers/database.py), which leaves room for the migrations job,
# beat and the exporter. The former 30 + 15 per process (270 for three pods)
# could exhaust Postgres during a deploy under exam load. A deployment with
# more processes per pod or more replicas sets DB_POOL_SIZE,
# DB_MAX_OVERFLOW, DB_ASYNC_POOL_SIZE and DB_ASYNC_MAX_OVERFLOW to match its
# max_connections.
pool_config = {
    "pool_size": pool_env("DB_POOL_SIZE", 20 if is_e2e_test else 5),
    "max_overflow": pool_env("DB_MAX_OVERFLOW", 30 if is_e2e_test else 5),
    "pool_pre_ping": True,
    "pool_recycle": 3600,
    "pool_timeout": 5,
}


def connect_timeout_env(name: str, default: int) -> int:
    """A connect timeout in whole seconds (at least 2, libpq's minimum) from
    the environment, else ``default``."""
    return max(pool_env(name, default), 2)


# How long opening a new connection may take before it fails (libpq
# connect_timeout for the sync engine, asyncpg's timeout for the async one).
# Without it a connect after a PostgreSQL restart hung for 39 s in a staging
# load test (libpq has no limit, asyncpg waits 60 s), longer than the
# browser's 30 s request timeout, so the request was aborted and not
# repeated. After DB_CONNECT_TIMEOUT seconds the request fails as a 503
# (``is_database_connect_failure``), which the browser repeats.
CONNECT_TIMEOUT_SECONDS = connect_timeout_env("DB_CONNECT_TIMEOUT", 3)

# Postgres-side timeouts so a single hot path can't pin a backend forever.
# statement_timeout: kill any query that runs longer than 15s.
# idle_in_transaction_session_timeout: Postgres force-closes a backend that
#   sits with an open transaction for 30s (the failure mode that wedged the
#   pool in the 2026-05-18 incident — a streaming endpoint held a Session
#   across `await asyncio.sleep(2)` and SQLAlchemy's auto-begin left the
#   connection IDLE IN TRANSACTION between polls).
# application_name: makes pg_stat_activity immediately diagnostic.
connect_args = {
    "options": "-c statement_timeout=15000 -c idle_in_transaction_session_timeout=30000",
    "application_name": "benger-api",
    "connect_timeout": CONNECT_TIMEOUT_SECONDS,
}

engine = create_engine(DATABASE_URL, connect_args=connect_args, **pool_config)

# Create session factory
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

# Create base class for models
Base: DeclarativeMeta = declarative_base()


# ---- Async engine (Phase 0 of the asyncpg migration) -----------------------
#
# Lives alongside the sync engine; every existing handler continues to use
# get_db() + SessionLocal unchanged. Future handlers opt into async DB by
# taking `db: AsyncSession = Depends(get_async_db)` and calling `await
# db.execute(select(...))`. See benger-platform/CLAUDE.md for the rule.
#
# Critical config differences from the sync engine:
#   * URL scheme switches to `postgresql+asyncpg://` — asyncpg, not psycopg2.
#   * `connect_args` uses `server_settings={...}` instead of the psycopg2
#     `-c options` string (asyncpg's API for the same Postgres-side config).
#   * `application_name` is "benger-api-async" so pg_stat_activity can
#     distinguish sync vs async traffic at a glance — essential for the
#     migration's canary gating.
#   * Pool size: DB_ASYNC_POOL_SIZE / DB_ASYNC_MAX_OVERFLOW (default 3 + 3
#     per process), part of the connection budget next to pool_config above.
#     Once more traffic moves to async, shift connections from the sync pool.
ASYNC_DATABASE_URL: str | None = None
async_engine = None
AsyncSessionLocal = None

if DATABASE_URL and DATABASE_URL.startswith("postgresql"):
    # psycopg2 → asyncpg URL rewrite. `postgresql+asyncpg://` vs
    # `postgresql://`.
    ASYNC_DATABASE_URL = DATABASE_URL.replace(
        "postgresql://", "postgresql+asyncpg://", 1
    )

    async_connect_args = {
        "server_settings": {
            "statement_timeout": "15000",
            "idle_in_transaction_session_timeout": "30000",
            "application_name": "benger-api-async",
        },
        "timeout": CONNECT_TIMEOUT_SECONDS,
    }

    if is_testing:
        # NullPool: no cross-loop connection reuse under the sync TestClient.
        from sqlalchemy.pool import NullPool

        async_pool_config = {"poolclass": NullPool}
    else:
        async_pool_config = {
            "pool_size": pool_env("DB_ASYNC_POOL_SIZE", 10 if is_e2e_test else 3),
            "max_overflow": pool_env("DB_ASYNC_MAX_OVERFLOW", 20 if is_e2e_test else 3),
            "pool_pre_ping": True,
            "pool_recycle": 3600,
            "pool_timeout": 5,
        }

    async_engine = create_async_engine(
        ASYNC_DATABASE_URL,
        connect_args=async_connect_args,
        **async_pool_config,
    )

    @event.listens_for(async_engine.sync_engine, "do_connect")
    def _connect_timeout_as_operational_error(dialect, conn_rec, cargs, cparams):
        """asyncpg reports a connect timeout as a bare ``TimeoutError``, which
        SQLAlchemy passes through unwrapped. Raise it as the driver's
        OperationalError instead, so it arrives as the same
        ``sqlalchemy.exc.OperationalError`` the sync engine raises for its
        connect timeout."""
        try:
            return dialect.connect(*cargs, **cparams)
        except TimeoutError as exc:
            raise dialect.loaded_dbapi.OperationalError(
                f"connection to the database timed out after "
                f"{CONNECT_TIMEOUT_SECONDS}s"
            ) from exc

    AsyncSessionLocal = async_sessionmaker(
        bind=async_engine,
        class_=AsyncSession,
        expire_on_commit=False,
    )


# ---- Session cleanup that survives a dead connection ------------------------
#
# `idle_in_transaction_session_timeout` (above) makes Postgres terminate a
# backend whose session sat in an open transaction for 30 s. A request that
# loaded rows (the `require_user` dependency alone does that) and then waited
# on a slow provider call or an SSE stream finds its connection gone when the
# dependency cleanup runs; `close()` tries to ROLLBACK on the dead socket and
# raises. Raised from dependency cleanup that surfaced as an unhandled
# "Exception in ASGI application" after the response had already been sent.
# Cleanup therefore logs one warning line, invalidates the connection so the
# pool discards it, and never raises.
_DEAD_CONNECTION_ERRORS: tuple = (DBAPIError, ConnectionError)
try:
    import psycopg2

    _DEAD_CONNECTION_ERRORS += (psycopg2.OperationalError, psycopg2.InterfaceError)
except ImportError:  # pragma: no cover - psycopg2 is a hard dependency
    pass
try:
    import asyncpg

    _DEAD_CONNECTION_ERRORS += (asyncpg.InterfaceError, asyncpg.PostgresConnectionError)
except ImportError:  # pragma: no cover - asyncpg is a hard dependency
    pass


def is_database_unavailable(exc: BaseException) -> bool:
    """Whether ``exc`` means the database could not be reached or dropped the
    connection (a PostgreSQL restart, an exhausted pool), rather than a fault
    of the request. Such a failure is worth a retryable 503, never a 401 or
    500: the same request succeeds once the database is back.
    """
    from sqlalchemy.exc import InterfaceError, OperationalError
    from sqlalchemy.exc import TimeoutError as PoolTimeoutError

    for candidate in (exc, getattr(exc, "orig", None)):
        if candidate is None:
            continue
        if isinstance(candidate, (OperationalError, InterfaceError, PoolTimeoutError)):
            return True
        if isinstance(candidate, DBAPIError) and candidate.connection_invalidated:
            return True
        if isinstance(candidate, _DEAD_CONNECTION_ERRORS) and not isinstance(
            candidate, DBAPIError
        ):
            return True
    return False


def is_database_connect_failure(exc: BaseException) -> bool:
    """Whether ``exc`` means a new database connection could not be opened or
    taken from the pool (a connect timeout or refusal during a PostgreSQL
    restart, an exhausted pool), before any statement of it ran.

    Narrower than :func:`is_database_unavailable`, which also covers a
    connection that broke off during a statement and a statement cancelled by
    a timeout. The API answers such a failure with a retryable 503 as long as
    the request has not sent a write (``main.py``): no statement ran on the
    connection that could not be opened, while a statement that broke off may
    have taken effect.
    """
    if not is_database_unavailable(exc):
        return False
    # SQLAlchemy records the statement on errors raised while executing one;
    # errors raised while connecting carry none.
    return getattr(exc, "statement", None) is None


# The state dict of the HTTP request being handled (``scope["state"]``, set by
# ``middleware.database_writes``), so a write sent in any session that request
# runs is recorded on it before it is sent, whether or not its commit is then
# acknowledged. Reads (SELECT, SHOW), such as the authentication lookup, the
# savepoints around them and the commit that ends them are not recorded.
_request_state: ContextVar[dict | None] = ContextVar(
    "database_request_state", default=None
)
_WROTE_KEY = "database_wrote"


def track_request_writes(state: dict) -> Token:
    """Record every write sent in the current context on ``state``."""
    return _request_state.set(state)


def untrack_request_writes(token: Token) -> None:
    _request_state.reset(token)


_READ_STATEMENTS = frozenset({"SELECT", "SHOW", "SAVEPOINT", "RELEASE", "ROLLBACK"})


@event.listens_for(Engine, "before_cursor_execute")
def _note_write_statement(conn, cursor, statement, parameters, context, executemany):
    state = _request_state.get()
    if state is None:
        return
    words = statement.split(None, 1)
    if not words or words[0].upper() not in _READ_STATEMENTS:
        state[_WROTE_KEY] = True


def request_has_written(scope) -> bool:
    """Whether the request of ``scope`` sent a database write."""
    return bool((scope.get("state") or {}).get(_WROTE_KEY))


def _short_error(exc: BaseException) -> str:
    lines = str(exc).strip().splitlines()
    return f"{type(exc).__name__}: {lines[0] if lines else ''}"


def close_session_safely(db: Session) -> None:
    """Close a sync session; a dead connection is invalidated, never raised."""
    try:
        db.close()
        return
    except _DEAD_CONNECTION_ERRORS as exc:
        logger.warning(
            "Discarding dead database connection during session cleanup (%s)",
            _short_error(exc),
        )
    except Exception as exc:  # noqa: BLE001 - cleanup must never raise
        logger.error(
            "Unexpected error during database session cleanup (%s)", _short_error(exc)
        )
    try:
        db.invalidate()
    except Exception as exc:  # noqa: BLE001 - the connection is gone either way
        logger.debug("Session invalidate after failed close raised %s", _short_error(exc))


async def aclose_session_safely(db: AsyncSession) -> None:
    """Async counterpart of :func:`close_session_safely`."""
    try:
        # Shielded like AsyncSession.__aexit__: a cancelled request must not
        # abandon the connection half-closed.
        await asyncio.shield(db.close())
        return
    except _DEAD_CONNECTION_ERRORS as exc:
        logger.warning(
            "Discarding dead database connection during session cleanup (%s)",
            _short_error(exc),
        )
    except Exception as exc:  # noqa: BLE001 - cleanup must never raise
        logger.error(
            "Unexpected error during database session cleanup (%s)", _short_error(exc)
        )
    try:
        await db.invalidate()
    except Exception as exc:  # noqa: BLE001 - the connection is gone either way
        logger.debug("Session invalidate after failed close raised %s", _short_error(exc))


async def release_db_sessions(*sessions: "Session | AsyncSession | None") -> None:
    """End each session's transaction and return its connection to the pool.

    Call this before awaiting anything slow that is not the database (provider
    API calls, S3 requests, a long-lived stream), so no backend sits idle in a
    transaction long enough for Postgres to kill it. Pass every session the
    route took (both dependencies are cached per request; ``require_user``
    reads the caller through the one the route uses, see
    ``auth_module.dependencies.request_db_lane``).

    The sessions stay usable; the next query opens a fresh transaction.
    Closing expunges loaded ORM objects: their loaded attributes remain
    readable, but copy what you need first rather than relying on lazy loads.
    """
    for db in sessions:
        if db is None:
            continue
        if isinstance(db, AsyncSession):
            await aclose_session_safely(db)
        else:
            close_session_safely(db)


async def run_sync_on_session(db: AsyncSession, fn, *args, **kwargs):
    """Run the sync service ``fn(session, *args, **kwargs)`` on the request's
    ``AsyncSession``.

    ``AsyncSession.run_sync`` hands ``fn`` the session's sync facade on the
    same asyncpg connection, so an async request calls a sync-only service
    without a worker thread, a ``SessionLocal()`` and a second connection
    from the sync pool. ``fn`` may commit; the caller's own changes should be
    committed first. When ``fn`` raises, the session is rolled back before
    the exception propagates, so a caller that swallows a best-effort failure
    can keep using ``db``.
    """
    try:
        return await db.run_sync(fn, *args, **kwargs)
    except Exception:
        await db.rollback()
        raise


@contextmanager
def keep_loaded_on_commit(db: Session):
    """Suspend ``expire_on_commit`` on ``db`` while the block runs, so a
    commit inside it keeps the attributes already loaded: reading them
    afterwards needs no refresh SELECT, so no new transaction is opened."""
    previous = db.expire_on_commit
    db.expire_on_commit = False
    try:
        yield db
    finally:
        db.expire_on_commit = previous


def commit_keeping_loaded(db: Session) -> None:
    """Commit ``db`` without expiring its loaded objects
    (:func:`keep_loaded_on_commit`); for a worker thread ahead of a slow
    non-database call."""
    with keep_loaded_on_commit(db):
        db.commit()


def get_db() -> Generator[Session, None, None]:
    """Dependency to get database session"""
    db = SessionLocal()
    try:
        yield db
    finally:
        close_session_safely(db)


async def get_async_db() -> AsyncGenerator[AsyncSession, None]:
    """Async equivalent of get_db. Opt in via:

        from sqlalchemy.ext.asyncio import AsyncSession
        from database import get_async_db

        @router.get(...)
        async def my_handler(db: AsyncSession = Depends(get_async_db)):
            result = await db.execute(select(Model).where(...))
            obj = result.scalar_one_or_none()
    """
    if AsyncSessionLocal is None:
        raise RuntimeError(
            "Async DB engine not initialized — DATABASE_URL is missing or "
            "not a postgresql URL. Sync get_db() still works in that case."
        )
    session = AsyncSessionLocal()
    try:
        yield session
    finally:
        await aclose_session_safely(session)


def init_db() -> None:
    """
    DEPRECATED: Use Alembic migrations instead
    This function should not be used - database schema is managed by Alembic
    """
    raise DeprecationWarning(
        "init_db() is deprecated. Use Alembic migrations to manage database schema. "
        "Run: alembic upgrade head"
    )


def initialize_task_types_and_evaluation_types(db: Session) -> None:
    """Initialize predefined task types and evaluation types in the database"""
    from models import EvaluationType

    # Define task types - only the ones derived from actual data formats
    task_types_data = [
        {
            "id": "qa_reasoning",
            "name": "Question Answering & Reasoning",
            "description": "Legal case analysis, complex reasoning tasks, and legal problem solving",
            "default_template": """
                <View>
                    <Header value="Legal Case Analysis"/>
                    <Text name="case_name" value="$case_name"/>
                    <Text name="area" value="$area" style="color: #666; font-style: italic;"/>
                    <Text name="fall" value="$fall"/>

                    <Header value="Analysis"/>
                    <Choices name="binary_solution" toName="fall" choice="single-radio">
                        <Choice value="Ja"/>
                        <Choice value="Nein"/>
                    </Choices>

                    <Header value="Legal Reasoning"/>
                    <TextArea name="reasoning" toName="fall" placeholder="Provide detailed legal reasoning..." rows="8" required="true"/>
                </View>
            """,
            "supported_metrics": [
                "exact_match",
                "f1",
                "token_f1",
                "bleu",
                "rouge_l",
                "semantic_similarity",
                "answer_relevance",
            ],
            "model_config_schema": {
                "type": "object",
                "properties": {
                    "model_type": {
                        "type": "string",
                        "enum": ["qa", "generative_qa", "reasoning"],
                    },
                    "answer_type": {
                        "type": "string",
                        "enum": [
                            "extractive",
                            "generative",
                            "multiple_choice",
                        ],
                    },
                    "language": {
                        "type": "string",
                        "enum": ["de", "en"],
                        "default": "de",
                    },
                },
                "required": ["model_type", "answer_type"],
            },
        },
        {
            "id": "qa",
            "name": "QA (Question & Answer)",
            "description": "Simple question and answer pairs for annotation",
            "default_template": """
                <View>
                    <Text name="question" value="$Frage"/>
                    <Header value="Answer"/>
                    <TextArea name="answer" toName="question" placeholder="Enter answer..." rows="3" required="true"/>
                </View>
            """,
            "supported_metrics": [
                "exact_match",
                "f1",
                "token_f1",
                "bleu",
                "rouge_l",
                "semantic_similarity",
            ],
            "model_config_schema": {
                "type": "object",
                "properties": {
                    "model_type": {
                        "type": "string",
                        "enum": ["qa", "generative_qa"],
                    },
                    "answer_type": {
                        "type": "string",
                        "enum": ["extractive", "generative"],
                    },
                    "language": {
                        "type": "string",
                        "enum": ["de", "en"],
                        "default": "de",
                    },
                },
                "required": ["model_type", "answer_type"],
            },
        },
        {
            "id": "multiple_choice",
            "name": "Multiple Choice Question",
            "description": "Four-option multiple choice questions for standardized legal assessments",
            "default_template": """
                <View>
                    <Header value="Question"/>
                    <Text name="question" value="$question" style="white-space: pre-wrap; font-size: 16px; margin-bottom: 15px;"/>

                    <Text name="context" value="$context" style="color: #666; font-style: italic; margin-bottom: 10px;"/>

                    <Header value="Choose the correct answer:"/>
                    <Choices name="selected_answer" toName="question" choice="single-radio" required="true">
                        <Choice value="A" style="margin-bottom: 8px;"/>
                        <Choice value="B" style="margin-bottom: 8px;"/>
                        <Choice value="C" style="margin-bottom: 8px;"/>
                        <Choice value="D" style="margin-bottom: 8px;"/>
                    </Choices>

                    <Header value="Answer Options"/>
                    <Text name="choice_a" value="A) $choice_a" style="margin-bottom: 5px;"/>
                    <Text name="choice_b" value="B) $choice_b" style="margin-bottom: 5px;"/>
                    <Text name="choice_c" value="C) $choice_c" style="margin-bottom: 5px;"/>
                    <Text name="choice_d" value="D) $choice_d" style="margin-bottom: 5px;"/>

                    <Header value="Confidence Level"/>
                    <Rating name="confidence" toName="question" maxRating="5" defaultValue="3"/>
                </View>
            """,
            "supported_metrics": [
                "accuracy",
                "exact_match",
                "choice_distribution",
                "confidence_correlation",
            ],
            "model_config_schema": {
                "type": "object",
                "properties": {
                    "model_type": {
                        "type": "string",
                        "enum": ["multiple_choice", "qa"],
                    },
                    "answer_type": {
                        "type": "string",
                        "enum": ["single_choice"],
                        "default": "single_choice",
                    },
                    "language": {
                        "type": "string",
                        "enum": ["de", "en"],
                        "default": "de",
                    },
                },
                "required": ["model_type"],
            },
        },
        {
            "id": "generation",
            "name": "Generation",
            "description": "Long-form text generation tasks for comprehensive legal analysis and document creation",
            "default_template": """
                <View>
                    <Header value="Context Document"/>
                    <Text name="initial_text" value="$initial_text" style="white-space: pre-wrap; max-height: 400px; overflow-y: auto;"/>

                    <Header value="System Prompt"/>
                    <Text name="system_prompt" value="$system_prompt" style="background: #f0f8ff; padding: 10px;"/>

                    <Header value="Instructions"/>
                    <Text name="instruction_prompts" value="$instruction_prompts" style="white-space: pre-wrap;"/>

                    <Header value="Generated Response"/>
                    <TextArea name="generated_answer" toName="initial_text" placeholder="Enter generated response..." rows="12" required="true"/>

                    <Header value="Quality Assessment"/>
                    <Rating name="quality" toName="initial_text" maxRating="5" defaultValue="3"/>
                    <Rating name="relevance" toName="initial_text" maxRating="5" defaultValue="3"/>
                </View>
            """,
            "supported_metrics": [
                "bleu",
                "rouge_l",
                "semantic_similarity",
                "coherence",
                "length_appropriateness",
            ],
            "model_config_schema": {
                "type": "object",
                "properties": {
                    "model_type": {
                        "type": "string",
                        "enum": ["generation", "text_generation"],
                    },
                    "generation_type": {
                        "type": "string",
                        "enum": ["free_form", "structured", "document"],
                        "default": "free_form",
                    },
                    "max_length": {
                        "type": "integer",
                        "minimum": 100,
                        "maximum": 10000,
                        "default": 2000,
                    },
                    "language": {
                        "type": "string",
                        "enum": ["de", "en"],
                        "default": "de",
                    },
                },
                "required": ["model_type"],
            },
        },
    ]

    # Define evaluation types - only for QA task types
    evaluation_types_data = [
        {
            "id": "accuracy",
            "name": "Accuracy",
            "description": "Percentage of correct predictions",
            "category": "classification",
            "higher_is_better": True,
            "value_range": {"min": 0, "max": 1},
            "applicable_project_types": ["multiple_choice"],
        },
        {
            "id": "f1",
            "name": "F1 Score",
            "description": "F1 score (harmonic mean of precision and recall)",
            "category": "generation",
            "higher_is_better": True,
            "value_range": {"min": 0, "max": 1},
            "applicable_project_types": ["qa", "qa_reasoning"],
        },
        # Q&A metrics
        {
            "id": "exact_match",
            "name": "Exact Match",
            "description": "Percentage of predictions that match the ground truth exactly",
            "category": "generation",
            "higher_is_better": True,
            "value_range": {"min": 0, "max": 1},
            "applicable_project_types": ["qa_reasoning", "multiple_choice"],
        },
        {
            "id": "token_f1",
            "name": "Token F1",
            "description": "Token-level F1 score between prediction and ground truth",
            "category": "generation",
            "higher_is_better": True,
            "value_range": {"min": 0, "max": 1},
            "applicable_project_types": ["qa_reasoning"],
        },
        {
            "id": "bleu",
            "name": "BLEU Score",
            "description": "BLEU score for evaluating generated text quality",
            "category": "generation",
            "higher_is_better": True,
            "value_range": {"min": 0, "max": 1},
            "applicable_project_types": ["qa_reasoning", "summarization", "generation"],
        },
        {
            "id": "rouge_l",
            "name": "ROUGE-L",
            "description": "ROUGE-L score based on longest common subsequence",
            "category": "generation",
            "higher_is_better": True,
            "value_range": {"min": 0, "max": 1},
            "applicable_project_types": ["qa_reasoning", "summarization", "generation"],
        },
        {
            "id": "semantic_similarity",
            "name": "Semantic Similarity",
            "description": "Cosine similarity of sentence embeddings of prediction and ground truth",
            "category": "similarity",
            "higher_is_better": True,
            "value_range": {"min": -1, "max": 1},
            "applicable_project_types": ["qa_reasoning", "generation"],
        },
        {
            "id": "answer_relevance",
            "name": "Answer Relevance",
            "description": "Relevance of the answer based on keyword overlap",
            "category": "similarity",
            "higher_is_better": True,
            "value_range": {"min": 0, "max": 1},
            "applicable_project_types": ["qa", "qa_reasoning"],
        },
        {
            "id": "human_eval",
            "name": "Human Evaluation",
            "description": "Human evaluation of LLM responses using Likert scales for correctness, completeness, style, and usability",
            "category": "human_assessment",
            "higher_is_better": True,
            "value_range": {"min": 1, "max": 5},
            "applicable_project_types": ["qa", "qa_reasoning"],
        },
    ]

    # Get the list of current task type IDs we want to keep
    [task_type["id"] for task_type in task_types_data]

    # Remove old task types that are no longer needed
    # ProjectType queries removed - old task system cleanup
    old_project_types = []  # No longer querying ProjectType - removed from system  # noqa: F841

    # Insert/update task types
    for task_type_data in task_types_data:
        # ProjectType system removed - skip task type initialization
        # This functionality has been migrated to project-based architecture
        pass

    # Insert evaluation types
    for eval_type_data in evaluation_types_data:
        existing = (
            db.query(EvaluationType).filter(EvaluationType.id == eval_type_data["id"]).first()
        )
        if not existing:
            eval_type = EvaluationType(**eval_type_data)
            db.add(eval_type)
            print(f"Added evaluation type: {eval_type_data['id']}")
        else:
            # Update existing evaluation type
            # type: ignore[assignment]
            for key, value in eval_type_data.items():
                if key != "id":  # Don't update the ID
                    setattr(existing, key, value)
            print(f"Updated evaluation type: {eval_type_data['id']}")

    db.commit()
    print("Project types and evaluation types initialized successfully!")


def _upsert_llm_model(db: Session, model_data: Dict[str, any]) -> str:
    """Insert or update a single LLM model definition.

    Returns one of: 'inserted', 'updated', 'unchanged'.
    """
    from models import LLMModel as DBLLMModel

    existing = db.query(DBLLMModel).filter(DBLLMModel.id == model_data["id"]).first()
    if existing:
        changed = False
        for field, value in model_data.items():
            if getattr(existing, field) != value:
                setattr(existing, field, value)
                changed = True
        if changed:
            db.add(existing)
            return "updated"
        return "unchanged"
    db.add(DBLLMModel(**model_data))
    return "inserted"


#: Postgres advisory lock key of the LLM model seed (0xBE9E71, next to the
#: startup migration lock 0xBE9E70 in app/core/startup_migrations.py).
#: Arbitrary but stable.
LLM_SEED_LOCK_ID = 0xBE9E71
#: Statement timeout of the seed transaction (waiting for the lock included).
LLM_SEED_LOCK_TIMEOUT_MS = 120_000


def _lock_llm_seed(db: Session) -> None:
    """Serialize the seed across processes for the current transaction.

    Every uvicorn worker (and every replica) runs the seed at startup when
    llm_models.yaml changed. Without a lock two of them both see a model as
    missing, both INSERT it, and the second one dies on ``llm_models_pkey``
    (psycopg2 UniqueViolation). ``pg_advisory_xact_lock`` makes the second
    one wait until the first commits; READ COMMITTED then shows it the rows,
    so it only updates or skips. The lock ends with the transaction (the
    seed's commit), so nothing leaks on errors either. The engine's 15 s
    statement timeout would cancel a waiter behind a slow first seed, so the
    seed transaction gets a longer one. Other databases (sqlite in some
    tests) have no advisory locks and run unlocked.
    """
    from sqlalchemy import text

    bind = db.get_bind()
    if bind.dialect.name != "postgresql":
        return
    db.execute(text(f"SET LOCAL statement_timeout = {LLM_SEED_LOCK_TIMEOUT_MS}"))
    db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": LLM_SEED_LOCK_ID})


def initialize_llm_models(db: Session) -> int:
    """Upsert the LLM model catalog from seeds/llm_models.yaml.

    Returns the number of inserted + updated rows so callers can log a
    one-line summary. Models present in the DB but absent from the YAML
    are flipped to is_active=False (kept for historical evaluation rows).

    Precedence with models a superadmin added through the catalog API
    (``added_via_api``): the seed leaves them alone while the YAML does not
    list their id; once it does, the YAML entry wins and the row becomes an
    ordinary YAML row (flag cleared).

    Safe to run from several processes at once: the whole upsert holds a
    transaction-scoped advisory lock (see :func:`_lock_llm_seed`).
    """
    from models import LLMModel as DBLLMModel
    from seeds.llm_models_loader import load_catalog

    catalog = load_catalog()

    # Before the first read: the existence checks below must see the rows a
    # concurrent seed committed while this one waited.
    _lock_llm_seed(db)

    counts = {"inserted": 0, "updated": 0, "unchanged": 0}
    for position, model in enumerate(catalog.models):
        # Map YAML "constraints" key onto the DB column "parameter_constraints"
        row = dict(model)
        # The catalog's list order is the order users pick models in
        # (models.llm_model_display_order).
        row["display_order"] = position
        if "constraints" in row:
            row["parameter_constraints"] = row.pop("constraints")
        # Every YAML-seeded row is official by definition (incl. the
        # benger_extended overlay). User-registered custom rows never pass
        # through this seeder.
        row["is_official"] = True
        # A YAML entry takes over a row added through the catalog API.
        row["added_via_api"] = False
        result = _upsert_llm_model(db, row)
        counts[result] += 1

    catalog_ids = {m["id"] for m in catalog.models}
    deactivated = 0
    # Sweep only OFFICIAL rows from the YAML: custom (BYOM) models and
    # models added through the catalog API are DB-only and would otherwise
    # be deactivated on every startup/reseed.
    stale = db.query(DBLLMModel).filter(
        ~DBLLMModel.id.in_(catalog_ids),
        DBLLMModel.is_active.is_(True),
        DBLLMModel.is_official.is_(True),
        DBLLMModel.added_via_api.is_(False),
    ).all()
    for model in stale:
        model.is_active = False
        deactivated += 1

    db.commit()

    logger.info(
        "LLM seed v%s: %d models (%d inserted, %d updated, %d unchanged, %d deactivated) from %s",
        catalog.content_hash[:8],
        len(catalog.models),
        counts["inserted"],
        counts["updated"],
        counts["unchanged"],
        deactivated,
        ", ".join(catalog.sources),
    )
    return counts["inserted"] + counts["updated"]
