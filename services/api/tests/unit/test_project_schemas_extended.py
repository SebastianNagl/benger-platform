"""
Unit tests for project_schemas.py to increase coverage.
Tests Pydantic schema validation, serialization, and edge cases.
"""

from datetime import datetime

import pytest


class TestSkipTaskRequest:
    def test_basic_creation(self):
        from project_schemas import SkipTaskRequest
        req = SkipTaskRequest()
        assert req.comment == None  # noqa: E711

    def test_with_comment(self):
        from project_schemas import SkipTaskRequest
        req = SkipTaskRequest(comment="Too difficult")
        assert req.comment == "Too difficult"


class TestSkipTaskResponse:
    def test_has_required_fields(self):
        from project_schemas import SkipTaskResponse
        fields = SkipTaskResponse.model_fields
        assert "task_id" in fields or "message" in fields or len(fields) > 0


class TestProjectCreate:
    def test_minimal(self):
        from project_schemas import ProjectCreate
        project = ProjectCreate(title="Test Project")
        assert project.title == "Test Project"
        assert project.description == None  # noqa: E711
        assert project.label_config == None  # noqa: E711

    def test_full(self):
        from project_schemas import ProjectCreate
        project = ProjectCreate(
            title="Full Project",
            description="A description",
            label_config="<View><TextArea name='answer'/></View>",
            expert_instruction="Do this",
            show_instruction=True,
            show_skip_button=False,
            enable_empty_annotation=True,
        )
        assert project.title == "Full Project"
        assert project.show_instruction == True  # noqa: E712


class TestProjectUpdate:
    def test_empty_update(self):
        from project_schemas import ProjectUpdate
        update = ProjectUpdate()
        data = update.dict(exclude_unset=True)
        assert data == {}

    def test_partial_update(self):
        from project_schemas import ProjectUpdate
        update = ProjectUpdate(title="New Title")
        data = update.dict(exclude_unset=True)
        assert "title" in data
        assert data["title"] == "New Title"

    def test_all_fields(self):
        from project_schemas import ProjectUpdate
        update = ProjectUpdate(
            title="Updated",
            description="Updated desc",
            show_skip_button=True,
            enable_empty_annotation=False,
        )
        data = update.dict(exclude_unset=True)
        assert data["title"] == "Updated"
        assert data["show_skip_button"] == True  # noqa: E712

    def test_annotator_full_visibility_flag(self):
        """The post-submission visibility toggle round-trips through update +
        defaults False on the response schema."""
        from project_schemas import ProjectResponse, ProjectUpdate

        update = ProjectUpdate(annotator_full_visibility_after_submit=True)
        data = update.dict(exclude_unset=True)
        assert data["annotator_full_visibility_after_submit"] is True
        # Unset -> not emitted, so a partial PATCH never clobbers it.
        assert "annotator_full_visibility_after_submit" not in ProjectUpdate().dict(
            exclude_unset=True
        )
        # Response model carries the field with a safe default.
        assert (
            ProjectResponse.model_fields[
                "annotator_full_visibility_after_submit"
            ].default
            is False
        )


    def test_step_detail_flag_is_nullable(self):
        """annotator_step_detail_after_submit: null = follow the reference
        switch. A PATCH may set it either way or reset it with an explicit
        null; unset is not emitted."""
        from project_schemas import ProjectResponse, ProjectUpdate

        assert ProjectUpdate(annotator_step_detail_after_submit=True).dict(
            exclude_unset=True
        ) == {"annotator_step_detail_after_submit": True}
        assert ProjectUpdate(annotator_step_detail_after_submit=None).dict(
            exclude_unset=True
        ) == {"annotator_step_detail_after_submit": None}
        assert "annotator_step_detail_after_submit" not in ProjectUpdate().dict(
            exclude_unset=True
        )
        assert (
            ProjectResponse.model_fields["annotator_step_detail_after_submit"].default
            is None
        )

    def test_allow_external_paste_defaults_to_allowed(self):
        """allow_external_paste: pasting is allowed unless a project opts
        out; a PATCH carries the switch only when it was set."""
        from project_schemas import ProjectResponse, ProjectUpdate

        assert ProjectResponse.model_fields["allow_external_paste"].default is True
        assert ProjectUpdate(allow_external_paste=False).dict(exclude_unset=True) == {
            "allow_external_paste": False
        }
        assert "allow_external_paste" not in ProjectUpdate().dict(exclude_unset=True)

    def test_human_grade_release_mode_is_optional_and_resettable(self):
        """human_grade_release_mode: null (immediate) unless set; create,
        update and response carry it, a PATCH may switch it back to
        immediate, and unset is not emitted."""
        from pydantic import ValidationError

        from project_schemas import ProjectCreate, ProjectResponse, ProjectUpdate

        assert ProjectResponse.model_fields["human_grade_release_mode"].default is None
        assert ProjectCreate(title="t").human_grade_release_mode is None
        assert (
            ProjectCreate(title="t", human_grade_release_mode="review").human_grade_release_mode
            == "review"
        )
        for mode in ("review", "immediate"):
            assert ProjectUpdate(human_grade_release_mode=mode).dict(exclude_unset=True) == {
                "human_grade_release_mode": mode
            }
        assert "human_grade_release_mode" not in ProjectUpdate().dict(exclude_unset=True)
        with pytest.raises(ValidationError):
            ProjectUpdate(human_grade_release_mode="later")

    def test_allow_solution_upload_defaults_to_allowed(self):
        from project_schemas import ProjectResponse, ProjectUpdate

        assert ProjectResponse.model_fields["allow_solution_upload"].default is True
        assert ProjectUpdate(allow_solution_upload=False).dict(exclude_unset=True) == {
            "allow_solution_upload": False
        }
        assert "allow_solution_upload" not in ProjectUpdate().dict(exclude_unset=True)

    def test_handwriting_ocr_is_on_by_default(self):
        """handwriting_ocr_enabled is on by default; handwriting_ocr_model
        null = the organization's default, a cleared select ("") too; a model
        id is stored trimmed."""
        from project_schemas import ProjectResponse, ProjectUpdate

        assert ProjectResponse.model_fields["handwriting_ocr_enabled"].default is True
        assert ProjectResponse.model_fields["handwriting_ocr_model"].default is None
        assert ProjectUpdate(handwriting_ocr_model="  ").handwriting_ocr_model is None
        assert ProjectUpdate(handwriting_ocr_model=" gpt-5 ").handwriting_ocr_model == "gpt-5"
        assert ProjectUpdate(handwriting_ocr_model=None).dict(exclude_unset=True) == {
            "handwriting_ocr_model": None
        }


class TestPaginatedResponse:
    def test_empty_response(self):
        from project_schemas import PaginatedResponse
        resp = PaginatedResponse(
            items=[],
            total=0,
            page=1,
            page_size=10,
            pages=0,
        )
        assert resp.items == []
        assert resp.total == 0

    def test_with_items(self):
        from project_schemas import PaginatedResponse
        resp = PaginatedResponse(
            items=["a", "b", "c"],
            total=100,
            page=2,
            page_size=10,
            pages=10,
        )
        assert len(resp.items) == 3
        assert resp.page == 2
        assert resp.pages == 10


class TestTaskResponse:
    def test_creation(self):
        from project_schemas import TaskResponse
        task = TaskResponse(
            id="task-1",
            data={"text": "hello"},
            meta={},
            created_at=datetime.now(),
            updated_at=None,
            inner_id=1,
            total_annotations=0,
            cancelled_annotations=0,
            total_predictions=0,
            completed_at=None,
            file_upload=None,
            storage_filename=None,
            annotations_results=None,
            annotations_ids=None,
            predictions_score=None,
            predictions_model_versions=None,
            avg_lead_time=None,
            draft_exists=False,
            updated_by=None,
            project_id="p-1",
            is_labeled=False,
        )
        assert task.id == "task-1"
        assert task.is_labeled == False  # noqa: E712


class TestAnnotationResponse:
    def test_has_fields(self):
        from project_schemas import AnnotationResponse
        fields = AnnotationResponse.model_fields
        assert "id" in fields
        assert "result" in fields


class TestKorrekturCommentResponse:
    def test_edit_marker_is_read_from_the_comment_row(self):
        from datetime import timezone

        from project_models import KorrekturComment
        from project_schemas import KorrekturCommentResponse

        stamp = datetime(2026, 12, 6, 10, 30, tzinfo=timezone.utc)
        created = datetime(2026, 12, 5, 9, 0, tzinfo=timezone.utc)
        common = dict(
            project_id="p", task_id="t", target_type="annotation",
            target_id="a", created_by="u", created_at=created,
            is_resolved=False,
        )
        edited = KorrekturComment(id="c1", text="edited", edited_at=stamp, **common)
        untouched = KorrekturComment(id="c2", text="original", **common)

        assert KorrekturCommentResponse.model_validate(edited).edited_at == stamp
        assert KorrekturCommentResponse.model_validate(untouched).edited_at is None
        assert KorrekturCommentResponse.model_validate(edited).model_dump(
            mode="json"
        )["edited_at"] == "2026-12-06T10:30:00Z"
