"""Integration tests for the async import-job API (issue #158).

The inverse of the async export flow. The synchronous ``POST /{project_id}/import``
and ``POST /import-project`` were removed in the #158 follow-up — object storage is
the only import transport. The async import endpoints move the parse off the
request path:

  * ``POST /{project_id}/imports/upload-url`` -> presigned upload URL
  * ``POST /{project_id}/imports``            -> create job + enqueue worker (202)
  * ``GET  /{project_id}/imports/{job_id}``   -> poll status

These tests lock the HTTP contract: presigned-URL gating + authz, 202/job-creation
+ enqueue, object_key validation (must be under the import prefix AND scoped to
this project), and status fields + authz (requester vs. write-access vs. forbidden,
cross-project leak guard). The worker body is covered in
``services/workers/tests/test_import_task.py``; here ``send_task_safe`` and
``object_storage`` are mocked so we exercise only the endpoints.

Async-DB migration note: the import-job endpoints now depend on ``get_async_db``,
so these tests seed real rows via ``async_test_db`` and drive the surface through
``async_test_client``. ``require_user`` is overridden per-test; org memberships
are seeded so the contributor-write-access branch resolves for real.
"""

import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy import select

from auth_module.dependencies import require_user
from auth_module.models import User as AuthUser
from main import app
from models import (
    ImportJob,
    JobStatus,
    Organization,
    OrganizationMembership,
    OrganizationRole,
    User,
)
from project_models import Project, ProjectOrganization


def _uid() -> str:
    return str(uuid.uuid4())


@contextmanager
def _as_user(db_user: User):
    auth_user = AuthUser(
        id=db_user.id,
        username=db_user.username,
        email=db_user.email,
        name=db_user.name,
        is_superadmin=db_user.is_superadmin,
        is_active=True,
        email_verified=True,
        created_at=db_user.created_at or datetime.now(timezone.utc),
    )
    app.dependency_overrides[require_user] = lambda: auth_user
    try:
        yield auth_user
    finally:
        app.dependency_overrides.pop(require_user, None)


async def _make_user(db, *, is_superadmin=False, name="User") -> User:
    u = User(
        id=_uid(),
        username=f"ij-{_uid()[:8]}",
        email=f"{_uid()[:8]}@example.com",
        name=name,
        is_superadmin=is_superadmin,
        is_active=True,
        email_verified=True,
        created_at=datetime.now(timezone.utc),
    )
    db.add(u)
    await db.flush()
    return u


async def _make_org(db, *, name="Import Org") -> Organization:
    oid = _uid()
    org = Organization(
        id=oid,
        name=name,
        display_name=name,
        slug=f"org-{oid[:8]}",
    )
    db.add(org)
    await db.flush()
    return org


async def _add_member(db, user, org, role):
    db.add(
        OrganizationMembership(
            id=_uid(),
            user_id=user.id,
            organization_id=org.id,
            role=role,
            is_active=True,
        )
    )
    await db.flush()


async def _make_project(db, *, owner, org) -> Project:
    project = Project(
        id=_uid(),
        title="Import Jobs Project",
        description="async import-job fixture",
        created_by=owner.id,
        label_config='<View><Text name="text" value="$text"/></View>',
    )
    db.add(project)
    await db.flush()
    db.add(
        ProjectOrganization(
            id=_uid(),
            project_id=project.id,
            organization_id=org.id,
            assigned_by=owner.id,
        )
    )
    await db.flush()
    return project


def _valid_key(project_id: str) -> str:
    """A key shaped like one create_import_upload_url would mint for this project."""
    return f"imports/2026/06/{project_id}/20260601_120000_import.json"


async def _make_job(db, project_id, requested_by, **overrides) -> ImportJob:
    job = ImportJob(
        id=_uid(),
        project_id=project_id,
        requested_by=requested_by,
        object_key=overrides.pop("object_key", _valid_key(project_id or _uid())),
        status=overrides.pop("status", JobStatus.PENDING.value),
        progress=overrides.pop("progress", 0),
        **overrides,
    )
    db.add(job)
    await db.commit()
    await db.refresh(job)
    return job


async def _seed_world(db):
    """Seed admin owner + org + CONTRIBUTOR/ANNOTATOR members, and a project
    bound to the org. Returns (admin, contributor, annotator, org, project)."""
    org = await _make_org(db)
    admin = await _make_user(db, is_superadmin=True, name="Admin")
    contributor = await _make_user(db, name="Contributor")
    annotator = await _make_user(db, name="Annotator")
    await _add_member(db, admin, org, OrganizationRole.ORG_ADMIN)
    await _add_member(db, contributor, org, OrganizationRole.CONTRIBUTOR)
    await _add_member(db, annotator, org, OrganizationRole.ANNOTATOR)
    project = await _make_project(db, owner=admin, org=org)
    await db.commit()
    return admin, contributor, annotator, org, project


async def _register_model(db, model_id: str) -> None:
    """A model of this deployment a model_id_map may target."""
    from models import LLMModel

    db.add(
        LLMModel(
            id=model_id,
            name=f"Model {model_id}",
            provider="custom",
            model_type="chat",
            capabilities=["text_generation"],
            is_official=False,
            is_public=True,
            base_url="http://gpu.example.org:40001/v1",
            endpoint_model_name=model_id,
        )
    )
    await db.flush()


async def _get_job(db, job_id):
    return (
        await db.execute(select(ImportJob).where(ImportJob.id == job_id))
    ).scalar_one_or_none()


@pytest.mark.integration
class TestCreateImportUploadUrl:
    @pytest.mark.asyncio
    async def test_returns_presigned_post_when_storage_configured(
        self, async_test_client, async_test_db
    ):
        admin, _contrib, _annot, org, project = await _seed_world(async_test_db)
        fake_upload = {
            "upload_url": "https://storage.example/upload",
            "method": "POST",
            "file_key": _valid_key(project.id),
            "fields": {"key": _valid_key(project.id)},
        }
        with _as_user(admin), patch(
            "routers.projects.import_export.object_storage.storage_backend", "minio"
        ), patch(
            "routers.projects.import_export.object_storage.get_upload_url",
            return_value=fake_upload,
        ) as mock_url:
            resp = await async_test_client.post(
                f"/api/projects/{project.id}/imports/upload-url?filename=import.json",
            )
        assert resp.status_code == 200
        assert resp.json()["file_key"] == _valid_key(project.id)
        # Key must be scoped to this project so the later create-job can verify it.
        assert mock_url.call_args.kwargs["file_type"] == "imports"
        assert mock_url.call_args.kwargs["key_scope"] == project.id
        # The policy names the uploader, not the project.
        assert mock_url.call_args.kwargs["user_id"] == admin.id
        assert mock_url.call_args.kwargs["content_type"] == "application/json"
        # The one import cap; the largest real export (ZJS-Fälle, 1.99 GB as
        # ndjson_gz) must use well under half of it.
        from storage.upload_policy import IMPORT_UPLOAD_MAX_BYTES

        assert mock_url.call_args.kwargs["max_size"] == IMPORT_UPLOAD_MAX_BYTES
        assert IMPORT_UPLOAD_MAX_BYTES >= 2 * 1_998_469_026

    @pytest.mark.asyncio
    async def test_gzipped_export_is_signed_as_gzip(self, async_test_client, async_test_db):
        admin, _contrib, _annot, org, project = await _seed_world(async_test_db)
        with _as_user(admin), patch(
            "routers.projects.import_export.object_storage.storage_backend", "minio"
        ), patch(
            "routers.projects.import_export.object_storage.get_upload_url",
            return_value={"upload_url": "u", "method": "POST", "file_key": "k"},
        ) as mock_url:
            resp = await async_test_client.post(
                f"/api/projects/{project.id}/imports/upload-url"
                "?filename=ZJS-Faelle.ndjson.gz",
            )
            full = await async_test_client.post(
                "/api/projects/project-imports/upload-url?filename=export.ndjson.gz",
            )
        assert resp.status_code == 200 and full.status_code == 200
        project_call, full_call = mock_url.call_args_list
        assert project_call.kwargs["content_type"] == "application/gzip"
        assert full_call.kwargs["content_type"] == "application/gzip"
        assert full_call.kwargs["user_id"] == admin.id

    @pytest.mark.asyncio
    async def test_403_for_non_writer(self, async_test_client, async_test_db):
        admin, _contrib, annotator, org, project = await _seed_world(async_test_db)
        with _as_user(annotator), patch(
            "routers.projects.import_export.object_storage.storage_backend", "minio"
        ):
            resp = await async_test_client.post(
                f"/api/projects/{project.id}/imports/upload-url",
            )
        assert resp.status_code == 403

    @pytest.mark.asyncio
    async def test_404_unknown_project(self, async_test_client, async_test_db):
        admin, _contrib, _annot, org, _project = await _seed_world(async_test_db)
        with _as_user(admin), patch(
            "routers.projects.import_export.object_storage.storage_backend", "minio"
        ):
            resp = await async_test_client.post(
                f"/api/projects/{_uid()}/imports/upload-url",
            )
        assert resp.status_code == 404


@pytest.mark.integration
class TestCreateImportJob:
    @pytest.mark.asyncio
    async def test_post_creates_pending_job_and_enqueues(
        self, async_test_client, async_test_db
    ):
        admin, _contrib, _annot, org, project = await _seed_world(async_test_db)
        key = _valid_key(project.id)
        fake_result = MagicMock()
        fake_result.id = "celery-import-xyz"
        with _as_user(admin), patch(
            "routers.projects.import_export.object_storage.storage_backend", "minio"
        ), patch(
            "routers.projects.import_export.send_task_safe", return_value=fake_result
        ) as mock_send:
            resp = await async_test_client.post(
                f"/api/projects/{project.id}/imports",
                json={"object_key": key},
            )
        assert resp.status_code == 202
        body = resp.json()
        assert body["status"] == JobStatus.PENDING.value
        job_id = body["job_id"]

        mock_send.assert_called_once()
        assert mock_send.call_args.args[0] == "tasks.import_project"
        assert mock_send.call_args.kwargs["args"] == [job_id]

        job = await _get_job(async_test_db, job_id)
        assert job is not None
        assert job.status == JobStatus.PENDING.value
        assert job.object_key == key
        assert job.project_id == project.id
        assert job.requested_by == admin.id
        assert job.celery_task_id == "celery-import-xyz"

    @pytest.mark.asyncio
    async def test_400_missing_object_key(self, async_test_client, async_test_db):
        admin, _contrib, _annot, org, project = await _seed_world(async_test_db)
        with _as_user(admin), patch(
            "routers.projects.import_export.object_storage.storage_backend", "minio"
        ):
            resp = await async_test_client.post(
                f"/api/projects/{project.id}/imports",
                json={},
            )
        assert resp.status_code == 400

    @pytest.mark.asyncio
    async def test_400_object_key_outside_import_prefix(
        self, async_test_client, async_test_db
    ):
        # A key not under imports/ must be rejected — a client can't point the
        # worker at an arbitrary stored object (e.g. another project's export).
        admin, _contrib, _annot, org, project = await _seed_world(async_test_db)
        with _as_user(admin), patch(
            "routers.projects.import_export.object_storage.storage_backend", "minio"
        ):
            resp = await async_test_client.post(
                f"/api/projects/{project.id}/imports",
                json={"object_key": f"exports/2026/06/{project.id}/leak.json"},
            )
        assert resp.status_code == 400

    @pytest.mark.asyncio
    async def test_400_object_key_for_different_project(
        self, async_test_client, async_test_db
    ):
        # Correct prefix but scoped to a *different* project id — also rejected.
        admin, _contrib, _annot, org, project = await _seed_world(async_test_db)
        with _as_user(admin), patch(
            "routers.projects.import_export.object_storage.storage_backend", "minio"
        ):
            resp = await async_test_client.post(
                f"/api/projects/{project.id}/imports",
                json={"object_key": _valid_key(_uid())},
            )
        assert resp.status_code == 400

    @pytest.mark.asyncio
    async def test_403_for_non_writer(self, async_test_client, async_test_db):
        admin, _contrib, annotator, org, project = await _seed_world(async_test_db)
        with _as_user(annotator), patch(
            "routers.projects.import_export.object_storage.storage_backend", "minio"
        ), patch("routers.projects.import_export.send_task_safe") as mock_send:
            resp = await async_test_client.post(
                f"/api/projects/{project.id}/imports",
                json={"object_key": _valid_key(project.id)},
            )
        assert resp.status_code == 403
        mock_send.assert_not_called()

    @pytest.mark.asyncio
    async def test_enqueue_failure_marks_job_failed_503(
        self, async_test_client, async_test_db
    ):
        admin, _contrib, _annot, org, project = await _seed_world(async_test_db)
        with _as_user(admin), patch(
            "routers.projects.import_export.object_storage.storage_backend", "minio"
        ), patch(
            "routers.projects.import_export.send_task_safe",
            side_effect=RuntimeError("broker down"),
        ):
            resp = await async_test_client.post(
                f"/api/projects/{project.id}/imports",
                json={"object_key": _valid_key(project.id)},
            )
        assert resp.status_code == 503
        job = (
            await async_test_db.execute(
                select(ImportJob).where(ImportJob.project_id == project.id)
            )
        ).scalars().first()
        assert job is not None
        assert job.status == JobStatus.FAILED.value
        # The broker error is logged, never returned to the client.
        assert job.error_message == (
            "503: queue_unavailable: The import could not be queued. Start it again."
        )


@pytest.mark.integration
class TestImportQueueBySize:
    """Small imports go to `interactive` so the creation wizard's data step does
    not wait behind a generation or evaluation run on `bulk`."""

    async def _post_nested(self, client, db, size):
        admin, _contrib, _annot, _org, project = await _seed_world(db)
        info = None if size is None else {"size": size}
        with _as_user(admin), patch(
            "routers.projects.import_export.object_storage.get_file_info",
            return_value=info,
        ) as mock_info, patch(
            "routers.projects.import_export.send_task_safe",
            return_value=MagicMock(id="celery-q"),
        ) as mock_send:
            resp = await client.post(
                f"/api/projects/{project.id}/imports",
                json={"object_key": _valid_key(project.id)},
            )
        assert resp.status_code == 202, resp.text
        mock_info.assert_called_once_with(_valid_key(project.id))
        return mock_send.call_args.kwargs["queue"]

    @pytest.mark.asyncio
    async def test_small_nested_import_runs_interactive(
        self, async_test_client, async_test_db
    ):
        assert await self._post_nested(async_test_client, async_test_db, 30_000) == "interactive"

    @pytest.mark.asyncio
    async def test_large_nested_import_stays_bulk(self, async_test_client, async_test_db):
        assert await self._post_nested(
            async_test_client, async_test_db, 50 * 1024 * 1024
        ) == "bulk"

    @pytest.mark.asyncio
    async def test_unknown_size_stays_bulk(self, async_test_client, async_test_db):
        assert await self._post_nested(async_test_client, async_test_db, None) == "bulk"

    @pytest.mark.asyncio
    async def test_small_full_project_import_runs_interactive(
        self, async_test_client, async_test_db
    ):
        user = await _make_user(async_test_db, name="Solo importer")
        await async_test_db.commit()
        key = f"imports/2026/10/{user.id}/20261014_090000_small.json"
        with _as_user(user), patch(
            "routers.projects.import_export.object_storage.get_file_info",
            return_value={"size": 12_000},
        ), patch(
            "routers.projects.import_export.send_task_safe",
            return_value=MagicMock(id="celery-full"),
        ) as mock_send:
            resp = await async_test_client.post(
                "/api/projects/project-imports", json={"object_key": key}
            )
        assert resp.status_code == 202, resp.text
        assert mock_send.call_args.kwargs["queue"] == "interactive"


@pytest.mark.integration
class TestGetImportJobStatus:
    @pytest.mark.asyncio
    async def test_status_returns_job_fields(
        self, async_test_client, async_test_db
    ):
        admin, _contrib, _annot, _org, project = await _seed_world(async_test_db)
        job = await _make_job(
            async_test_db,
            project.id,
            admin.id,
            status=JobStatus.RUNNING.value,
            progress=42,
            byte_size=12345,
            result={"created_tasks": 7},
        )
        with _as_user(admin):
            resp = await async_test_client.get(
                f"/api/projects/{project.id}/imports/{job.id}",
            )
        assert resp.status_code == 200
        body = resp.json()
        assert body["job_id"] == job.id
        assert body["project_id"] == project.id
        assert body["status"] == JobStatus.RUNNING.value
        assert body["progress"] == 42
        assert body["byte_size"] == 12345
        assert body["result"] == {"created_tasks": 7}
        assert body["created_at"] is not None

    @pytest.mark.asyncio
    async def test_status_unknown_job_404(self, async_test_client, async_test_db):
        admin, _contrib, _annot, _org, project = await _seed_world(async_test_db)
        with _as_user(admin):
            resp = await async_test_client.get(
                f"/api/projects/{project.id}/imports/{_uid()}",
            )
        assert resp.status_code == 404

    @pytest.mark.asyncio
    async def test_status_cross_project_job_404(
        self, async_test_client, async_test_db
    ):
        admin, _contrib, _annot, org, project = await _seed_world(async_test_db)
        other = await _make_project(async_test_db, owner=admin, org=org)
        job = await _make_job(async_test_db, other.id, admin.id)
        with _as_user(admin):
            resp = await async_test_client.get(
                f"/api/projects/{project.id}/imports/{job.id}",
            )
        assert resp.status_code == 404

    @pytest.mark.asyncio
    async def test_status_forbidden_for_non_requester_without_write(
        self, async_test_client, async_test_db
    ):
        admin, _contrib, annotator, _org, project = await _seed_world(async_test_db)
        job = await _make_job(async_test_db, project.id, admin.id)
        with _as_user(annotator):
            resp = await async_test_client.get(
                f"/api/projects/{project.id}/imports/{job.id}",
            )
        assert resp.status_code == 403

    @pytest.mark.asyncio
    async def test_status_refused_for_contributor(
        self, async_test_client, async_test_db
    ):
        # Imports administer the project: a CONTRIBUTOR does not read a
        # colleague's import job.
        admin, contributor, _annot, _org, project = await _seed_world(async_test_db)
        job = await _make_job(async_test_db, project.id, admin.id)
        with _as_user(contributor):
            resp = await async_test_client.get(
                f"/api/projects/{project.id}/imports/{job.id}",
            )
        assert resp.status_code == 403


@pytest.mark.integration
class TestCreateFullImportJobTarget:
    """POST /project-imports records the owning org named in the body."""

    @staticmethod
    def _key(user_id):
        return f"imports/2026/09/{user_id}/20260914_120000_full.json"

    async def _post(self, client, user, organization_id=None, headers=None):
        body = {"object_key": self._key(user.id)}
        if organization_id is not None:
            body["organization_id"] = organization_id
        with _as_user(user), patch(
            "routers.projects.import_export.send_task_safe",
            return_value=MagicMock(id="celery-org"),
        ) as mock_send:
            resp = await client.post(
                "/api/projects/project-imports",
                json=body,
                headers=headers or {},
            )
        return resp, mock_send

    @pytest.mark.asyncio
    async def test_member_target_is_stored_on_the_job(
        self, async_test_client, async_test_db
    ):
        first = await _make_org(async_test_db, name="First Org")
        target = await _make_org(async_test_db, name="Target Org")
        user = await _make_user(async_test_db, name="Member")
        await _add_member(async_test_db, user, first, OrganizationRole.CONTRIBUTOR)
        await _add_member(async_test_db, user, target, OrganizationRole.ORG_ADMIN)
        await async_test_db.commit()

        resp, _ = await self._post(async_test_client, user, target.id)
        assert resp.status_code == 202, resp.text
        job = await _get_job(async_test_db, resp.json()["job_id"])
        assert job.organization_id == target.id

    @pytest.mark.asyncio
    async def test_contributor_may_not_import_into_the_org(
        self, async_test_client, async_test_db
    ):
        # Creating organization projects is for org admins only.
        org = await _make_org(async_test_db, name="Contributing Org")
        user = await _make_user(async_test_db, name="Contributor")
        await _add_member(async_test_db, user, org, OrganizationRole.CONTRIBUTOR)
        await async_test_db.commit()

        resp, mock_send = await self._post(async_test_client, user, org.id)
        assert resp.status_code == 403, resp.text
        mock_send.assert_not_called()

    @pytest.mark.asyncio
    async def test_non_member_target_403_and_no_job(
        self, async_test_client, async_test_db
    ):
        own = await _make_org(async_test_db, name="Own Org")
        foreign = await _make_org(async_test_db, name="Foreign Org")
        user = await _make_user(async_test_db, name="Outsider")
        await _add_member(async_test_db, user, own, OrganizationRole.CONTRIBUTOR)
        await async_test_db.commit()

        resp, mock_send = await self._post(async_test_client, user, foreign.id)
        assert resp.status_code == 403, resp.text
        mock_send.assert_not_called()
        jobs = (
            await async_test_db.execute(
                select(ImportJob).where(ImportJob.requested_by == user.id)
            )
        ).scalars().all()
        assert jobs == []

    @pytest.mark.asyncio
    async def test_annotator_may_not_import_into_the_org(
        self, async_test_client, async_test_db
    ):
        org = await _make_org(async_test_db, name="Annotating Org")
        user = await _make_user(async_test_db, name="Annotator")
        await _add_member(async_test_db, user, org, OrganizationRole.ANNOTATOR)
        await async_test_db.commit()

        resp, mock_send = await self._post(async_test_client, user, org.id)
        assert resp.status_code == 403, resp.text
        mock_send.assert_not_called()

    @pytest.mark.asyncio
    async def test_inactive_membership_is_not_enough(
        self, async_test_client, async_test_db
    ):
        org = await _make_org(async_test_db, name="Left Org")
        user = await _make_user(async_test_db, name="Former member")
        async_test_db.add(
            OrganizationMembership(
                id=_uid(),
                user_id=user.id,
                organization_id=org.id,
                role=OrganizationRole.ORG_ADMIN,
                is_active=False,
            )
        )
        await async_test_db.commit()

        resp, _ = await self._post(async_test_client, user, org.id)
        assert resp.status_code == 403, resp.text

    @pytest.mark.asyncio
    async def test_superadmin_may_target_any_org(
        self, async_test_client, async_test_db
    ):
        org = await _make_org(async_test_db, name="Any Org")
        admin = await _make_user(async_test_db, is_superadmin=True, name="SA")
        await async_test_db.commit()

        resp, _ = await self._post(async_test_client, admin, org.id)
        assert resp.status_code == 202, resp.text
        job = await _get_job(async_test_db, resp.json()["job_id"])
        assert job.organization_id == org.id

    @pytest.mark.asyncio
    async def test_superadmin_unknown_org_404(self, async_test_client, async_test_db):
        admin = await _make_user(async_test_db, is_superadmin=True, name="SA")
        await async_test_db.commit()

        resp, mock_send = await self._post(async_test_client, admin, _uid())
        assert resp.status_code == 404, resp.text
        mock_send.assert_not_called()

    @pytest.mark.asyncio
    async def test_no_target_is_a_private_import_whatever_the_header(
        self, async_test_client, async_test_db
    ):
        org = await _make_org(async_test_db, name="Only Org")
        user = await _make_user(async_test_db, name="Private")
        await _add_member(async_test_db, user, org, OrganizationRole.CONTRIBUTOR)
        await async_test_db.commit()

        resp, _ = await self._post(
            async_test_client, user
        )
        assert resp.status_code == 202, resp.text
        job = await _get_job(async_test_db, resp.json()["job_id"])
        assert job.organization_id is None

    @pytest.mark.asyncio
    async def test_non_string_target_400(self, async_test_client, async_test_db):
        user = await _make_user(async_test_db, name="Typo")
        await async_test_db.commit()

        resp, mock_send = await self._post(async_test_client, user, 42)
        assert resp.status_code == 400, resp.text
        mock_send.assert_not_called()


@pytest.mark.integration
class TestCreateFullImportJobModelIdMap:
    """POST /project-imports hands an optional model_id_map to the worker."""

    @staticmethod
    async def _post(client, user, body_extra):
        body = {"object_key": f"imports/2026/11/{user.id}/20261113_120000_full.ndjson"}
        body.update(body_extra)
        with _as_user(user), patch(
            "routers.projects.import_export.send_task_safe",
            return_value=MagicMock(id="celery-map"),
        ) as mock_send:
            resp = await client.post("/api/projects/project-imports", json=body)
        return resp, mock_send

    @pytest.mark.asyncio
    async def test_map_travels_with_the_task(self, async_test_client, async_test_db):
        user = await _make_user(async_test_db, name="Mover")
        await _register_model(async_test_db, "custom-prod")
        await async_test_db.commit()

        resp, mock_send = await self._post(
            async_test_client,
            user,
            {"model_id_map": {"custom-dev": "custom-prod"}},
        )
        assert resp.status_code == 202, resp.text
        mock_send.assert_called_once()
        assert mock_send.call_args.kwargs["args"] == [resp.json()["job_id"]]
        assert mock_send.call_args.kwargs["kwargs"] == {
            "model_id_map": {"custom-dev": "custom-prod"}
        }

    @pytest.mark.asyncio
    async def test_no_map_sends_no_kwargs(self, async_test_client, async_test_db):
        user = await _make_user(async_test_db, name="Plain")
        await async_test_db.commit()

        resp, mock_send = await self._post(async_test_client, user, {})
        assert resp.status_code == 202, resp.text
        assert "kwargs" not in mock_send.call_args.kwargs

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "bad", [["custom-dev"], {"custom-dev": ""}, {"custom-dev": 3}, "x"]
    )
    async def test_malformed_map_400_and_no_job(
        self, async_test_client, async_test_db, bad
    ):
        user = await _make_user(async_test_db, name="Malformed")
        await async_test_db.commit()

        resp, mock_send = await self._post(
            async_test_client, user, {"model_id_map": bad}
        )
        assert resp.status_code == 400, resp.text
        mock_send.assert_not_called()
        jobs = (
            await async_test_db.execute(
                select(ImportJob).where(ImportJob.requested_by == user.id)
            )
        ).scalars().all()
        assert jobs == []


@pytest.mark.integration
class TestCreateImportJobMergeMode:
    """POST /{project_id}/imports: mode "merge" (and its model_id_map) reach
    the worker; anything else stays a nested import."""

    @staticmethod
    async def _post(client, admin, project, body_extra):
        body = {"object_key": _valid_key(project.id), **body_extra}
        with _as_user(admin), patch(
            "routers.projects.import_export.object_storage.storage_backend", "minio"
        ), patch(
            "routers.projects.import_export.send_task_safe",
            return_value=MagicMock(id="celery-merge"),
        ) as mock_send:
            resp = await client.post(f"/api/projects/{project.id}/imports", json=body)
        return resp, mock_send

    @pytest.mark.asyncio
    async def test_merge_mode_and_map_travel_with_the_task(
        self, async_test_client, async_test_db
    ):
        admin, _c, _a, _org, project = await _seed_world(async_test_db)
        await _register_model(async_test_db, "custom-prod")
        await async_test_db.commit()
        resp, mock_send = await self._post(
            async_test_client, admin, project,
            {"mode": "merge", "model_id_map": {"custom-local": "custom-prod"}},
        )
        assert resp.status_code == 202, resp.text
        assert mock_send.call_args.kwargs["kwargs"] == {
            "mode": "merge",
            "model_id_map": {"custom-local": "custom-prod"},
        }

    @pytest.mark.asyncio
    async def test_default_stays_nested(self, async_test_client, async_test_db):
        admin, _c, _a, _org, project = await _seed_world(async_test_db)
        resp, mock_send = await self._post(async_test_client, admin, project, {})
        assert resp.status_code == 202, resp.text
        assert "kwargs" not in mock_send.call_args.kwargs

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "body",
        [
            {"mode": "replace"},
            {"model_id_map": {"a": "b"}},
            {"mode": "merge", "model_id_map": {"a": ""}},
        ],
    )
    async def test_bad_options_400(self, async_test_client, async_test_db, body):
        admin, _c, _a, _org, project = await _seed_world(async_test_db)
        resp, mock_send = await self._post(async_test_client, admin, project, body)
        assert resp.status_code == 400, resp.text
        mock_send.assert_not_called()


@pytest.mark.flags_on("variant_experiments")
@pytest.mark.integration
class TestImportProvenanceOptions:
    """The provenance options of the import job requests (migration 147):
    a declared ``source_manifest`` is stored on the job under ``declared``,
    ``reimport`` travels to the worker, and the status returns the payload
    hash, the manifest and the job a no-op repeated."""

    @staticmethod
    async def _post_nested(client, admin, project, body_extra):
        body = {"object_key": _valid_key(project.id), **body_extra}
        with _as_user(admin), patch(
            "routers.projects.import_export.object_storage.storage_backend", "minio"
        ), patch(
            "routers.projects.import_export.send_task_safe",
            return_value=MagicMock(id="celery-prov"),
        ) as mock_send:
            resp = await client.post(f"/api/projects/{project.id}/imports", json=body)
        return resp, mock_send

    @staticmethod
    async def _post_full(client, user, body_extra):
        body = {"object_key": f"imports/2026/11/{user.id}/20261119_120000_full.ndjson"}
        body.update(body_extra)
        with _as_user(user), patch(
            "routers.projects.import_export.send_task_safe",
            return_value=MagicMock(id="celery-prov-full"),
        ) as mock_send:
            resp = await client.post("/api/projects/project-imports", json=body)
        return resp, mock_send

    @pytest.mark.asyncio
    async def test_declared_manifest_is_stored_and_reimport_travels(
        self, async_test_client, async_test_db
    ):
        admin, _c, _a, _org, project = await _seed_world(async_test_db)
        declared = {
            "converter": "synthetic-converter@1",
            "files": [{"path": "jobs.jsonl", "sha256": "ab" * 32}],
        }
        resp, mock_send = await self._post_nested(
            async_test_client, admin, project,
            {"source_manifest": declared, "reimport": True},
        )
        assert resp.status_code == 202, resp.text
        assert mock_send.call_args.kwargs["kwargs"] == {"reimport": True}
        job = await _get_job(async_test_db, resp.json()["job_id"])
        await async_test_db.refresh(job)
        assert job.source_manifest == {"declared": declared}

    @pytest.mark.asyncio
    async def test_no_options_store_no_manifest(self, async_test_client, async_test_db):
        admin, _c, _a, _org, project = await _seed_world(async_test_db)
        resp, mock_send = await self._post_nested(async_test_client, admin, project, {})
        assert resp.status_code == 202, resp.text
        assert "kwargs" not in mock_send.call_args.kwargs
        job = await _get_job(async_test_db, resp.json()["job_id"])
        assert job.source_manifest is None

    @pytest.mark.asyncio
    async def test_full_import_takes_both_options(self, async_test_client, async_test_db):
        user = await _make_user(async_test_db, name="Provenance")
        await async_test_db.commit()
        resp, mock_send = await self._post_full(
            async_test_client, user,
            {"source_manifest": {"origin": "synthetic"}, "reimport": True},
        )
        assert resp.status_code == 202, resp.text
        assert mock_send.call_args.kwargs["kwargs"] == {"reimport": True}
        job = await _get_job(async_test_db, resp.json()["job_id"])
        assert job.source_manifest == {"declared": {"origin": "synthetic"}}

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "bad",
        [
            ["not", "an", "object"],
            "text",
            {"blob": "x" * (64 * 1024)},
        ],
    )
    async def test_invalid_manifest_400_and_no_job(
        self, async_test_client, async_test_db, bad
    ):
        admin, _c, _a, _org, project = await _seed_world(async_test_db)
        resp, mock_send = await self._post_nested(
            async_test_client, admin, project, {"source_manifest": bad}
        )
        assert resp.status_code == 400, resp.text
        mock_send.assert_not_called()
        jobs = (
            await async_test_db.execute(
                select(ImportJob).where(ImportJob.project_id == project.id)
            )
        ).scalars().all()
        assert jobs == []

    @pytest.mark.asyncio
    async def test_oversized_manifest_has_a_code(self, async_test_client, async_test_db):
        admin, _c, _a, _org, project = await _seed_world(async_test_db)
        resp, _send = await self._post_nested(
            async_test_client, admin, project,
            {"source_manifest": {"blob": "x" * (64 * 1024)}},
        )
        assert resp.status_code == 400
        assert resp.json()["detail"]["code"] == "invalid_source_manifest"

    @pytest.mark.asyncio
    async def test_status_returns_provenance_fields(
        self, async_test_client, async_test_db
    ):
        admin, _c, _a, _org, project = await _seed_world(async_test_db)
        first = await _make_job(
            async_test_db, project.id, admin.id,
            status=JobStatus.COMPLETED.value, progress=100,
            payload_sha256="cd" * 32, idempotency_key="ef" * 32,
            source_manifest={"version": 1, "payload": {"sha256": "cd" * 32}},
        )
        repeat = await _make_job(
            async_test_db, project.id, admin.id,
            status=JobStatus.COMPLETED.value, progress=100,
            payload_sha256="cd" * 32, idempotency_key="ef" * 32,
            duplicate_of_job_id=first.id,
            result={"no_op": True, "project_id": project.id},
        )
        with _as_user(admin):
            resp = await async_test_client.get(
                f"/api/projects/{project.id}/imports/{repeat.id}",
            )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["payload_sha256"] == "cd" * 32
        assert body["duplicate_of_job_id"] == first.id
        assert body["result"]["no_op"] is True
        assert "idempotency_key" not in body
        with _as_user(admin):
            resp = await async_test_client.get(
                f"/api/projects/{project.id}/imports/{first.id}",
            )
        assert resp.json()["source_manifest"] == {
            "version": 1,
            "payload": {"sha256": "cd" * 32},
        }
        assert resp.json()["duplicate_of_job_id"] is None
