"""
Database configuration and session management
"""

import os
from typing import Generator

from dotenv import load_dotenv
from sqlalchemy import create_engine
from sqlalchemy.ext.declarative import DeclarativeMeta, declarative_base
from sqlalchemy.orm import Session, sessionmaker

load_dotenv()

# Database URL from environment variable
# Support both DATABASE_URI (production) and DATABASE_URL (legacy) for compatibility
DATABASE_URL = os.getenv("DATABASE_URI") or os.getenv("DATABASE_URL")
if not DATABASE_URL:
    # Build from individual PostgreSQL environment variables
    pg_user = os.getenv("POSTGRES_USER", "postgres")
    pg_password = os.getenv("POSTGRES_PASSWORD", "changeme")
    pg_host = os.getenv("POSTGRES_HOST", "db")
    pg_port = os.getenv("POSTGRES_PORT", "5432")
    pg_db = os.getenv("POSTGRES_DB", "postgres")
    DATABASE_URL = f"postgresql://{pg_user}:{pg_password}@{pg_host}:{pg_port}/{pg_db}"

def _env_int(name: str, default: int) -> int:
    """Non-negative integer setting from the environment (for the timeouts
    below, milliseconds, ``0`` disables them)."""
    try:
        return max(int(os.getenv(name, default)), 0)
    except (TypeError, ValueError):
        return default


# How long opening a connection may take before it fails (libpq
# connect_timeout, whole seconds, at least 1). The former 10 s kept a task
# waiting on an unreachable database; 3 s matches the API's
# DB_CONNECT_TIMEOUT (services/api/database.py).
CONNECT_TIMEOUT_SECONDS = max(_env_int("WORKER_DB_CONNECT_TIMEOUT", 3), 1)


# Postgres-side session settings for every worker connection.
#
# application_name: tells the worker lane apart in pg_stat_activity, next to
#   the API's "benger-api" / "benger-api-async".
# idle_in_transaction_session_timeout (30 min): Postgres ends a backend that
#   sits in an open transaction without running a statement for this long, so
#   a stuck task can no longer hold AccessShareLocks that block a migration
#   indefinitely (the 2026-10-15 "ALTER users never gets its lock" incident).
#   The platform LLM paths (evaluation cells, generation) now end their read
#   transaction before the provider call and write in a short transaction
#   afterwards. The extended worker tasks (bewertungsbogen, flashcard,
#   synthetic, falloesung) still hold a transaction across provider calls
#   whose SDK timeout is 600 s with retries, so a 10 minute limit could kill
#   a live grading; 30 minutes stays above that and still frees a stuck
#   session long before the next deploy window. A session idle longer than
#   this loses its connection and fails at its next statement. Override with
#   WORKER_IDLE_IN_TX_TIMEOUT_MS (0 disables it).
# lock_timeout (30 s): a worker statement waiting for a lock fails instead of
#   queueing indefinitely (and queueing everybody behind it).
# statement_timeout is deliberately not set: bulk exports, project deletes and
#   the summary aggregation run single statements whose duration grows with
#   project size, and no bound has been measured that is safe for all of them.
WORKER_APPLICATION_NAME = "benger-workers"
IDLE_IN_TX_TIMEOUT_MS = _env_int("WORKER_IDLE_IN_TX_TIMEOUT_MS", 30 * 60 * 1000)
LOCK_TIMEOUT_MS = _env_int("WORKER_LOCK_TIMEOUT_MS", 30 * 1000)

# TCP keepalives prevent K8s/NAT from dropping idle connections during
# long-running LLM generation (thinking models can take 2-4+ minutes).
connect_args = {
    "keepalives": 1,              # Enable TCP keepalives
    "keepalives_idle": 30,        # Send keepalive after 30s idle
    "keepalives_interval": 10,    # Retry every 10s
    "keepalives_count": 3,        # Give up after 3 missed
    "connect_timeout": CONNECT_TIMEOUT_SECONDS,
    "application_name": WORKER_APPLICATION_NAME,
    "options": (
        f"-c idle_in_transaction_session_timeout={IDLE_IN_TX_TIMEOUT_MS} "
        f"-c lock_timeout={LOCK_TIMEOUT_MS}"
    ),
}

# Pool per worker PROCESS (every Celery fork has its own). A fork runs one
# task at a time, so it keeps WORKER_DB_POOL_SIZE (2) connections open between
# tasks; WORKER_DB_MAX_OVERFLOW (6) lets the immediate grading reach 8 at
# once, one per config-job thread (_run_immediate_jobs_in_threads runs up to
# 8), and closes them again afterwards. Keeping 5 open per fork made the ~24
# forks of a rollout hold 120 idle connections; see the connection budget in
# services/api/database.py.
POOL_SIZE = _env_int("WORKER_DB_POOL_SIZE", 2)
MAX_OVERFLOW = _env_int("WORKER_DB_MAX_OVERFLOW", 6)

engine = create_engine(
    DATABASE_URL,
    pool_pre_ping=True,       # Verify connection is alive before using it
    pool_recycle=1800,         # Recycle connections older than 30 min
    pool_size=POOL_SIZE,
    max_overflow=MAX_OVERFLOW,
    connect_args=connect_args,
)

# Create session factory
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

# Create base class for models
Base: DeclarativeMeta = declarative_base()


def get_db() -> Generator[Session, None, None]:
    """Dependency to get database session"""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def init_db() -> None:
    """Initialize database tables"""
    from models import Base

    Base.metadata.create_all(bind=engine)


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
    ]

    # Define evaluation types - only for QA task types
    evaluation_types_data = [
        {
            "id": "f1",
            "name": "F1 Score",
            "description": "F1 score (harmonic mean of precision and recall)",
            "category": "generation",
            "higher_is_better": True,
            "value_range": {"min": 0, "max": 1},
            "applicable_task_types": ["qa", "qa_reasoning"],
        },
        # Q&A metrics
        {
            "id": "exact_match",
            "name": "Exact Match",
            "description": "Percentage of predictions that match the ground truth exactly",
            "category": "generation",
            "higher_is_better": True,
            "value_range": {"min": 0, "max": 1},
            "applicable_task_types": ["qa_reasoning"],
        },
        {
            "id": "token_f1",
            "name": "Token F1",
            "description": "Token-level F1 score between prediction and ground truth",
            "category": "generation",
            "higher_is_better": True,
            "value_range": {"min": 0, "max": 1},
            "applicable_task_types": ["qa_reasoning"],
        },
        {
            "id": "bleu",
            "name": "BLEU Score",
            "description": "BLEU score for evaluating generated text quality",
            "category": "generation",
            "higher_is_better": True,
            "value_range": {"min": 0, "max": 1},
            "applicable_task_types": ["qa_reasoning", "summarization"],
        },
        {
            "id": "rouge_l",
            "name": "ROUGE-L",
            "description": "ROUGE-L score based on longest common subsequence",
            "category": "generation",
            "higher_is_better": True,
            "value_range": {"min": 0, "max": 1},
            "applicable_task_types": ["qa_reasoning", "summarization"],
        },
        {
            "id": "semantic_similarity",
            "name": "Semantic Similarity",
            "description": "Semantic similarity between prediction and ground truth",
            "category": "similarity",
            "higher_is_better": True,
            "value_range": {"min": 0, "max": 1},
            "applicable_task_types": ["qa_reasoning"],
        },
        {
            "id": "answer_relevance",
            "name": "Answer Relevance",
            "description": "Relevance of the answer based on keyword overlap",
            "category": "similarity",
            "higher_is_better": True,
            "value_range": {"min": 0, "max": 1},
            "applicable_task_types": ["qa", "qa_reasoning"],
        },
    ]

    # Get the list of current task type IDs we want to keep
    # [template_type["id"] for template_type in task_types_data]  # COMMENTED: undefined name

    # Remove old task types that are no longer needed
    # TaskType queries removed - old task system cleanup
    # Old task types removed - cleanup not needed

    # Insert/update task types
    for task_type_data in task_types_data:
        # TaskType queries removed - old task system cleanup
        # Note: Old task type creation logic removed
        print(f"Processing task type: {task_type_data['id']}")

    # Insert evaluation types
    for eval_type_data in evaluation_types_data:
        # Check if evaluation type already exists
        existing_eval = (
            db.query(EvaluationType).filter(EvaluationType.id == eval_type_data["id"]).first()
        )
        if not existing_eval:
            eval_type = EvaluationType(**eval_type_data)
            db.add(eval_type)
            print(f"Added evaluation type: {eval_type_data['id']}")
        else:
            # Update existing evaluation type
            for key, value in eval_type_data.items():
                if key != "id":  # Don't update the ID
                    setattr(existing_eval, key, value)
            print(f"Updated evaluation type: {eval_type_data['id']}")

    db.commit()
    print("Task types and evaluation types initialized successfully!")
