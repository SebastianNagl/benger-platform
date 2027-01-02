"""Database fixtures for BenGER API tests.

Uses the test PostgreSQL container (port 5433 local, test-db in Docker) with
per-test transaction rollback for isolation. Each test runs inside a SAVEPOINT
so session.commit() works normally, but the outer transaction is rolled back
after the test — no data leaks between tests.

Requires: `make test-start` to have the test PostgreSQL container running.
"""

import os
import re
from typing import AsyncGenerator, Generator, List

import pytest
import pytest_asyncio
from fastapi.testclient import TestClient
from httpx import AsyncClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from database import Base, get_db
from main import app
from models import EvaluationType, User

# Module-level engine — reused across all tests for connection pooling
_engine = None
_SessionFactory = None


def _get_engine():
    global _engine, _SessionFactory
    if _engine is None:
        db_url = os.environ["DATABASE_URL"]
        _engine = create_engine(db_url, pool_pre_ping=True, pool_size=5, max_overflow=10)
        _SessionFactory = sessionmaker(autocommit=False, autoflush=False, bind=_engine)
    return _engine, _SessionFactory


def _run_migration(conn, name: str) -> None:
    """Run the ``upgrade()`` of an idempotent alembic revision on ``conn``."""
    import importlib.util

    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    path = os.path.join(os.path.dirname(__file__), "..", "..", "alembic", "versions", f"{name}.py")
    spec = importlib.util.spec_from_file_location(f"_fixture_mig_{name}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    with Operations.context(MigrationContext.configure(conn)):
        module.upgrade()


def _missing_columns(conn, metadata) -> List[str]:
    """``table.column`` of every column ``metadata`` declares on a table the
    database already has, but which that table lacks."""
    from sqlalchemy import text

    existing: dict = {}
    for table, column in conn.execute(
        text(
            "SELECT table_name, column_name FROM information_schema.columns "
            "WHERE table_schema = current_schema()"
        )
    ):
        existing.setdefault(table, set()).add(column)
    return [
        f"{table.name}.{column.name}"
        for table in metadata.sorted_tables
        if table.name in existing
        for column in table.columns
        if column.name not in existing[table.name]
    ]


def _recreate_database(engine, missing: List[str]) -> None:
    """Drop and recreate the database ``engine`` points at, empty, because it
    lacks the ``missing`` columns.

    Only a per-worker ``<name>_gwN`` database, which conftest.py creates for
    one pytest-xdist worker and nothing else uses, is dropped. Any other
    database, such as the shared ``test_benger`` the local test stack
    migrates and runs on, or the dev database a bare ``pytest`` in the API
    container points at, ends the session with the missing columns and is
    left as it is.

    Dropping the database rather than its schema: ``DROP SCHEMA ... CASCADE``
    locks every object in one transaction, and a few xdist workers doing it
    at once run the server out of lock table space."""
    import psycopg2
    from psycopg2 import sql

    url = engine.url
    if not re.search(r"_gw\d+$", url.database or ""):
        pytest.exit(
            f"Database {url.database!r} lacks the columns {', '.join(missing)}. "
            "Only a per-worker <name>_gwN database is recreated; restart the local "
            "test stack (make test-stop && make test-start) so its migrations run.",
            returncode=1,
        )
    engine.dispose()
    admin = psycopg2.connect(
        host=url.host,
        port=url.port or 5432,
        user=url.username,
        password=url.password,
        dbname="postgres",
    )
    admin.autocommit = True
    try:
        with admin.cursor() as cur:
            name = sql.Identifier(url.database)
            cur.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(name))
            cur.execute(sql.SQL("CREATE DATABASE {}").format(name))
    finally:
        admin.close()


@pytest.fixture(scope="session", autouse=True)
def _create_tables():
    """Create all tables once at session start."""
    engine, _ = _get_engine()
    try:
        # The test databases outlive a run (one per xdist worker on the
        # long-lived test Postgres), and create_all never adds a column to a
        # table that already exists. A database built before a model gained a
        # column would fail every test that touches it, so recreate the database
        # empty when any declared column is missing.
        with engine.connect() as conn:
            missing = _missing_columns(conn, Base.metadata)
        if missing:
            _recreate_database(engine, missing)
        Base.metadata.create_all(bind=engine)
        # `create_all` skips tables that already exist, which means partial
        # indexes added to existing tables (e.g. the singleton-human-run
        # unique index from migration 037) won't be created on a test DB
        # that was bootstrapped before the model picked them up. Force them
        # with an explicit CREATE INDEX IF NOT EXISTS so ON CONFLICT against
        # them resolves correctly even on long-lived test DB containers.
        from sqlalchemy import text
        with engine.begin() as conn:
            conn.execute(
                text(
                    "CREATE UNIQUE INDEX IF NOT EXISTS "
                    "uq_human_eval_run_per_project_metric "
                    "ON evaluation_runs (project_id, model_id) "
                    "WHERE model_id = 'human' "
                    "AND (eval_metadata ->> 'evaluation_type') = 'korrektur_falloesung'"
                )
            )
            # Migration 061: the korrektur_custom sibling of the index above.
            conn.execute(
                text(
                    "CREATE UNIQUE INDEX IF NOT EXISTS "
                    "uq_human_eval_run_per_project_metric_custom "
                    "ON evaluation_runs (project_id, model_id) "
                    "WHERE model_id = 'human' "
                    "AND (eval_metadata ->> 'evaluation_type') = 'korrektur_custom'"
                )
            )
            # Migration 122: the korrektur_feedback sibling (French barème /20).
            conn.execute(
                text(
                    "CREATE UNIQUE INDEX IF NOT EXISTS "
                    "uq_human_eval_run_per_project_metric_feedback "
                    "ON evaluation_runs (project_id, model_id) "
                    "WHERE model_id = 'human' "
                    "AND (eval_metadata ->> 'evaluation_type') = 'korrektur_feedback'"
                )
            )
            # Migration 177: the korrektur_frei sibling (free Notenpunkte grade).
            conn.execute(
                text(
                    "CREATE UNIQUE INDEX IF NOT EXISTS "
                    "uq_human_eval_run_per_project_metric_frei "
                    "ON evaluation_runs (project_id, model_id) "
                    "WHERE model_id = 'human' "
                    "AND (eval_metadata ->> 'evaluation_type') = 'korrektur_frei'"
                )
            )
            # Migration 158: the korrektur_peer sibling (peer review).
            conn.execute(
                text(
                    "CREATE UNIQUE INDEX IF NOT EXISTS "
                    "uq_human_eval_run_per_project_metric_peer "
                    "ON evaluation_runs (project_id, model_id) "
                    "WHERE model_id = 'human' "
                    "AND (eval_metadata ->> 'evaluation_type') = 'korrektur_peer'"
                )
            )
            # Migration 064: one active annotation per (task, user). Declared on
            # the Annotation model, but force it in idempotently too so a
            # long-lived test DB bootstrapped before it landed still gets the
            # backstop the IntegrityError path depends on.
            conn.execute(
                text(
                    "CREATE UNIQUE INDEX IF NOT EXISTS "
                    "uq_annotations_active_task_user "
                    "ON annotations (task_id, completed_by) "
                    "WHERE was_cancelled = false"
                )
            )
            conn.execute(
                text(
                    "ALTER TABLE task_evaluations "
                    "ADD COLUMN IF NOT EXISTS created_by varchar "
                    "REFERENCES users(id) ON DELETE SET NULL"
                )
            )
            # Migration 049: the per-grader unique cell index. The TaskEvaluation
            # model declares NO __table_args__ for it (it lives only in alembic),
            # so create_all() never builds it — a fresh test DB has no index at
            # all, and whether one appears depends on ambient migration-test
            # state, which made test_student_sharing's two-grader seed
            # (AI created_by=NULL + human created_by=grader on one cell) flake on
            # a uq_task_evaluations_cell dup-key. Force the correct per-grader
            # shape (created_by in the key) so the two rows are always distinct,
            # matching what the workers integration conftest already does.
            conn.execute(
                text(
                    "CREATE UNIQUE INDEX IF NOT EXISTS uq_task_evaluations_cell "
                    "ON task_evaluations ("
                    "evaluation_id, judge_run_id, "
                    "COALESCE(generation_id, '00000000-0000-0000-0000-000000000000'), "
                    "COALESCE(annotation_id, '00000000-0000-0000-0000-000000000000'), "
                    "field_name, "
                    "COALESCE(created_by, '00000000-0000-0000-0000-000000000000')) "
                    "WHERE evaluation_id IS NOT NULL"
                )
            )
            # Migration 045: research-data consent timestamp on users. Same
            # `create_all`-skips-existing-tables drift as the line above.
            conn.execute(
                text(
                    "ALTER TABLE users "
                    "ADD COLUMN IF NOT EXISTS research_data_consent_accepted_at "
                    "TIMESTAMP WITH TIME ZONE"
                )
            )
            # Migration 092: projects.icon (emoji). Same drift guard.
            conn.execute(
                text("ALTER TABLE projects ADD COLUMN IF NOT EXISTS icon VARCHAR(16)")
            )
            # Migration 093: soft delete. Same drift guard.
            conn.execute(
                text(
                    "ALTER TABLE projects "
                    "ADD COLUMN IF NOT EXISTS deleted_at TIMESTAMP WITH TIME ZONE"
                )
            )
            conn.execute(
                text("ALTER TABLE projects ADD COLUMN IF NOT EXISTS deleted_by VARCHAR")
            )
            # Migration 063: pause/resume/retry lifecycle columns on
            # response_generations. Same create_all-skips-existing-tables
            # drift — a long-lived test DB bootstrapped before these landed
            # won't have them, so the generation router's success paths would
            # 500 on the missing columns. Force them in idempotently.
            conn.execute(
                text(
                    "ALTER TABLE response_generations "
                    "ADD COLUMN IF NOT EXISTS paused_at TIMESTAMP WITH TIME ZONE"
                )
            )
            conn.execute(
                text(
                    "ALTER TABLE response_generations "
                    "ADD COLUMN IF NOT EXISTS resumed_at TIMESTAMP WITH TIME ZONE"
                )
            )
            conn.execute(
                text(
                    "ALTER TABLE response_generations "
                    "ADD COLUMN IF NOT EXISTS retry_count INTEGER NOT NULL DEFAULT 0"
                )
            )
            # dispatch_epoch: bumped per re-dispatch so resume/retry get fresh,
            # un-revoked deterministic task ids ({gen}:{run}:{epoch}).
            conn.execute(
                text(
                    "ALTER TABLE response_generations "
                    "ADD COLUMN IF NOT EXISTS dispatch_epoch INTEGER NOT NULL DEFAULT 0"
                )
            )
            # Migration 080 (BYOM): visibility/endpoint columns on llm_models.
            # Same create_all-skips-existing-tables drift as above — the two
            # new tables (model_organizations, custom_model_credentials) are
            # created by create_all, but a long-lived test DB won't have the
            # new llm_models columns without these idempotent ALTERs.
            for ddl in (
                "ALTER TABLE llm_models ADD COLUMN IF NOT EXISTS "
                "is_official BOOLEAN NOT NULL DEFAULT false",
                "ALTER TABLE llm_models ADD COLUMN IF NOT EXISTS "
                "created_by VARCHAR REFERENCES users(id) ON DELETE SET NULL",
                "ALTER TABLE llm_models ADD COLUMN IF NOT EXISTS "
                "is_private BOOLEAN NOT NULL DEFAULT false",
                "ALTER TABLE llm_models ADD COLUMN IF NOT EXISTS "
                "is_public BOOLEAN NOT NULL DEFAULT false",
                "ALTER TABLE llm_models ADD COLUMN IF NOT EXISTS "
                "base_url VARCHAR(500)",
                "ALTER TABLE llm_models ADD COLUMN IF NOT EXISTS "
                "endpoint_model_name VARCHAR(255)",
                "ALTER TABLE llm_models ADD COLUMN IF NOT EXISTS "
                "requires_api_key BOOLEAN NOT NULL DEFAULT true",
                # Migration 179: catalog rows added through the admin API.
                "ALTER TABLE llm_models ADD COLUMN IF NOT EXISTS "
                "added_via_api BOOLEAN NOT NULL DEFAULT false",
            ):
                conn.execute(text(ddl))
            # Mirror migration 080's backfill: pre-existing catalog rows are
            # official. Custom rows always carry a base_url, so this is a
            # no-op for them (and for already-backfilled DBs).
            conn.execute(
                text(
                    "UPDATE llm_models SET is_official = true WHERE base_url IS NULL"
                )
            )
            # Migration 096: cloud-import source connection on import_jobs.
            # Same create_all-skips-existing-tables drift — the new
            # org_storage_connections table is created by create_all above,
            # but a long-lived test DB won't have the new import_jobs column.
            conn.execute(
                text(
                    "ALTER TABLE import_jobs "
                    "ADD COLUMN IF NOT EXISTS source_connection_id VARCHAR "
                    "REFERENCES org_storage_connections(id) ON DELETE SET NULL"
                )
            )
            # Migrations 104, 155, 156 and 158: the evaluation_received_*,
            # evaluation_released, submission_returned and
            # peer_feedback_received notification types. create_all never alters an existing enum, so a
            # long-lived test DB bootstrapped before they landed rejects
            # every such notice (InvalidTextRepresentation). ADD VALUE IF
            # NOT EXISTS is idempotent; PostgreSQL only forbids USING the new
            # label in the same transaction, and nothing here does.
            for _label in (
                "evaluation_received_human",
                "evaluation_received_immediate",
                "evaluation_received_batch",
                # Migration 155.
                "evaluation_released",
                # Migration 156.
                "submission_returned",
                # Migration 158.
                "peer_feedback_received",
            ):
                conn.execute(
                    text(
                        "ALTER TYPE notificationtype "
                        f"ADD VALUE IF NOT EXISTS '{_label}'"
                    )
                )
            # Migrations 105/106 (LMS self-service). Same create_all drift:
            # the two new tables (lti_resource_link_users, lti_admin_events)
            # come from create_all, the new columns on existing tables do
            # not. A column added here brings its CHECK along (a skipped
            # ADD COLUMN IF NOT EXISTS skips its constraints too).
            for ddl in (
                "ALTER TABLE lti_platform_registrations ADD COLUMN IF NOT EXISTS "
                "tool_host VARCHAR(16) NOT NULL DEFAULT 'student_locked' "
                "CONSTRAINT ck_lti_platform_registrations_tool_host "
                "CHECK (tool_host IN ('student_locked', 'main'))",
                "ALTER TABLE lti_registration_invites ADD COLUMN IF NOT EXISTS "
                "tool_host VARCHAR(16) NOT NULL DEFAULT 'student_locked' "
                "CONSTRAINT ck_lti_registration_invites_tool_host "
                "CHECK (tool_host IN ('student_locked', 'main'))",
                "ALTER TABLE lti_user_links ADD COLUMN IF NOT EXISTS "
                "research_consent_at TIMESTAMP WITH TIME ZONE",
                # Migration 197: share links without a password.
                "ALTER TABLE project_share_links ADD COLUMN IF NOT EXISTS "
                "password_required BOOLEAN NOT NULL DEFAULT FALSE",
                "ALTER TABLE project_share_links ALTER COLUMN password_hash "
                "DROP NOT NULL",
                # Migration 198: an optional label on share links.
                "ALTER TABLE project_share_links ADD COLUMN IF NOT EXISTS "
                "label VARCHAR(200)",
                "ALTER TABLE lti_user_links ADD COLUMN IF NOT EXISTS "
                "link_method VARCHAR(16) CONSTRAINT ck_lti_user_links_link_method "
                "CHECK (link_method IN "
                "('provisioned', 'login_proof', 'email_proof', 'legacy_email'))",
                "ALTER TABLE lti_user_links ADD COLUMN IF NOT EXISTS "
                "unlinked_at TIMESTAMP WITH TIME ZONE",
                "ALTER TABLE lti_resource_links ADD COLUMN IF NOT EXISTS "
                "ai_lineitem_url TEXT",
                "ALTER TABLE lti_resource_links ADD COLUMN IF NOT EXISTS "
                "ai_lineitem_status VARCHAR(16) "
                "CONSTRAINT ck_lti_resource_links_ai_lineitem_status "
                "CHECK (ai_lineitem_status IN "
                "('ready', 'unavailable', 'error', 'deleted'))",
                "ALTER TABLE lti_resource_links ADD COLUMN IF NOT EXISTS "
                "ai_lineitem_error TEXT",
                "ALTER TABLE lti_grade_syncs ADD COLUMN IF NOT EXISTS "
                "kind VARCHAR(16) NOT NULL DEFAULT 'final' "
                "CONSTRAINT ck_lti_grade_syncs_kind CHECK (kind IN ('final', 'ai'))",
                "ALTER TABLE lti_grade_syncs ADD COLUMN IF NOT EXISTS "
                "last_synced_source VARCHAR(16)",
                "ALTER TABLE lti_grade_syncs ADD COLUMN IF NOT EXISTS "
                "last_checked_at TIMESTAMP WITH TIME ZONE",
                "ALTER TABLE lti_grade_syncs ADD COLUMN IF NOT EXISTS "
                "claimed_at TIMESTAMP WITH TIME ZONE",
                "ALTER TABLE lti_grade_syncs ADD COLUMN IF NOT EXISTS "
                "attempt_at TIMESTAMP WITH TIME ZONE",
                "ALTER TABLE lti_grade_syncs ADD COLUMN IF NOT EXISTS "
                "attempt_hash TEXT",
                "ALTER TABLE project_organizations ADD COLUMN IF NOT EXISTS "
                "attached_via VARCHAR(16) NOT NULL DEFAULT 'manual' "
                "CONSTRAINT ck_project_organizations_attached_via "
                "CHECK (attached_via IN ('manual', 'lti'))",
                "ALTER TABLE users ADD COLUMN IF NOT EXISTS "
                "anonymized_at TIMESTAMP WITH TIME ZONE",
                "CREATE INDEX IF NOT EXISTS ix_users_email_lower "
                "ON users (lower(email))",
                "ALTER TABLE users ADD COLUMN IF NOT EXISTS "
                "lms_provisioned_at TIMESTAMP WITH TIME ZONE",
                "ALTER TABLE users ADD COLUMN IF NOT EXISTS "
                "lms_origin_org_id VARCHAR CONSTRAINT fk_users_lms_origin_org_id "
                "REFERENCES organizations(id) ON DELETE SET NULL",
                "CREATE INDEX IF NOT EXISTS ix_users_lms_origin_org_id "
                "ON users (lms_origin_org_id)",
                "ALTER TABLE task_evaluations ADD COLUMN IF NOT EXISTS "
                "updated_at TIMESTAMP WITH TIME ZONE",
                "ALTER TABLE lti_admin_events ADD COLUMN IF NOT EXISTS "
                "group_id VARCHAR REFERENCES organization_groups(id) "
                "ON DELETE SET NULL",
                "CREATE INDEX IF NOT EXISTS ix_lti_admin_events_group_id "
                "ON lti_admin_events (group_id)",
            ):
                conn.execute(text(ddl))
            # Migration 105 keeps the name uq_lti_grade_sync but adds kind to
            # it (one row per LMS column): swap an old two-column constraint.
            conn.execute(
                text(
                    """
                    DO $$
                    BEGIN
                      IF EXISTS (
                        SELECT 1 FROM pg_constraint
                        WHERE conrelid = 'lti_grade_syncs'::regclass
                          AND conname = 'uq_lti_grade_sync'
                          AND cardinality(conkey) = 2
                      ) THEN
                        ALTER TABLE lti_grade_syncs
                          DROP CONSTRAINT uq_lti_grade_sync;
                      END IF;
                      IF NOT EXISTS (
                        SELECT 1 FROM pg_constraint
                        WHERE conrelid = 'lti_grade_syncs'::regclass
                          AND conname = 'uq_lti_grade_sync'
                      ) THEN
                        ALTER TABLE lti_grade_syncs
                          ADD CONSTRAINT uq_lti_grade_sync
                          UNIQUE (resource_link_id, user_id, kind);
                      END IF;
                    END $$;
                    """
                )
            )
            # Migration 112: task-bound and collection LTI links. Same
            # create_all drift on a long-lived test DB (lti_task_lineitems is
            # a new table, so create_all adds it).
            for ddl in (
                "ALTER TABLE lti_resource_links ADD COLUMN IF NOT EXISTS "
                "task_id VARCHAR REFERENCES tasks(id) ON DELETE SET NULL",
                "CREATE INDEX IF NOT EXISTS ix_lti_resource_links_task "
                "ON lti_resource_links (task_id)",
                "ALTER TABLE lti_resource_links ADD COLUMN IF NOT EXISTS "
                "grade_scope VARCHAR(16) NOT NULL DEFAULT 'exam' "
                "CONSTRAINT ck_lti_resource_links_grade_scope "
                "CHECK (grade_scope IN ('exam', 'task', 'collection'))",
                "ALTER TABLE lti_grade_syncs ADD COLUMN IF NOT EXISTS "
                "task_id VARCHAR REFERENCES tasks(id) ON DELETE CASCADE",
                "CREATE INDEX IF NOT EXISTS ix_lti_grade_syncs_task "
                "ON lti_grade_syncs (task_id)",
            ):
                conn.execute(text(ddl))
            # Migration 112 widens uq_lti_grade_sync to (link, user, kind,
            # task) with NULLS NOT DISTINCT.
            conn.execute(
                text(
                    """
                    DO $$
                    BEGIN
                      IF EXISTS (
                        SELECT 1 FROM pg_constraint
                        WHERE conrelid = 'lti_grade_syncs'::regclass
                          AND conname = 'uq_lti_grade_sync'
                          AND cardinality(conkey) <> 4
                      ) THEN
                        ALTER TABLE lti_grade_syncs
                          DROP CONSTRAINT uq_lti_grade_sync;
                      END IF;
                      IF NOT EXISTS (
                        SELECT 1 FROM pg_constraint
                        WHERE conrelid = 'lti_grade_syncs'::regclass
                          AND conname = 'uq_lti_grade_sync'
                      ) THEN
                        ALTER TABLE lti_grade_syncs
                          ADD CONSTRAINT uq_lti_grade_sync
                          UNIQUE NULLS NOT DISTINCT
                          (resource_link_id, user_id, kind, task_id);
                      END IF;
                    END $$;
                    """
                )
            )
            # Migration 108 drops project_members. create_all never drops a
            # table the models no longer declare, so a long-lived test DB
            # would keep it (and its FKs to users/projects) forever.
            conn.execute(text("DROP TABLE IF EXISTS project_members"))
            # Migration 109: Safe Exam Browser settings on projects. Same
            # create_all drift; every Project select names both columns.
            conn.execute(
                text(
                    "ALTER TABLE projects ADD COLUMN IF NOT EXISTS "
                    "seb_required BOOLEAN NOT NULL DEFAULT false"
                )
            )
            conn.execute(text("ALTER TABLE projects ADD COLUMN IF NOT EXISTS seb_config JSONB"))
            # Migration 111: group roles. Same create_all drift; every group
            # membership / invitation / import-job select names the new
            # columns. Test rows are throwaway, so no backfill: the default
            # only fills existing rows and is dropped again, as in prod.
            conn.execute(
                text(
                    "ALTER TABLE organization_group_memberships ADD COLUMN IF NOT EXISTS "
                    "role organizationrole NOT NULL DEFAULT 'ANNOTATOR'"
                )
            )
            conn.execute(
                text("ALTER TABLE organization_group_memberships ALTER COLUMN role DROP DEFAULT")
            )
            conn.execute(
                text(
                    "ALTER TABLE organization_group_memberships "
                    "DROP COLUMN IF EXISTS is_group_admin"
                )
            )
            conn.execute(
                text("ALTER TABLE invitations ADD COLUMN IF NOT EXISTS group_role organizationrole")
            )
            conn.execute(
                text("ALTER TABLE invitations DROP COLUMN IF EXISTS invited_as_group_admin")
            )
            conn.execute(
                text(
                    "ALTER TABLE import_jobs ADD COLUMN IF NOT EXISTS "
                    "organization_group_id VARCHAR"
                )
            )
            # Migration 115: per-group "who pays" override (nullable).
            conn.execute(
                text(
                    "ALTER TABLE organization_groups ADD COLUMN IF NOT EXISTS "
                    "require_private_keys BOOLEAN"
                )
            )
            # Migration 120: per-group jurisdiction override (nullable).
            conn.execute(
                text(
                    "ALTER TABLE organization_groups ADD COLUMN IF NOT EXISTS "
                    "jurisdiction VARCHAR(8)"
                )
            )
            # Migration 130: where an imported task came from (nullable).
            conn.execute(
                text(
                    "ALTER TABLE tasks ADD COLUMN IF NOT EXISTS "
                    "source_task_id VARCHAR"
                )
            )
            # Migration 132: refresh token rotation (family, rotated_at).
            conn.execute(
                text(
                    "ALTER TABLE refresh_tokens "
                    "ADD COLUMN IF NOT EXISTS family_id VARCHAR, "
                    "ADD COLUMN IF NOT EXISTS rotated_at TIMESTAMP WITH TIME ZONE"
                )
            )
            conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS ix_refresh_tokens_family_id "
                    "ON refresh_tokens (family_id)"
                )
            )
            # Migration 138: the task_evaluation_metric_keys mirror. create_all
            # builds the table and (metadata listener) its triggers; rows of a
            # long-lived database that predate the triggers are filled here.
            from models import backfill_task_evaluation_metric_keys

            backfill_task_evaluation_metric_keys(conn)
            # Migration 140: the generation tables' cascading foreign keys
            # (create_all never adds a key to an existing table). Its upgrade
            # is idempotent and removes orphans first, so run it as is.
            _run_migration(conn, "140_generation_cascades_and_purge_jobs")
            # Migration 141: projects.is_wizard_draft (create_all never adds
            # a column to an existing table); guarded, so a no-op otherwise.
            _run_migration(conn, "141_project_wizard_drafts")
            # Migration 142: variant designs (table, the derived task columns,
            # their trigger, unique cell index and design key); guarded.
            _run_migration(conn, "142_variant_designs")
            # Migration 143: the generation request record and format-retry
            # columns (create_all never adds a column to an existing table);
            # guarded, so a no-op otherwise.
            _run_migration(conn, "143_generation_request_record")
            # Migration 147: import provenance columns on import_jobs
            # (create_all never adds a column to an existing table);
            # guarded, so a no-op otherwise.
            _run_migration(conn, "147_import_provenance")
            # Migration 148: analysis lookup tables and
            # analysis_runs.resolved_inputs; guarded, so a no-op otherwise.
            _run_migration(conn, "148_analysis_lookup_tables")
            # Migration 149: analysis_runs.codes (the coding tables come from
            # create_all); guarded, so a no-op otherwise.
            _run_migration(conn, "149_coding_projects_and_code_validations")
            # Migration 153: the server default of projects.is_published, a
            # column the model no longer maps, so without it every project
            # insert on a long-lived test DB violates NOT NULL; guarded.
            _run_migration(conn, "153_project_is_published_server_default")
            # Migration 154: korrektur_comments.highlight_field; guarded.
            _run_migration(conn, "154_korrektur_comment_highlight_field")
            # Migration 156: the annotations.withdrawn_* columns and their
            # users FK; guarded, and its enum step is skipped because the
            # label loop above already added submission_returned.
            _run_migration(conn, "156_annotation_withdrawal")
            # Migration 167 drops twelve tables no code writes. create_all
            # never drops a table the models no longer declare, so a
            # long-lived test DB would keep them; children before parents.
            for table in (
                "template_versions",
                "template_sharing",
                "template_ratings",
                "task_templates",
                "template_categories",
                "tags",
                "human_evaluation_mappings",
                "human_evaluation_dimensions",
                "default_config_history",
                "default_evaluation_configs",
                "data_imports",
                "data_exports",
            ):
                conn.execute(text(f"DROP TABLE IF EXISTS {table}"))
            # Migration 169: the person columns of grading_review_events, its
            # trigger and CHECK (create_all never adds a column to an
            # existing table); guarded, so a no-op otherwise.
            _run_migration(conn, "169_grading_review_event_people")
            # Migrations 173 and 188 drop projects.is_published,
            # post_annotation_responses and the two #1208 questionnaire
            # columns (create_all never drops what the models no longer
            # declare); guarded, so a no-op on a fresh DB.
            _run_migration(conn, "173_drop_legacy_questionnaire_columns")
            _run_migration(conn, "188_drop_project_questionnaire_columns")
            # Migration 202: bug_reports.delivery_claimed_at; guarded.
            _run_migration(conn, "202_bug_report_delivery_claim")
    except pytest.exit.Exception:
        # _recreate_database ends the session with its own message (a shared
        # database lacking columns); it is not a connection failure.
        raise
    except Exception as e:
        pytest.exit(
            f"Cannot connect to test PostgreSQL ({os.environ.get('DATABASE_URL')}). "
            f"Run 'make test-start' first. Error: {e}"
        )
    yield


@pytest.fixture(scope="function")
def test_db() -> Generator[Session, None, None]:
    """Per-test database session with transaction rollback isolation.

    Each test runs inside a connection-level transaction. A SAVEPOINT allows
    session.commit() to work normally inside tests. After the test, the outer
    transaction is rolled back — all test data disappears cleanly.
    """
    engine, SessionFactory = _get_engine()

    connection = engine.connect()
    transaction = connection.begin()
    session = SessionFactory(bind=connection)

    # Begin a nested savepoint so test code can call session.commit()
    nested = connection.begin_nested()

    @event.listens_for(session, "after_transaction_end")
    def restart_savepoint(session, trans):
        nonlocal nested
        if trans.nested and not trans._parent.nested:
            nested = connection.begin_nested()

    yield session

    session.close()
    transaction.rollback()
    connection.close()


@pytest.fixture(scope="function")
def client(test_db: Session) -> Generator[TestClient, None, None]:
    """Create a test client with database dependency override."""

    def override_get_db() -> Generator[Session, None, None]:
        try:
            yield test_db
        finally:
            pass

    app.dependency_overrides[get_db] = override_get_db

    original_test_env = os.environ.get("TESTING")
    os.environ["TESTING"] = "true"

    try:
        with TestClient(app) as test_client:
            yield test_client
    finally:
        app.dependency_overrides.clear()
        if original_test_env is None:
            os.environ.pop("TESTING", None)
        else:
            os.environ["TESTING"] = original_test_env


@pytest.fixture(scope="function")
def async_session(test_db: Session) -> Session:
    """Provide database session for async tests.

    NOTE: This is actually a sync session, but works with async HTTP tests.
    The tests can use this session directly since the FastAPI app uses sync DB operations.
    """
    return test_db


# ---- Async fixtures (Phase 0 of the asyncpg migration) ---------------------
#
# Real `AsyncSession`-bound fixture for endpoints that opted into the new
# `Depends(get_async_db)` dependency. Mirrors the sync `test_db` SAVEPOINT
# pattern — outer transaction held open, nested savepoint per
# session.commit(), outer transaction rolled back on teardown so tests stay
# isolated.
#
# The event-listener restart-savepoint trick uses `AsyncSession.sync_session`
# because the listener API still keys off the underlying sync Session.
# AsyncSession's commit drives the wrapped sync session's events, so this
# works the same way the sync fixture does — see SQLAlchemy docs "Joining a
# Session into an external Transaction (such as for test suites)" (async
# section).

def _build_async_engine():
    """Build a fresh async engine for the current test.

    Deliberately not cached: pytest-asyncio's default is one event loop
    per test. asyncpg connections bind to the loop they were created on,
    so a module-cached engine emits `RuntimeError: ... attached to a
    different loop` once a second test reuses pooled connections. A
    per-test engine sidesteps the whole loop-binding class of bug at the
    cost of one connection setup per test — negligible.

    Mirror the prod `server_settings` so tests that assert on
    statement_timeout / application_name exercise the same configured
    surface as production (with a test-distinct app name).
    """
    from sqlalchemy.ext.asyncio import create_async_engine

    async_url = os.environ["ASYNC_DATABASE_URL"]
    return create_async_engine(
        async_url,
        pool_pre_ping=False,  # avoid the cross-loop ping bug entirely
        pool_size=1,
        max_overflow=2,
        connect_args={
            "server_settings": {
                "statement_timeout": "15000",
                "idle_in_transaction_session_timeout": "30000",
                "application_name": "benger-api-test-async",
            },
        },
    )


@pytest_asyncio.fixture(scope="function")
async def async_test_db():
    """Per-test AsyncSession bound to an outer transaction that rolls back
    on teardown. Test code calls `await session.commit()` freely; each
    commit only rolls the savepoint, not the outer transaction.
    """
    from sqlalchemy import event
    from sqlalchemy.ext.asyncio import AsyncSession

    async_engine = _build_async_engine()
    async with async_engine.connect() as conn:
        trans = await conn.begin()
        async_session = AsyncSession(bind=conn, expire_on_commit=False)
        savepoint = await conn.begin_nested()

        # AsyncSession exposes the underlying sync session via .sync_session
        # — that's where the event listener attaches.
        sync_session_obj = async_session.sync_session

        @event.listens_for(sync_session_obj, "after_transaction_end")
        def restart_savepoint(sess, transaction):
            nonlocal savepoint
            if transaction.nested and not transaction._parent.nested:
                # Start a new savepoint on the underlying sync connection
                # held by the AsyncConnection wrapper.
                savepoint = conn.sync_connection.begin_nested()

        try:
            yield async_session
        finally:
            await async_session.close()
            await trans.rollback()
    await async_engine.dispose()


@pytest_asyncio.fixture(scope="function")
async def async_test_client(async_test_db) -> AsyncGenerator[AsyncClient, None]:
    """AsyncClient with dependency_overrides[get_async_db] wired to the
    async_test_db fixture so async handlers see the test transaction.

    Coexists with `async_client` (which serves the legacy sync-session
    async-HTTP path used by older tests). New async tests should prefer
    this fixture.
    """
    from database import get_async_db

    async def override_get_async_db():
        yield async_test_db

    app.dependency_overrides[get_async_db] = override_get_async_db

    original_test_env = os.environ.get("TESTING")
    os.environ["TESTING"] = "true"

    from httpx import ASGITransport

    transport = ASGITransport(app=app)
    client = AsyncClient(transport=transport, base_url="http://testserver")

    try:
        yield client
    finally:
        await client.aclose()
        app.dependency_overrides.clear()
        if original_test_env is None:
            os.environ.pop("TESTING", None)
        else:
            os.environ["TESTING"] = original_test_env


@pytest.fixture(scope="function")
def async_client(test_db: Session) -> Generator[AsyncClient, None, None]:
    """Create an async HTTP client for async tests."""

    def override_get_db() -> Generator[Session, None, None]:
        try:
            yield test_db
        finally:
            pass

    app.dependency_overrides[get_db] = override_get_db

    original_test_env = os.environ.get("TESTING")
    os.environ["TESTING"] = "true"

    from httpx import ASGITransport

    transport = ASGITransport(app=app)
    client = AsyncClient(transport=transport, base_url="http://testserver")

    try:
        yield client
    finally:
        app.dependency_overrides.clear()
        if original_test_env is None:
            os.environ.pop("TESTING", None)
        else:
            os.environ["TESTING"] = original_test_env


# Alias for test_db to support both naming conventions
@pytest.fixture(scope="function")
def db(test_db: Session) -> Session:
    """Alias for test_db fixture to support both naming conventions."""
    return test_db


@pytest.fixture(scope="function")
def clean_database(test_db: Session) -> Session:
    """Clean the test database before each test."""
    test_db.rollback()
    return test_db


@pytest.fixture(scope="function")
def populated_database(
    test_db: Session,
    test_users: List[User],
    test_evaluation_types: List[EvaluationType],
) -> Session:
    """Database populated with test data."""
    from auth_module.user_service import init_demo_users

    init_demo_users(test_db)
    return test_db
